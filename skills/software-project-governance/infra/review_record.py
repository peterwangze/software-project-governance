"""Persist independently observed review records and bind scoped reviews to native work units.

The review-record CLI delegates transactions to this module. Only a named
unit's bound native review can authorize its gate, via loop_workflow.gate_review.
Independent observations still receive a durable review record.
  - **复审必达**: a NEEDS_CHANGE record carries the structured revisit fields
    ``next_round=REVIEW-{id}-R{n+1}`` + ``prev_report`` so Check 30 V6 and the
    Coordinator can verify / spawn the R+1 revisit.
  - **覆盖守卫 (FIX-289⑤ / FIX-314 three-key extension)**: a review file is
    an immutable task+round+reviewer record (key extended from task+round by
    FIX-314 so the two halves of one review round never collide — REL-076
    M-3 dual-half defect). The FIRST reviewer of a round owns the canonical
    ``review-{task}-R{n}.md`` name — legacy single-reviewer files included:
    a file without a matching owner is never rewritten, only namespaced
    around. A DIFFERENT reviewer for the same task+round lands in
    ``review-{task}-R{n}-{reviewer-slug}.md`` with the mirrored evidence id
    ``REVIEW-{task}-R{n}-{SLUG}`` (the ``REVIEW-{task}-R{n}`` canonical
    prefix stays intact for the Check 30/30c live row scans and the
    commit-msg evidence gate). Writing over a reviewer's OWN existing file
    is rejected (error dict, nothing written — no overwrite, no evidence
    row) unless ``force=True``:
    the deliberate overwrite then backs up the previous record
    (``review-{id}-R{n}.pre-<ts>.md``), marks the overwrite in the new record,
    and reports the backup in the summary (REL-073 same-number overwrite
    near-miss; historical backfill / migrated data must never be silently
    replaced).
  - **审查结论必机录 (FIX-260 / REQ-107)**: calling this CLI is a MUST for
    every Reviewer conclusion (behavior-protocol.md M7.4 step 4.6 C8; the
    M1.2 fast lane no longer exempts handwritten REVIEW rows). Check 30c
    (``check_review_machine_provenance``) WARNs on REVIEW rows/files dated
    on/after 2026-08-22 that lack the machine markers emitted here — the
    gradual-FAIL escalation path is registered in the FIX-260 decision log.

FEAT-094 — 审查可信链 (five-step indivisible review transaction):

  提交报告 → 验证结构与修订 → 登记发现 → 自动生成后续义务 → 更新状态.
  The RPG long-haul session measured the three trust failures this closes
  (report §3.5): REV-009 reviewed a phantom revision (untracked +
  concurrently rewritten object); REV-001/002 declared R2 obligations in
  machine records that then evaporated; REV-009-R2's machine record said
  APPROVED while the report's own text said NEEDS_CHANGE.

  ① **Immutable snapshot binding** — every record pins the reviewed
  object: the report's byte sha256, the HEAD commit sha, a worktree
  cleanliness disclosure and optional per-file ``git hash-object`` blob
  pins (untracked-safe — a rewrite after the record is detectable via
  :func:`verify_review_trust`).
  ② **R2 obligations live in the authority ledger** — a NEEDS_CHANGE
  record registers its obligation in the SAME ledger ``transact`` batch as
  the ``review_recorded`` event (atomic; evaporation structurally
  impossible — the append-only log never drops events). The key is
  gate-scoped ``RECHECK-{unit}-{gate}-R{n+1}`` for gate-bound reviews,
  reviewer-line ``RECHECK-{task}-R{n+1}-{SLUG}`` for record-only reviews,
  and legacy ``RECHECK-{task}-R{n+1}`` when the reviewer is missing/unknown
  or the observation is not record-only; the key is unique (duplicate open
  registrations refused at the writer). The ONLY discharger is the same
  review line's discharging round transaction (exact key; legacy task-key
  compatibility; death handoff per FIX-686) or an explicit manual
  ``recheck_obligation_cleared`` event.
  ③ **CONFLICT, never the optimistic winner** — when the report clearly
  carries verdict token(s) and the claimed result disagrees, the write is
  REFUSED with a manual-resolution disposition (nothing written).
  Supervisor terminal states (BLOCKED — the supervisor's blocked terminal;
  ABORTED / UNKNOWN — agent death) are exempt: a terminal RECORDING a
  harsher state than the report is the designed trigger semantics, not an
  inconsistency.
  ⑤ **Agent death** — the supervisor records ABORTED / UNKNOWN terminal
  records (``--result ABORTED|UNKNOWN`` + ``--abort-reason``); death does
  NOT discharge an open recheck obligation (the round still owes a real
  verdict).

  Ordering (anti-evaporation): the ledger transaction commits FIRST
  (atomic review+obligation batch), then the review file and evidence row
  land; a failure between them is compensated (a file this transaction
  created is unlinked) and disclosed — never silently half-committed.  A
  ledger refusal (integrity broken / contract refused) refuses the whole
  transaction: no file, no row (异常不隐藏).

  复审必达触发器语义 UNCHANGED (non_goal): T1/T2, round+1, prev_report
  injection keep their exact semantics — the ``next_round`` /
  ``prev_report`` fields and summary keys are byte-compatible with the
  pre-FEAT-094 writer; this ticket only ADDS trust binding around them.

The review ledger stores the observation. The native loop checks its
binding before applying a scoped decision.
"""

import json
import hashlib
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from cli_diagnostics import Refusal, refused, refused_exc
from governance_store import is_task_id

try:
    import goal_bridge as _goal_bridge_impl
except Exception:  # noqa: BLE001 — disclosed by the reader as unreadable
    _goal_bridge_impl = None


def _goal_api():
    """Resolve the goal_bridge typed-field API (fake-module safe)."""
    import sys
    module = sys.modules.get("goal_bridge")
    if module is not None and hasattr(module, "goal_field_str"):
        return module
    if _goal_bridge_impl is not None and hasattr(_goal_bridge_impl, "goal_field_str"):
        return _goal_bridge_impl
    import goal_bridge as module
    return module
# REL-108 S4: the one command shape for a fresh round (--task, --result and
# --report are required) and the one overwrite command shape shared by the
# refusal remedy and the help text. The help lives in another module and
# keeps a literal copy; the shape guard test compares the two.
_NEW_ROUND_COMMAND = (
    "review-record --task <T> --round <n+1> --result <结论> "
    "--report <path> --reviewer <同一角色> --unit <id> --gate <Gx> "
    "--bind-file <path>")
_NEW_ROUND_REMEDY = (
    "Register a new review round instead: " + _NEW_ROUND_COMMAND)
_OVERWRITE_COMMAND = "--record-only --force --reviewer <同一角色>"
# FEAT-094: ABORTED/UNKNOWN = supervisor-recorded agent-death terminal
# states (never trigger a revisit, never discharge an open obligation).
_RESULT_RE = re.compile(
    r"^(APPROVED|APPROVED_WITH_NOTES|NEEDS_CHANGE|BLOCKED|ABORTED|UNKNOWN)$",
    re.IGNORECASE)
# FEAT-094 ③: verdict tokens a report may clearly carry (bold span or
# 审查结论-line); free-form reports without either shape are NOT
# conflict-judged (the byte-hash pin still applies).
_VERDICT_BOLD_RE = re.compile(
    r"\*\*(APPROVED_WITH_NOTES|APPROVED|NEEDS_CHANGE|BLOCKED)\*\*")
_VERDICT_LINE_RE = re.compile(
    r"审查结论[：:]\s*\**\s*"
    r"(APPROVED_WITH_NOTES|APPROVED|NEEDS_CHANGE|BLOCKED)")
# A source report can quote fields from another round. Only independent
# declarations outside Markdown examples contradict the requested pass.
_REPORT_LIST_MARKER = r"(?:[-+*]|[0-9]{1,9}[.)])[ \t]+"
_REPORT_EXAMPLES_RE = re.compile(
    r"^ {0,3}<!--[\s\S]*?(?:-->|\Z)|"
    rf"^ {{0,3}}(?P<item>{_REPORT_LIST_MARKER})?"
    r"(?P<fence>(?P<mark>[`~])(?P=mark){2,})[^\n]*\n"
    r"[\s\S]*?(?:^(?(item)[ \t]*| {0,3})(?P=fence)(?P=mark)*[ \t]*\r?$|\Z)", re.MULTILINE)
_SOURCE_BLOCKER_FIELD_RE = re.compile(
    rf"^ {{0,3}}(?:{_REPORT_LIST_MARKER})?(?P<cell>\|[ \t]*)?"
    r"(?P<key>unresolved_block(?:er)?s)(?:[ \t]*[=:：][ \t]*(?P<value>[^|\r\n]*))?"
    r"[ \t]*(?(cell)\|[ \t]*)\r?$", re.MULTILINE | re.IGNORECASE)
# FIX-559 (REL-108 S5): table row whose FIRST cell is the key —
# ``| unresolved_blockers | 2 |``, ``| unresolved_blockers | 2 | note |`` or
# ``| unresolved_blockers |``. Never a zero fact: the read side sees a
# value-less key, so the write side reports the row whatever follows the
# key — one judgment on both sides.
_SOURCE_BLOCKER_TABLE_ROW_RE = re.compile(
    rf"^ {{0,3}}(?:{_REPORT_LIST_MARKER})?\|[ \t]*"
    r"(?P<key>unresolved_block(?:er)?s)[ \t]*(?=\|)(?P<rest>[^\r\n]*?\|[ \t]*)\r?$",
    re.MULTILINE | re.IGNORECASE)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_OID = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
# FEAT-094 ③: conflict-check exemptions — BLOCKED is a supervisor terminal
# (recording ABOVE the report's NEEDS_CHANGE is designed trigger semantics);
# ABORTED/UNKNOWN are supervisor facts about the agent. No optimistic uplift
# is possible through this set.
_CONFLICT_EXEMPT_RESULTS = frozenset(("BLOCKED", "ABORTED", "UNKNOWN"))
# FEAT-094: results that DISCHARGE an open recheck obligation for their
# own round (agent death deliberately does not discharge the owed recheck).
_OBLIGATION_DISCHARGING_RESULTS = frozenset(
    ("APPROVED", "APPROVED_WITH_NOTES", "NEEDS_CHANGE", "BLOCKED"))
# FEAT-094 grep anchors: the pinned-field line shapes emitted into the
# review record (accessibility budget — no implicit knowledge needed).
_REPORT_SHA_FIELD_RE = re.compile(
    r"^- report_sha256: ([0-9a-f]{64})\s*$", re.MULTILINE)
_COMMIT_FIELD_RE = re.compile(
    rf"^- snapshot_commit: ({_GIT_OID}|git:unavailable)\s*$", re.MULTILINE)
_TREE_FIELD_RE = re.compile(rf"^- snapshot_tree: ({_GIT_OID})\s*$", re.MULTILINE)
_BIND_FIELD_RE = re.compile(
    rf"^- snapshot_bind: (.+)=({_GIT_OID})\s*$", re.MULTILINE)
_MODE_FIELD_RE = re.compile(r"^- snapshot_mode: (.+)=([0-7]{6})\s*$", re.MULTILINE)
_REPORT_FIELD_RE = re.compile(
    r"^- report: (.+?)\s*$", re.MULTILINE)

# FIX-314: the reviewer name namespaces the record key (task, round,
# reviewer). The slug is deliberately ASCII-only (cross-platform filename
# safety); a name that normalizes to nothing fails closed at the caller.
_REVIEWER_SLUG_RE = re.compile(r"[^a-z0-9]+")

# FIX-686: record-only review-line marker schema shared by writer/readers.
RECORD_ONLY_LINE_KIND = "record_only"
LINE_MARKER_FIELDS = ("line_kind", "line_reviewer", "line_reviewer_slug")

# FIX-314: the ``- reviewer:`` field line of an existing record — the owner
# probe that decides whether an incoming record matches the canonical slot
# or must be namespaced beside it.
_RECORD_REVIEWER_RE = re.compile(
    r"^[-*][ \t]*reviewer:[ \t]*(.+?)[ \t]*$", re.MULTILINE | re.IGNORECASE)


def _reviewer_slug(reviewer):
    """Normalize a reviewer name into a filename-safe slug (FIX-314).

    Lower-case ASCII alnum runs joined by single dashes, e.g.
    ``"Code Reviewer"`` → ``"code-reviewer"``. Returns ``""`` when nothing
    survives (the caller fails closed — a reviewer that cannot name a file
    must never silently collapse into another reviewer's slot).
    """
    return _REVIEWER_SLUG_RE.sub("-", str(reviewer or "").lower()).strip("-")


def _record_names(task_id, round_n, slug=None):
    name = f"review-{task_id}-R{round_n}"
    ref = f"REVIEW-{task_id}-R{round_n}"
    return (f"{name}-{slug}.md", f"{ref}-{slug.upper()}") if slug else (f"{name}.md", ref)


def recheck_obligation_key(task_id, round_n, *, scope=None,
                           line_reviewer_slug=None):
    """FIX-686 single-source recheck-obligation key formula.

    The obligation line is the reviewer slug (not the N-2 review line
    ``(task, gate)`` built by :func:`_line_binding`): gate-bound reviews use
    ``scope`` (``{unit}-{gate}``), record-only reviews use
    ``RECHECK-{task}-R{n}-{SLUG}``, and legacy/unknown or non-record-only
    paths use ``RECHECK-{task}-R{n}``.
    """
    if line_reviewer_slug:
        return "RECHECK-{0}-R{1}-{2}".format(
            task_id, round_n, str(line_reviewer_slug).strip().upper())
    return "RECHECK-{0}-R{1}".format(scope or task_id, round_n)


def _record_only_line_markers(line_reviewer, line_reviewer_slug):
    return dict(zip(LINE_MARKER_FIELDS,
                    (RECORD_ONLY_LINE_KIND, line_reviewer, line_reviewer_slug)))


def _read_record_reviewer(review_file):
    """Return the ``- reviewer:`` owner of an existing record (FIX-314).

    ``None`` when the field is absent (pre-FIX-314 single-reviewer
    convention / handwritten record) — an unnamed owner is never treated as
    a match, so the incoming reviewer is namespaced beside the legacy file
    instead of claiming it. Read errors propagate: the caller fails closed
    rather than guessing the owner of an unreadable record.
    """
    text = review_file.read_text(encoding="utf-8")
    m = _RECORD_REVIEWER_RE.search(text)
    return m.group(1).strip() if m else None


# ── FIX-664 §3.7.1 — write-side review-line identity ──────────────────────
# The line is protocol N-2's ``(task, gate)``; the unit only binds the
# receipt. These helpers read the ledger/runtime faces only; no writes.

_BINDING_SCOPE_WARNING = (
    "this registration binds only governance records; an actual product "
    "commit needs --bind-file <delivery paths> or --bind-tree <reviewed tree>")
_BINDING_SCOPE_NO_OBJECT = (
    "no binding object; an actual product commit needs --bind-file "
    "<delivery paths> or --bind-tree <reviewed tree>")


def _line_refusal(message, code, remedy=None):
    """FIX-664 review-line refusal through the closed diagnostic table.

    The five line codes are registered in ``cli_diagnostics`` (REL-113 B2,
    DEC-570); this thin wrapper only carries the code as its ``cause_key``.
    """
    return refused(message, code=code, cause_key=code, remedy=remedy)


# ── FIX-690 K1: parked-line guard + goal-bridge line hooks ─────────────────

def _goal_line_state_dir(governance_dir) -> Path:
    return Path(governance_dir) / "goal-bridge"


def _goal_reader_module():
    """Resolve goal_bridge's shared artifact reader module (fake-module safe)."""
    import sys
    for module in (sys.modules.get("goal_bridge"), _goal_bridge_impl):
        if module is not None and getattr(module, "_scan_task_artifacts", None):
            return module
    raise ImportError("goal_bridge shared artifact reader unavailable")


def _build_goal_artifact_index(governance_dir, module):
    """Parse and classify every goal artifact once in a read-only pass.

    The per-task scan reconstructed from this index matches
    ``goal_bridge._scan_task_artifacts``: the same file enumeration, parse
    failures, non-string task_ref diagnostics and shape validation, in the
    same file order.  Only the file bytes/JSON parse are shared.
    """
    import fnmatch

    base = module._goal_state_dir(governance_dir)
    directory = str(base)
    try:
        with os.scandir(base) as found:
            names = sorted(entry.name for entry in found
                           if fnmatch.fnmatch(entry.name, "*.json"))
    except FileNotFoundError:
        return {"directory": directory, "directory_absent": True}
    except OSError as exc:
        detail = ("cannot enumerate goal-bridge state directory {0}: {1}"
                  .format(base, exc))
        return {
            "directory": directory,
            "entries": [("failure", (
                base, ValueError(detail), "", "enumeration"))],
        }
    entries = []
    for name in names:
        path = base / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except (OSError, UnicodeDecodeError, ValueError,
                RecursionError) as exc:
            entries.append(("failure", (path, exc, "", "parse")))
            continue
        task_ref = data.get("task_ref")
        if not isinstance(task_ref, str):
            if "task_ref" in data:
                entries.append(("failure", (
                    path,
                    ValueError(
                        "goal artifact skipped: task_ref is not a string"),
                    "", "skipped")))
            continue
        entries.append(("candidate", path, data, task_ref))
    return {"directory": directory, "entries": entries}


def _goal_scan_from_index(index, task_id, module):
    """Reconstruct one task's scan from the shared artifact parse index."""
    scan = {
        "status": "no_match",
        "directory": index["directory"],
        "artifacts": [],
        "unreadable": [],
        "detail": "",
        "path": "",
        "field": "",
    }
    if index.get("directory_absent"):
        scan["status"] = "directory_absent"
        scan["detail"] = ("goal-bridge state directory does not exist: "
                          "{0}".format(index["directory"]))
        return scan
    raw_failures = []
    task_key = str(task_id)
    for entry in index["entries"]:
        if entry[0] == "failure":
            raw_failures.append(entry[1])
            continue
        _kind, path, data, task_ref = entry
        if task_ref != task_key:
            continue
        try:
            problem = module._goal_artifact_shape_problem(data)
        except (OSError, UnicodeDecodeError, ValueError,
                RecursionError) as exc:
            raw_failures.append((path, exc, "", "parse"))
            continue
        if problem is not None:
            field, text = problem
            exc = ValueError(
                "goal artifact shape invalid: {0} ({1}: {2})".format(
                    path, field, text))
            raw_failures.append((path, exc, field, "shape"))
        else:
            scan["artifacts"].append((path, data))
    parse_failures = [item for item in raw_failures if item[3] == "parse"]
    shape_failures = [item for item in raw_failures if item[3] == "shape"]
    enum_failures = [item for item in raw_failures
                     if item[3] == "enumeration"]
    for path, exc, _field, _kind in raw_failures:
        message = str(exc)
        if message != "not a JSON object":
            scan["unreadable"].append(
                {"path": str(path), "error": str(exc)})
        else:
            scan["unreadable"].append(
                {"path": str(path), "error": "not a JSON object"})
    if enum_failures:
        path, exc, _field, _kind = enum_failures[0]
        scan["status"] = "enumeration_failed"
        scan["detail"] = str(exc)
        scan["path"] = str(path)
    elif parse_failures:
        path, exc, _field, _kind = parse_failures[0]
        scan["status"] = "parse_failed"
        scan["detail"] = "goal artifact unreadable: {0} ({1})".format(
            path, exc)
        scan["path"] = str(path)
    elif shape_failures:
        path, exc, field, _kind = shape_failures[0]
        scan["status"] = "shape_invalid"
        scan["detail"] = str(exc)
        scan["path"] = str(path)
        scan["field"] = field
    elif scan["artifacts"]:
        scan["status"] = "ok"
    return scan


def _shared_goal_artifact_scan(governance_dir, task_id):
    """Call the ONE shared goal-artifact reader in goal_bridge.

    Inside one read-only health pass the artifact directory is parsed once
    and every task reconstructs its own scan from that shared index; outside
    the pass the original reader runs unchanged.
    """
    module = _goal_reader_module()
    from governance_readers import health_snapshot_active, read_health_snapshot
    if (health_snapshot_active()
            and hasattr(module, "_goal_state_dir")
            and hasattr(module, "_goal_artifact_shape_problem")):
        try:
            index = read_health_snapshot(
                _build_goal_artifact_index, Path(governance_dir), module)
        except TypeError:
            index = None
        if index is not None:
            return _goal_scan_from_index(index, task_id, module)
    return module._scan_task_artifacts(governance_dir, task_id)


def _read_goal_line_artifacts(governance_dir, task_id):
    """Compatibility wrapper returning the shared reader snapshot."""
    return _shared_goal_artifact_scan(governance_dir, task_id)


def _goal_line_snapshot(governance_dir, task_id):
    """One validated artifact snapshot for one judgment (never raises)."""
    try:
        scan = _read_goal_line_artifacts(governance_dir, task_id)
    except Exception as exc:  # noqa: BLE001 — fail closed, never crash
        return {
            "status": "enumeration_failed",
            "directory": str(_goal_line_state_dir(governance_dir)),
            "artifacts": [],
            "unreadable": [],
            "detail": ("cannot read the goal-bridge state directory: {0}"
                       .format(exc)),
            "path": "",
            "field": "",
        }
    if not isinstance(scan, dict):
        return {
            "status": "enumeration_failed",
            "directory": str(_goal_line_state_dir(governance_dir)),
            "artifacts": [],
            "unreadable": [],
            "detail": ("goal-bridge shared artifact reader returned an "
                       "invalid snapshot"),
            "path": "",
            "field": "",
        }
    return scan


def _snapshot_failure(scan):
    return str(scan.get("status") or "") not in (
        "ok", "no_match", "directory_absent")


def _goal_line_unreadable_detail(scan):
    detail = str(scan.get("detail") or "")
    if detail:
        return detail
    entries = scan.get("unreadable") or []
    if entries and isinstance(entries[0], dict):
        return "goal artifact unreadable: {0} ({1})".format(
            entries[0].get("path") or "", entries[0].get("error") or "")
    return "goal artifact unreadable (status: {0})".format(
        scan.get("status") or "unknown")


def _snapshot_fail_closed_detail(scan):
    detail = _goal_line_unreadable_detail(scan)
    if detail.startswith("goal artifact unreadable"):
        return (detail + " — the parked-line guard has no conclusion; "
                "fix or remove the artifact (fail-closed)")
    return detail + " — the parked-line guard has no conclusion (fail-closed)"


def goal_line_parked_state(governance_dir, task_id, gate, *, snapshot=None):
    """Shared read-only effective parked judgment (addendum 2 B3).

    Uses the ONE validated snapshot when supplied (one read per judgment);
    otherwise reads the shared snapshot once.  The scope is every goal
    artifact whose ``task_ref`` equals ``task_id`` (no RUNNING filter, no
    bridge switch); a ``line_parked`` entry after which the same line has a
    later ``recorded_at`` path record is already recovered and not parked.
    Unreadable/invalid input is ``unverified`` — the guard refuses
    fail-closed, the status face discloses it.  Every consumed field is read
    through goal_bridge's typed fail-closed accessors; recovery compares
    parsed timestamps, never raw string order.
    """
    line_key = "{0}:{1}".format(task_id, gate) if gate else None
    scan = (snapshot if snapshot is not None
            else _goal_line_snapshot(governance_dir, task_id))
    if _snapshot_failure(scan):
        return {"state": "unverified", "line_key": line_key,
                "detail": _snapshot_fail_closed_detail(scan)}
    try:
        api = _goal_api()
        GoalFieldError = api.GoalFieldError
        for path, artifact in scan.get("artifacts") or []:
            path_text = str(path)
            if "path_state" not in artifact:
                continue
            path_state = api.goal_field_dict(
                artifact, "path_state", "path_state",
                artifact_path=path_text)
            parked_map = api.goal_field_dict(
                path_state, "line_parked", "path_state.line_parked",
                artifact_path=path_text, default={})
            line_paths = api.goal_field_dict(
                path_state, "line_paths", "path_state.line_paths",
                artifact_path=path_text, default={})
            for key in sorted(parked_map):
                if line_key is not None and key != line_key:
                    continue
                entry = api.goal_field_dict(
                    parked_map, key,
                    "path_state.line_parked[{0!r}]".format(key),
                    artifact_path=path_text)
                parked_at_raw = api.goal_field_optional_str(
                    entry, "parked_at",
                    "path_state.line_parked[{0!r}].parked_at".format(key),
                    artifact_path=path_text)
                records = api.goal_field_list(
                    line_paths, key,
                    "path_state.line_paths[{0!r}]".format(key),
                    artifact_path=path_text, default=[])
                reopened = False
                for index, record in enumerate(records):
                    record_field = "path_state.line_paths[{0!r}][{1}]".format(
                        key, index)
                    record = api.goal_field_checked(
                        record, record_field, "dict",
                        artifact_path=path_text)
                    recorded_at = api.goal_field_optional_str(
                        record, "recorded_at", record_field + ".recorded_at",
                        artifact_path=path_text)
                    if recorded_at is None:
                        continue
                    if parked_at_raw is None:
                        raise GoalFieldError(
                            "path_state.line_parked[{0!r}].parked_at".format(
                                key),
                            "is missing and cannot prove recovery order",
                            artifact_path=path_text)
                    cmp = api.goal_compare_times(
                        parked_at_raw, recorded_at,
                        earlier_field="path_state.line_parked[{0!r}]"
                                      ".parked_at".format(key),
                        later_field=record_field + ".recorded_at",
                        artifact_path=path_text)
                    if cmp > 0:
                        reopened = True
                        break
                if reopened:
                    continue
                handoff = api.goal_field_dict(
                    entry, "handoff",
                    "path_state.line_parked[{0!r}].handoff".format(key),
                    artifact_path=path_text, default={})
                try:
                    judgment = api.goal_path_switch_judgment(
                        artifact, line_key=key,
                        governance_dir=governance_dir,
                        artifact_path=path_text)
                    line_judgment = (judgment.get("lines") or {}).get(key) or {}
                except Exception as exc:  # noqa: BLE001 — fail closed, no fake command
                    return {"state": "unverified", "line_key": line_key,
                            "detail": "goal applicability judgment failed: {0}"
                                      " — the parked-line guard has no conclusion "
                                      "(fail-closed)".format(exc)}
                goal_id = api.goal_field_optional_str(
                    artifact, "goal_id", "goal_id",
                    artifact_path=path_text) or path.stem
                goal_state = api.goal_field_optional_str(
                    artifact, "state", "state",
                    artifact_path=path_text) or ""
                tree_stop = api.goal_field_nullable(
                    artifact, "tree_stop", "tree_stop", kind="dict",
                    artifact_path=path_text, default=None)
                tree_pending = False
                if isinstance(tree_stop, dict):
                    tree_status = api.goal_field_optional_str(
                        tree_stop, "status", "tree_stop.status",
                        artifact_path=path_text)
                    tree_pending = tree_status == "PENDING"
                return {"state": "parked", "line_key": key,
                        "goal_id": goal_id,
                        "trigger_id": line_judgment.get("trigger_id"),
                        "trigger_review": line_judgment.get("trigger_review"),
                        "goal_state": goal_state,
                        "tree_stop_pending": tree_pending,
                        "parked_at": parked_at_raw or "",
                        "handoff": handoff,
                        "applicability": line_judgment,
                        "verify_reason": line_judgment.get("verify_reason") or ""}
    except Exception as exc:
        if type(exc).__name__ == "GoalFieldError" or isinstance(exc, ValueError):
            return {"state": "unverified", "line_key": line_key,
                    "detail": str(exc) + " — the parked-line guard has no "
                              "conclusion (fail-closed)"}
        raise
    return {"state": "open", "line_key": line_key}


def _task_line_parked_row(governance_dir, task_id):
    """The task-level line's parked evidence row (``换路径-停放``), if any.

    FIX-717 D4/E1: normal reads and the bridge-unavailable fallback are ONE
    path through the low-level ``task_line_events`` module — it runs the
    same field validation and parking calculation with or without the goal
    bridge.  A read failure returns ``{"unreadable": True, ...}`` so the
    guard stays fail-closed.
    """
    try:
        from task_line_events import task_line_parked_row
        return task_line_parked_row(governance_dir, task_id)
    except (OSError, ValueError, UnicodeError, ImportError) as exc:
        return {"unreadable": True,
                "path": str(Path(governance_dir) / "evidence-log.md"),
                "error": str(exc)}


def _usable_goal_line(task_id, *, governance_dir, snapshot=None):
    """MK6R-M3: the bridge's own applicability condition for a goal line.

    Returns ``(state, goal_id)`` with state one of ``ok`` / ``disabled`` /
    ``none`` / ``multiple`` / ``unreadable``.  A goal line is usable when
    the bridge is enabled and a RUNNING artifact is bound to this task; a
    read error is reported as ``unreadable`` (never as "no artifact"), and
    multiple RUNNING artifacts defer to the bridge hook's own selection.
    """
    scan = (snapshot if snapshot is not None
            else _goal_line_snapshot(governance_dir, task_id))
    if _snapshot_failure(scan):
        return "unreadable", None
    try:
        api = _goal_api()
        GoalFieldError = api.GoalFieldError
        if api.bridge_disabled():
            return "disabled", None
        usable = []
        for path, data in scan.get("artifacts") or []:
            path_text = str(path)
            state = api.goal_field_str(
                data, "state", "state", artifact_path=path_text, default="")
            if state != "RUNNING":
                continue
            goal_id = api.goal_field_optional_str(
                data, "goal_id", "goal_id", artifact_path=path_text)
            usable.append((path, goal_id or path.stem))
    except Exception as exc:
        if type(exc).__name__ == "GoalFieldError" or isinstance(exc, ValueError):
            return "unreadable", None
        raise
    if not usable:
        return "none", None
    if len(usable) > 1:
        return "multiple", None
    _path, goal_id = usable[0]
    return "ok", goal_id


def _selected_goal_applicability(goal_id, task_id, line_gate, *,
                                 governance_dir, snapshot=None):
    """M2-02: the selected goal's ONE applicability judgment for guidance.

    Uses the passed validated snapshot (no second artifact read) and calls
    ``goal_path_switch_judgment`` so the post-registration guidance uses the
    same registration facts as the status and actual entry (tree tail,
    marker state, reconcile).  Returns ``{"judgment": ..., "tree_pending":
    bool}`` or ``None`` when the selected artifact cannot be verified.
    """
    if not goal_id:
        return None
    scan = (snapshot if snapshot is not None
            else _goal_line_snapshot(governance_dir, task_id))
    if _snapshot_failure(scan):
        return None
    try:
        api = _goal_api()
        selected = None
        selected_path = None
        for path, data in scan.get("artifacts") or []:
            if not isinstance(data, dict):
                continue
            candidate_goal = api.goal_field_optional_str(
                data, "goal_id", "goal_id", artifact_path=str(path))                 or path.stem
            if str(candidate_goal) == str(goal_id):
                selected = data
                selected_path = str(path)
                break
        if selected is None:
            return None
        tree_stop = api.goal_field_nullable(
            selected, "tree_stop", "tree_stop", kind="dict",
            artifact_path=selected_path, default=None)
        tree_pending = False
        if isinstance(tree_stop, dict):
            status = api.goal_field_optional_str(
                tree_stop, "status", "tree_stop.status",
                artifact_path=selected_path)
            tree_pending = status == "PENDING"
    except Exception as exc:
        if type(exc).__name__ == "GoalFieldError" or isinstance(exc, ValueError):
            return None
        raise
    judgment = None
    try:
        line_key = ("{0}:{1}".format(task_id, line_gate)
                    if line_gate else None)
        judgment = api.goal_path_switch_judgment(
            selected, line_key=line_key, governance_dir=governance_dir,
            artifact_path=selected_path)
    except Exception:  # noqa: BLE001 — disclose/block, never fail registration
        judgment = None
    return {"judgment": judgment, "tree_pending": tree_pending}


def _render_goal_path_command(*, goal_id, task_id, line_gate, review_id,
                              trigger_id=None):
    """One goal-line command; without a managed marker the trigger_id slot
    is dropped so the bridge's no-marker verification path runs."""
    from governance_readers import render_goal_path_switch_command
    return render_goal_path_switch_command(
        goal_id=goal_id, line_key="{0}:{1}".format(task_id, line_gate),
        review_id=review_id, trigger_id=trigger_id)


def _render_task_path_command(*, task_id, review_id):
    """The task-level exit (MK6R M1); the trigger id example is the limit
    round's own receipt, which satisfies the shape rule."""
    from governance_readers import render_task_path_switch_command
    return render_task_path_switch_command(task_id, review_id)


def _line_marker_state(goal_id, task_id, line_gate, *, governance_dir,
                       snapshot=None):
    """The persisted marker on ONE line (MK6R2-M1 / N2).

    Uses the same validated task-bound snapshot as the parked-line guard;
    returns ``(kind, trigger_id, trigger_review)`` with kind ``pending`` /
    ``parked`` / ``none`` / ``unverified``.  This is a READ of what exists —
    it never claims a recomputed id.  ``line_pending`` keeps its existing
    semantics: a non-object collection/entry is ``unverified``.
    """
    line_key = "{0}:{1}".format(task_id, line_gate) if line_gate else None
    scan = (snapshot if snapshot is not None
            else _goal_line_snapshot(governance_dir, task_id))
    if _snapshot_failure(scan):
        return "unverified", None, None
    try:
        api = _goal_api()
        for path, data in scan.get("artifacts") or []:
            path_text = str(path)
            if not isinstance(data, dict):
                continue
            data_goal = api.goal_field_optional_str(
                data, "goal_id", "goal_id", artifact_path=path_text) or ""
            if str(data_goal) != str(goal_id):
                continue
            if "path_state" not in data:
                return "unverified", None, None
            path_state = api.goal_field_dict(
                data, "path_state", "path_state", artifact_path=path_text)
            parked = api.goal_field_dict(
                path_state, "line_parked", "path_state.line_parked",
                artifact_path=path_text, default={})
            pending = api.goal_field_nullable(
                path_state, "line_pending", "path_state.line_pending",
                kind="dict", artifact_path=path_text, default=None)
            if pending is None:
                pending = {}
            if line_key and line_key in parked:
                entry = api.goal_field_dict(
                    parked, line_key,
                    "path_state.line_parked[{0!r}]".format(line_key),
                    artifact_path=path_text)
                handoff = api.goal_field_dict(
                    entry, "handoff",
                    "path_state.line_parked[{0!r}].handoff".format(line_key),
                    artifact_path=path_text, default={})
                return ("parked",
                        api.goal_field_optional_str(
                            entry, "trigger_id",
                            "path_state.line_parked[{0!r}].trigger_id".format(
                                line_key), artifact_path=path_text),
                        api.goal_field_optional_str(
                            handoff, "trigger_review",
                            "path_state.line_parked[{0!r}].handoff"
                            ".trigger_review".format(line_key),
                            artifact_path=path_text))
            if line_key and line_key in pending:
                entry = api.goal_field_dict(
                    pending, line_key,
                    "path_state.line_pending[{0!r}]".format(line_key),
                    artifact_path=path_text)
                return ("pending",
                        api.goal_field_optional_str(
                            entry, "trigger_id",
                            "path_state.line_pending[{0!r}].trigger_id".format(
                                line_key), artifact_path=path_text),
                        api.goal_field_optional_str(
                            entry, "trigger_review",
                            "path_state.line_pending[{0!r}].trigger_review"
                            .format(line_key), artifact_path=path_text))
            return "none", None, None
    except Exception as exc:
        if type(exc).__name__ == "GoalFieldError" or isinstance(exc, ValueError):
            return "unverified", None, None
        raise
    return "unverified", None, None


def _validated_marker_fields(trigger_id, trigger_review):
    """MK6-M2 (R42) + MK6R6-M1 (R43): both pending-marker fields must be
    non-blank strings matching the bridge's own field contracts — the
    trigger id shape and the review receipt shape (a reviewer suffix is
    kept). Arrays, objects, numbers and whitespace are NOT machine markers
    and are never stringified into a command. The contracts run on the RAW
    strings: a trigger id is a machine identity, not free text the renderer
    may trim — the stripped value is used for the emptiness check only and
    never replaces the fields. Returns ``(trigger_id, trigger_review)``
    (the original values) or ``None``. Shared by the hook-returned and
    artifact-read pending paths.
    """
    if not isinstance(trigger_id, str) or not isinstance(trigger_review, str):
        return None
    if not trigger_id.strip() or not trigger_review.strip():
        return None
    try:
        from goal_bridge import _PATH_TRIGGER_ID_RE, _REVIEW_ROUND_RE
    except Exception:  # noqa: BLE001 — no bridge field rules: cannot verify
        return None
    if not _PATH_TRIGGER_ID_RE.fullmatch(trigger_id):
        return None
    if not _REVIEW_ROUND_RE.fullmatch(trigger_review):
        return None
    return trigger_id, trigger_review


def _validated_judgment_trigger_facts(line_face):
    """Validate the trigger facts the unified judgment confirmed for a line.

    Returns ``(trigger_review, trigger_id)`` (``trigger_id`` may be ``None``
    for the stale/no-marker paths) or ``None`` when the judgment does not
    carry valid trigger facts.  The command renderer must use exactly these
    facts, never the hook face or an unverified marker comparison.
    """
    review = line_face.get("trigger_review")
    trigger_id = line_face.get("trigger_id")
    if not isinstance(review, str) or not review.strip():
        return None
    try:
        from goal_bridge import _PATH_TRIGGER_ID_RE, _REVIEW_ROUND_RE
    except Exception:  # noqa: BLE001 — no bridge field rules: cannot verify
        return None
    if not _REVIEW_ROUND_RE.fullmatch(review):
        return None
    if trigger_id is not None:
        if not isinstance(trigger_id, str) or not trigger_id.strip() \
                or not _PATH_TRIGGER_ID_RE.fullmatch(trigger_id):
            return None
    return review, trigger_id


def _target_line_command(*, goal_id, task_id, line_gate, trigger_review,
                         trigger_id, marker_state):
    """The ONE target-line command generation point for limit guidance.

    The caller must have established the unified gate first and passes the
    trigger facts confirmed by the unified judgment.  The rendered command
    therefore has the same trigger round and trigger id as the status face
    for the same line.
    """
    command = _render_goal_path_command(
        goal_id=goal_id, task_id=task_id, line_gate=line_gate,
        review_id=trigger_review, trigger_id=trigger_id)
    if trigger_id:
        fact = "use the marker's own trigger id and round as printed"
    elif marker_state == "stale":
        fact = ("the line's marker does not match the current limit round "
                "({0}); this command carries only that current limit round's "
                "receipt and no trigger id — the path-switch entry recomputes "
                "the marker from the ledger, refreshes it and writes the "
                "trigger id itself; do not fill the stale marker's id or "
                "round and do not query the status first".format(
                    trigger_review))
    else:
        fact = ("no managed marker exists on this line (verified from the "
                "artifact); use the printed command WITHOUT a trigger_id — the "
                "goal line verifies the limit round from the ledger with "
                "trigger_review={0} (the no-marker path)".format(
                    trigger_review))
    return command, fact


def _render_limit_guidance(*, branch, task_id, line_gate, review_id,
                           governance_dir, bridge_face, nc_after=None,
                           limit=None, unit_id=None):
    """MK6R-M1/M2/M3 + MK6R2-M1/M2/N2 + MK6R5 + MK6-M1/M2 + M3-01: render
    from the ACTUAL result.

    Three facts stay separate: whether the hook returned a marker, whether a
    goal line is usable, and whether this line truly has no managed marker.
    A hook failure is an UNKNOWN: it never proves "no marker" and never
    justifies a task-level row while a goal line is usable. MK6R5 (DEC-651):
    a persisted marker that points to an older round than this limit round
    is actionable through the path-switch entry (it recomputes and refreshes
    the marker), so the guidance carries this limit round's receipt only.
    MK6-M1 (R42): a pending hook face whose ledger recompute had no
    conclusion is NOT a verified current marker — disclose, no command.
    MK6-M2 (R42): marker fields are validated against the bridge's field
    contracts before any command is formed.
    M3-01: every target-line executable command goes through ONE gate,
    computed once after the hook returned: the selected goal artifact is
    readable, the unified applicability judgment exists, and the target
    line is explicitly executable.  String-valid marker fields never
    substitute for that judgment; a failed gate yields only a verification
    path (for both NEEDS_CHANGE and non-awaiting-user BLOCKED).
    """
    face = bridge_face or {}
    result = str(face.get("result") or "")
    if branch == "warning":
        return ("this registration brings the review path window to "
                "{0}/{1} NEEDS_CHANGE rounds (the last permitted rework "
                "round). If the next review is NEEDS_CHANGE, use the "
                "path-switch command printed by THAT round's registration "
                "(its receipt is the trigger round); do not reuse this "
                "round's receipt and do not stop to ask the user.".format(
                    nc_after, limit))
    snapshot = _goal_line_snapshot(governance_dir, task_id)
    state, goal_id = _usable_goal_line(
        task_id, governance_dir=governance_dir, snapshot=snapshot)
    hook_goal = str(face.get("goal_id") or "")
    if state in ("ok", "multiple") and hook_goal:
        state, goal_id = "ok", hook_goal
    line_key = "{0}:{1}".format(task_id, line_gate) if line_gate else ""
    # ONE target-line gate, computed once after the hook returned.  All
    # three conditions are required: selected target readable, unified
    # judgment present, and the target line explicitly executable.
    applicability = None
    judgment = None
    line_face = {}
    if state == "ok" and goal_id and line_gate:
        applicability = _selected_goal_applicability(
            goal_id, task_id, line_gate, governance_dir=governance_dir,
            snapshot=snapshot)
        if isinstance(applicability, dict):
            judgment = applicability.get("judgment")
            if isinstance(judgment, dict):
                raw_face = (judgment.get("lines") or {}).get(line_key)
                line_face = raw_face if isinstance(raw_face, dict) else {}
    if state == "ok" and applicability is None:
        return ("the selected goal line cannot be verified for registration "
                "now. Run `goal-bridge --action status --goal {0}` "
                "(READ-ONLY) and register only after the goal artifact and "
                "marker state are confirmed. Do not register on the "
                "task-level line; do not stop to ask the user.".format(
                    goal_id or "<goal>"))
    if state == "ok" and applicability.get("tree_pending"):
        lead = (
            "a BLOCKED registration without --awaiting-user is a review "
            "limit round. " if branch == "blocked" else
            "this registration is NEEDS_CHANGE {0} in the review path "
            "window and the limit is reached. ".format(nc_after))
        return (lead + "the selected goal {0} has an unsettled DSH tree tail "
                "(tree_stop PENDING). Settle the DSH tree tail first, then "
                "run `goal-bridge --action status --goal {0}` (READ-ONLY) "
                "to confirm the line marker and current command. Do not "
                "register a goal-line or task-level path switch now; do not "
                "stop to ask the user.".format(goal_id))
    status_goal = goal_id or hook_goal
    status_cmd = ("`goal-bridge --action status --goal {0}`".format(
        status_goal) if status_goal else
        "`goal-bridge --action status --goal <goal>`")
    trigger_facts = (
        _validated_judgment_trigger_facts(line_face)
        if isinstance(judgment, dict) else None)
    target_line_executable = bool(
        state == "ok"
        and applicability is not None
        and isinstance(judgment, dict)
        and line_face.get("executable") is True
        and line_face.get("command_kind") == "goal_line_pending"
        and trigger_facts is not None)
    if isinstance(applicability, dict) and not isinstance(judgment, dict):
        gate_reason = "the unified goal-line judgment is unavailable"
    elif isinstance(judgment, dict) and trigger_facts is None:
        gate_reason = ("the unified goal-line judgment has no valid trigger "
                       "facts")
    else:
        gate_reason = str(line_face.get("verify_reason")
                          or "goal-line registration is not executable")
    status = "the review ledger holds this limit round"
    if result in ("pending", "already_pending"):
        # MK6-M1 (R42): pending/already_pending does not prove the hook's
        # recompute had a conclusion — with no conclusion the hook returns
        # the OLD entry unrefreshed (goal_bridge._review_limit_trigger).
        reconcile = face.get("reconcile") if isinstance(
            face.get("reconcile"), dict) else {}
        if str(reconcile.get("result") or "") == "no_conclusion":
            return ("the bridge hook returned a pending marker ({0}) but its "
                    "ledger recompute had NO CONCLUSION ({1}) — the returned "
                    "marker is NOT verified as the current limit round. Do "
                    "not register with its trigger id or round and do not "
                    "register on the task-level line. Fix the ledger/runtime "
                    "read, then run {2} (READ-ONLY; it creates and refreshes "
                    "no trigger id) and register only after the marker "
                    "state is confirmed — the path-switch entry recomputes "
                    "and refreshes the marker from the ledger itself. Do "
                    "not stop to ask the user.".format(
                        result, str(reconcile.get("detail") or
                                    "no detail returned"), status_cmd))
    elif result in ("parked", "already_parked"):
        handoff = face.get("handoff") if isinstance(
            face.get("handoff"), dict) else {}
        known = handoff.get("trigger_review") or face.get("trigger_review")
        return ("the review line is parked. Do not reuse the PRE-PARK "
                "pending marker; re-registering needs NEW decision or "
                "evidence information (a new DEC-<n> or EVD-<n>) AND the "
                "CURRENT handoff's real trigger id/round. Read the handoff "
                "with {0} ({1}); use the handoff marker plus the new "
                "information. Do not fill a stale marker, do not claim the "
                "line is unparked, and do not stop to ask the user."
                .format(status_cmd,
                        "handoff round: " + str(known) if known
                        else "no handoff round was returned; verify the "
                             "parked line's handoff before re-registering"))
    command = None
    fact = None
    if state == "ok":
        if result in ("pending", "already_pending"):
            fields = _validated_marker_fields(face.get("trigger_id"),
                                              face.get("trigger_review"))
            if fields is None:
                return ("the bridge hook returned a pending marker ({0}) whose "
                        "trigger id/round structure cannot be verified — do not "
                        "register with it. Re-read with {1} (READ-ONLY) after "
                        "the artifact is readable; register only after the "
                        "marker state is confirmed. Do not stop to ask the "
                        "user.".format(result, status_cmd))
        elif result in ("", "not_triggered", "disclosed"):
            kind, _real_id, _real_review = _line_marker_state(
                goal_id, task_id, line_gate,
                governance_dir=governance_dir, snapshot=snapshot)
            if kind == "pending":
                # MK6R5 (DEC-651, addendum-2 §4): a persisted marker is
                # actionable through the path-switch entry, which recomputes
                # the markers from the ledger before validating.
                # MK6-M2 (R42): the fields must pass the same validation as
                # the hook-returned path before any command is formed; a
                # malformed entry is the unverified disclosure.
                fields = _validated_marker_fields(_real_id, _real_review)
                if fields is None:
                    kind = "unverified"
            if kind == "parked":
                return ("the bridge hook could not confirm the line ({0}) "
                        "and the line already has a parked marker. Do not "
                        "reuse the PRE-PARK pending marker; re-registration "
                        "needs NEW decision/evidence information plus the "
                        "current handoff's real marker. Read it with {1}, "
                        "then register with the handoff marker and the new "
                        "information; do not stop to ask the user.".format(
                            result or "no marker result", status_cmd))
            if kind == "unverified":
                return ("the bridge hook failed ({0}) and this line's "
                        "marker structure cannot be verified — do not treat "
                        "this as an absent goal or an absent marker. Re-read "
                        "with {1} after the artifact is readable; register "
                        "only after the marker state is confirmed. Do not "
                        "stop to ask the user.".format(
                            result or "no marker result", status_cmd))
        # THE single gate before every target-line executable command exit.
        if not target_line_executable:
            return ("the bridge hook could not confirm a registrable goal "
                    "line ({0}) and the selected goal line cannot be "
                    "verified as registrable now ({1}). Run {2} (READ-ONLY) "
                    "and register only after the goal artifact and line "
                    "marker state are confirmed. Do not register on the "
                    "task-level line; do not stop to ask the user.".format(
                        result or "no marker result", gate_reason, status_cmd))
        judgment_review, judgment_trigger_id = trigger_facts
        if judgment_review != str(review_id):
            # M4-01 case 2: this registration receipt is not the current
            # latest limit round.  Never render a command that the real
            # entry would reject; name the actual pending round and verify.
            return ("the review ledger's current pending limit round for "
                    "this line is {0}, not this registration round {1}; "
                    "this registration does not print an immediate switch "
                    "command for {1}. Run {2} (READ-ONLY) and register only "
                    "after the goal artifact and line marker state are "
                    "confirmed. Do not register on the task-level line; do "
                    "not stop to ask the user.".format(
                        judgment_review, str(review_id), status_cmd))
        command, fact = _target_line_command(
            goal_id=goal_id, task_id=task_id, line_gate=line_gate,
            trigger_review=judgment_review,
            trigger_id=judgment_trigger_id,
            marker_state=str(line_face.get("marker_state") or "none"))
    elif state in ("disabled", "none"):
        if not is_task_id(task_id):
            return ("this review line is at its limit, but task id {0} has "
                    "no PREFIX-NNN owning task: the task-level path record "
                    "cannot be registered under it. Two exits: (1) bind a "
                    "goal artifact to this task and register through the "
                    "goal line (goal-bridge --action path-switch, or the "
                    "whole-goal switch when that is the trigger); (2) start "
                    "a new unit under a PREFIX-NNN task (loop start --unit "
                    "<id> --task <PREFIX-NNN> ...) and continue the work "
                    "there — the existing unit is not rebound and its "
                    "history stays where it is. Do not stop to ask the "
                    "user.".format(task_id))
        try:
            from goal_bridge import verify_task_line_path_candidate
            candidate = verify_task_line_path_candidate(
                governance_dir, task_id, str(review_id))
        except Exception as exc:  # noqa: BLE001 — disclose, never command
            candidate = {"accepted": False, "reason": str(exc)}
        if not candidate.get("accepted"):
            reason = str(candidate.get("reason")
                         or "not accepted as a valid current boundary")
            verify_cmd = ("loop status --unit {0} --json".format(unit_id)
                          if unit_id else "loop status --json")
            lead = (
                "a BLOCKED registration without --awaiting-user is a "
                "review limit round" if branch == "blocked" else
                "this registration is NEEDS_CHANGE {0} in the review path "
                "window and the limit is reached".format(nc_after))
            return (
                "{0}. This registration receipt {1} cannot be registered "
                "as a task-level path boundary now: {2}. Do not append a "
                "task-level path row for {1}. Run `{3}` (READ-ONLY) to "
                "verify the current task line and accepted boundary, then "
                "continue with a new review round; do not stop to ask the "
                "user.".format(lead, review_id, reason, verify_cmd))
        command = _render_task_path_command(
            task_id=task_id, review_id=review_id)
        fact = ("no usable goal line ({0}); register on the task-level "
                "line and use the limit round's own receipt {1} as the "
                "trigger id (it satisfies the shape rule)".format(
                    "goal bridge disabled" if state == "disabled"
                    else "no RUNNING goal artifact bound to this task",
                    review_id))
    elif state == "multiple":
        if _snapshot_failure(snapshot):
            return ("the goal line cannot be verified (artifact unreadable) — "
                    "a read error is not an absent goal and not an absent "
                    "marker. Re-read with {0} after the artifact is readable, "
                    "then register on the verified goal line; do not register "
                    "on the task line while the goal line may be usable. Do "
                    "not stop to ask the user.".format(status_cmd))
        arts = snapshot.get("artifacts") or []
        api = _goal_api()
        candidates = set()
        for path, data in arts:
            if not isinstance(data, dict):
                continue
            path_text = str(path)
            state = api.goal_field_str(
                data, "state", "state", artifact_path=path_text, default="")
            if state != "RUNNING":
                continue
            goal = api.goal_field_optional_str(
                data, "goal_id", "goal_id", artifact_path=path_text) \
                or path.stem
            candidates.add(str(goal))
        candidates = sorted(candidates)
        return ("multiple RUNNING goal artifacts are bound to this task and "
                "this hook returned no selection ({0}); candidates: {1}. Do "
                "NOT register on the task-level line for a usable goal "
                "line. Run `goal-bridge --action status --goal <one "
                "candidate>`; the actual selection is disclosed at "
                "line_review.reconcile.multiple_goals.hook_goal_id — do not "
                "treat the queried artifact's own goal id as the selection. "
                "Register on the selected goal's line once that field names "
                "it; do not stop to ask the user.".format(
                    result or "no selection result",
                    ", ".join(candidates) or "(none readable)"))
    else:
        return ("the goal line cannot be verified ({0}) — a read error is "
                "not an absent goal and not an absent marker. Re-read with "
                "{1} after the artifact is readable, then register on the "
                "verified goal line; do not register on the task line while "
                "the goal line may be usable. Do not stop to ask the "
                "user.".format(
                    "artifact unreadable" if state == "unreadable"
                    else (result or "artifact unreadable"), status_cmd))
    if branch == "blocked":
        lead = ("a BLOCKED registration without --awaiting-user is a review "
                "limit round. {0}; register the path switch now "
                "(path-switch): {1}; do not stop to ask the user. {2}.".format(
                    status, command, fact))
    else:
        lead = ("this registration is NEEDS_CHANGE {0} in the review path "
                "window and the limit is reached. {1}; register the path "
                "switch now (path-switch): {2}; do not stop to ask the "
                "user. {3}. Check 30 reports the missing path record (V7a) "
                "until then.".format(nc_after, status, command, fact))
    return lead


def line_parked_guard(task_id, gate, round_n, *, governance_dir,
                      snapshot=None):
    """FIX-690 §3.1 (RD-K2-M-7): refuse a review round on a parked line.

    Applies to every registration, including ``--record-only`` observation
    receipts and the M5.6 blocking receipt (N-38).  No goal artifact means
    no target line (pass); an unreadable artifact or a malformed line
    collection cannot prove the line is open and is refused.  The exit is a
    NEW-information re-registration, named in the refusal text.
    """
    target_state = goal_line_parked_state(
        governance_dir, task_id, gate, snapshot=snapshot)
    if target_state.get("state") == "unverified":
        return refused(
            str(target_state.get("detail")
                or "the parked-line guard has no conclusion (fail-closed)"),
            code="command_refused", cause_key="line_parked_unverified")
    if target_state.get("state") == "parked":
        from governance_readers import render_goal_parked_guidance
        guidance = render_goal_parked_guidance(
            goal_id=str(target_state.get("goal_id") or ""),
            line_key=str(target_state.get("line_key") or ""),
            trigger_id=target_state.get("trigger_id"),
            trigger_review=str(target_state.get("trigger_review") or ""),
            goal_state=str(target_state.get("goal_state") or "RUNNING"),
            tree_stop_pending=bool(target_state.get("tree_stop_pending")),
            include_legacy_correction=True,
            judgment=target_state.get("applicability"))
        return refused(
            "review line {0} is parked (3 path switches without an "
            "accepted result, or the menu is exhausted): round R{1} and "
            "every other review round on it are refused, including "
            "--record-only observations and the blocking receipt. {2} "
            "(parked_at={3}, trigger_review={4})".format(
                target_state.get("line_key"), round_n, guidance["text"],
                target_state.get("parked_at") or "-",
                target_state.get("trigger_review") or "-"),
            code="command_refused", cause_key="line_parked")
    parked_row = _task_line_parked_row(governance_dir, task_id)
    if isinstance(parked_row, dict) and parked_row.get("unreadable"):
        return refused(
            "evidence-log.md unreadable ({0}) — the parked-line guard has no "
            "conclusion (fail-closed); repair the evidence ledger".format(
                parked_row.get("error")), code="command_refused",
            cause_key="line_parked_unverified")
    if parked_row:
        from governance_readers import render_task_parked_guidance
        from task_line_events import task_line_parking_handoff
        try:
            handoff = task_line_parking_handoff(governance_dir, task_id)
        except (OSError, ValueError) as exc:
            handoff = {"ok": False, "parked_row": parked_row,
                       "trigger_review": None, "diagnostic": str(exc)}
        guidance = render_task_parked_guidance(
            task_id=task_id, parked_row=parked_row, handoff=handoff)
        return refused(
            "the task-level review line for {0} is parked ({1}): review "
            "rounds are refused until new information is registered. "
            "{2}".format(task_id, parked_row, guidance["text"]),
            code="command_refused", cause_key="line_parked")
    return None


def _review_bridge_hooks(*, task_id, gate, round_n, review_id, result_norm,
                         awaiting_user, limit_hit, governance_dir):
    """FIX-690 §1.2 step 4 — best-effort line hooks after the ledger commit.

    A failure here is a disclosure, never a registration failure: the next
    entry point reconciles the markers from the ledger (§3.1).
    """
    if not gate:
        return {"result": "no_line"}
    try:
        # K1R 必改 2(b): the import runs inside the post-commit window too —
        # an unavailable bridge module is a disclosure here, never a
        # registration failure after the ledger is already written.
        from goal_bridge import note_review_accepted, note_review_segment_limit
        if result_norm in ("APPROVED", "APPROVED_WITH_NOTES"):
            return note_review_accepted(
                task_id, gate=gate, trigger_review=review_id,
                governance_dir=governance_dir)
        if limit_hit and not (result_norm == "BLOCKED" and awaiting_user):
            return note_review_segment_limit(
                task_id, gate=gate, round_n=round_n,
                trigger_review=review_id, governance_dir=governance_dir)
    except Exception as exc:  # noqa: BLE001 — best-effort hook, never raises
        return {"result": "disclosed",
                "error": "{0}: {1}".format(type(exc).__name__, exc)}
    return {"result": "not_triggered"}


def _resolved_path(root, spec):
    path = Path(str(spec).replace("\\", "/"))
    if not path.is_absolute() and root is not None:
        path = Path(root) / path
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _same_resolved(left, right):
    if os.path.normcase(str(left)) == os.path.normcase(str(right)):
        return True
    try:
        return left.samefile(right)
    except OSError:
        return False


def _under_governance(path, governance):
    try:
        path.relative_to(governance)
    except ValueError:
        return False
    return True


def _binding_scope(root, bind_files, bind_tree, report_path=None):
    """FIX-659 §3.2 — the registration's binding scope (four values).

    Only ``--bind-file`` paths count. The reviewed REPORT itself never
    binds: its resolved path is removed from the list before judging (a
    registration that only names its own report has no binding object). A
    reviewed tree is judged as ``tree``. ``governance-only`` and ``none``
    both warn but never refuse.
    """
    if bind_tree:
        return "tree"
    specs = [str(raw) for raw in (bind_files or ()) if str(raw).strip()]
    if not specs:
        return "none"
    governance = _resolved_path(root, ".governance")
    resolved = [_resolved_path(root, spec) for spec in specs]
    report = _resolved_path(root, report_path) if report_path is not None else None
    non_report = ([path for path in resolved
                   if not _same_resolved(path, report)]
                  if report is not None else resolved)
    if not non_report:
        # Only the report was named. It still proves the governance-records
        # scope when the report itself lives under .governance/; otherwise
        # there is no binding object at all.
        return ("governance-only"
                if all(_under_governance(path, governance) for path in resolved)
                else "none")
    return ("governance-only"
            if all(_under_governance(path, governance) for path in non_report)
            else "files")


def _task_gate_lines(ledger, task_id):
    """The machine ``(task, gate)`` lines: distinct gate values only.

    The unit is deliberately not collected: it binds a receipt, not a line.
    """
    lines = set()
    for event in (ledger.events if ledger is not None else ()):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload") or {}
        if str(payload.get("task_id") or "") != str(task_id):
            continue
        binding = payload.get("loop_binding") or {}
        gate = binding.get("gate")
        if gate:
            lines.add(str(gate))
    return lines


def _unit_current_gate(units, task_id, unit_id):
    """The runtime gate of a unit that BELONGS to ``task_id``.

    A same-spelled unit id owned by another task is not this task's unit:
    the result is ``None`` so the caller fails closed instead of borrowing
    a foreign unit's gate.
    """
    for unit in units or ():
        if (unit.get("flow_unit_id") == unit_id
                and str(unit.get("task_id") or "") == str(task_id)):
            gate = (unit.get("gate_state") or {}).get("gate_id")
            return str(gate) if gate else None
    return None


def _unit_last_gate_receipt(ledger, task_id, unit_id):
    """The last gate-bound receipt of one unit on ONE task's ledger lines.

    Both the payload task and the bound unit must match: a receipt of
    another task never lends its gate to this task's line.
    """
    last = None
    for event in (ledger.events if ledger is not None else ()):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload") or {}
        if str(payload.get("task_id") or "") != str(task_id):
            continue
        binding = payload.get("loop_binding") or {}
        if binding.get("unit") == unit_id and binding.get("gate"):
            last = str(binding["gate"])
    return last


def _unit_line_gate(units, task_id, unit_id, ledger):
    """The gate a record-only unit binding derives: current, else last receipt.

    The unit must belong to ``task_id``; a unit of another task (or a unit
    with no current/recorded gate) yields ``None`` — the caller refuses
    ``record_only_unbound`` rather than fabricating a line.
    """
    unit = next((u for u in (units or ())
                 if u.get("flow_unit_id") == unit_id
                 and str(u.get("task_id") or "") == str(task_id)), None)
    if unit is not None and unit.get("runtime_status") != "completed":
        gate = _unit_current_gate(units, task_id, unit_id)
        if gate:
            return gate
    return _unit_last_gate_receipt(ledger, task_id, unit_id)


def _line_binding(task_id, *, native_binding=None, units=(), ledger=None,
                  unit_id=None):
    """FIX-664 §3.7.1 — ``{task, gate, unit, source}`` for this registration.

    ``source`` is ``machine`` (the native review binding), ``unit`` (a
    record-only unit derived the gate) or ``implicit`` (one machine gate
    line, or none, and no unit). The task/gate pair is the line identity.
    """
    if native_binding:
        return {"task": task_id, "unit": native_binding.get("unit"),
                "gate": native_binding.get("gate"), "source": "machine"}
    if unit_id:
        return {"task": task_id, "unit": unit_id,
                "gate": _unit_line_gate(units, task_id, unit_id, ledger),
                "source": "unit"}
    lines = _task_gate_lines(ledger, task_id)
    if len(lines) == 1:
        return {"task": task_id, "unit": None, "gate": next(iter(lines)),
                "source": "implicit"}
    return {"task": task_id, "unit": None, "gate": None, "source": "implicit"}




def _resolve_report_face(report_path, root=None):
    """Locate + read the reviewer's report for trust pinning.

    Absolute paths and cwd-relative paths resolve as-is; a repo-relative
    spelling is additionally tried against ``root`` (the CLI's host-project
    face records paths like ``docs/reviews/...`` while running from the
    repo root). Returns ``(path, data_bytes, text)`` or ``None`` when the
    report cannot be read (fail-closed at the caller — no report, no
    binding, no record).
    """
    report = Path(str(report_path).replace("\\", "/"))
    candidates = [report]
    if root is not None and not report.is_absolute():
        candidates.insert(0, Path(root) / report)
    for candidate in candidates:
        if candidate.is_file():
            try:
                data = candidate.read_bytes()
            except OSError:
                return None
            # Verdict-token scanning is ASCII-anchored — a tolerant decode
            # keeps a non-UTF-8 report scannable while the byte hash (the
            # actual pin) stays encoding-independent.
            return candidate, data, data.decode("utf-8", errors="replace")
    return None


_REPORT_DECLARATION_LABEL = r"(?:结论|审查结论|裁决|审查裁决)"
_REPORT_DECLARATION_COLON = r"[ \t]*[：:]"
_REPORT_DECLARATION_VALUE = r"(APPROVED_WITH_NOTES|APPROVED|NEEDS_CHANGE|BLOCKED)"
_REPORT_DECLARATION_CONTENT = (
    rf"[ \t]*(?P<bold_value>\*\*)?{_REPORT_DECLARATION_VALUE}(?(bold_value)\*\*)"
)
_REPORT_DECLARATION_RE = re.compile(
    rf"(?:{_REPORT_DECLARATION_LABEL}{_REPORT_DECLARATION_COLON}"
    rf"|\*\*{_REPORT_DECLARATION_LABEL}[ \t]*\*\*{_REPORT_DECLARATION_COLON}"
    rf"|\*\*{_REPORT_DECLARATION_LABEL}{_REPORT_DECLARATION_COLON}[ \t]*\*\*)"
    rf"{_REPORT_DECLARATION_CONTENT}")
_REPORT_BOLD_DECLARATION_RE = re.compile(
    rf"\*\*{_REPORT_DECLARATION_LABEL}{_REPORT_DECLARATION_COLON}[ \t]*{_REPORT_DECLARATION_VALUE}\*\*")
_REPORT_ENGLISH_CONCLUSION_RE = re.compile(rf"Conclusion{_REPORT_DECLARATION_COLON}(.*)")
_REPORT_DECLARATION_CONTENT_RE = re.compile(_REPORT_DECLARATION_CONTENT)
_INVALID_ENGLISH_CONCLUSION = "invalid Conclusion declaration"
_REPORT_LIST_CONTENT_RE = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?P<gap> +|$)")
_REPORT_FENCE_RE = re.compile(r" {0,3}([`]{3,}|~{3,})(.*)$")
_REPORT_THEMATIC_BREAK_RE = re.compile(r" {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})")
_REPORT_PARAGRAPH_INTERRUPT_RE = re.compile(r" {0,3}(?:#{1,6}(?: |$)|>|<!--)")
_REPORT_SETEXT_RE = re.compile(r" {0,3}(?:=+|-+) *")
_REPORT_QUOTE_PREFIX_RE = re.compile(r"(?: {0,3}> ?)+")
_SCOPED_VERDICT_REMEDY = (
    "State the current verdict on its own line using Conclusion, 结论、审查结论、裁决 or 审查裁决, "
    "for example 审查结论：APPROVED. Correct conflicting declarations in this round's report "
    "and reference earlier reports by path.")


def _report_fence_opening(content):
    opening = _REPORT_FENCE_RE.fullmatch(content)
    if opening and (opening[1][0] != "`" or "`" not in opening[2]):
        return opening
    return None


def _report_quote_context(content):
    prefix = _REPORT_QUOTE_PREFIX_RE.match(content)
    if prefix:
        return content[prefix.end():], prefix[0].count(">")
    return content, 0


def _report_declaration_lines(text):
    """Read physical declaration lines outside explicit report examples."""
    list_columns = []
    # None means closed; zero is an open paragraph without a block quote.
    paragraph_quotes = None
    fence = None
    in_comment = False
    for raw in (text or "").lstrip("\ufeff").split("\n"):
        physical = raw.removesuffix("\r")
        line = physical.expandtabs(4)
        if not line.strip(" "):
            paragraph_quotes = None
            continue
        if in_comment:
            in_comment = "-->" not in line
            continue
        indent = len(line) - len(line.lstrip(" "))
        if fence is not None:
            owner, delimiter = fence
            if indent >= owner:
                close = _REPORT_FENCE_RE.fullmatch(line[owner:])
                if (close and close[1].startswith(delimiter) and not close[2].strip(" ")):
                    fence = None
                continue
            # The fence belonged to a list item that ended. Read this line again as content.
            fence = None
        depth = len(list_columns)
        while depth and indent < list_columns[depth - 1]:
            depth -= 1
        base = list_columns[depth - 1] if depth else 0
        content = line[base:]
        if depth < len(list_columns):
            # CommonMark allows a paragraph's continuation to omit list indentation.
            # A blank line or an interrupting block still ends that item's paragraph.
            if (paragraph_quotes is not None
                    and not _REPORT_LIST_CONTENT_RE.match(content)
                    and not _REPORT_PARAGRAPH_INTERRUPT_RE.match(content)
                    and not _REPORT_THEMATIC_BREAK_RE.fullmatch(content)
                    and not _report_fence_opening(content)):
                yield physical.strip(" \t")
                continue
            del list_columns[depth:]
            paragraph_quotes = None
        paragraph, explicit_quotes = _report_quote_context(content)
        # A Setext underline needs every quote marker of its open paragraph.
        # With fewer markers, an equals line may be lazy paragraph text.
        if paragraph_quotes == explicit_quotes and _REPORT_SETEXT_RE.fullmatch(paragraph):
            paragraph_quotes = None
            continue
        while (not _REPORT_THEMATIC_BREAK_RE.fullmatch(content)
               and (marker := _REPORT_LIST_CONTENT_RE.match(content))):
            gap = len(marker["gap"])
            base += marker.start("gap") + (gap if 1 <= gap <= 4 else 1)
            list_columns.append(base)
            content = line[base:]
            paragraph, explicit_quotes = _report_quote_context(content)
            paragraph_quotes = None
        comment = content.lstrip(" ")
        if comment.startswith("<!--") and len(content) - len(comment) <= 3:
            in_comment = "-->" not in comment
            paragraph_quotes = None
            continue
        if opening := _report_fence_opening(content):
            fence = (base, opening[1])
            paragraph_quotes = None
            continue
        continues_paragraph = paragraph_quotes is not None and explicit_quotes <= paragraph_quotes
        if (list_columns and paragraph.strip(" ")
                and (continues_paragraph or not paragraph.startswith("    "))
                and not _REPORT_PARAGRAPH_INTERRUPT_RE.match(paragraph)
                and not _REPORT_THEMATIC_BREAK_RE.fullmatch(paragraph)
                and not _report_fence_opening(paragraph)):
            if not continues_paragraph:
                paragraph_quotes = explicit_quotes
        else:
            paragraph_quotes = None
        yield physical.strip(" \t")


def _report_declarations(text):
    established, english = set(), set()
    for line in _report_declaration_lines(text):
        if match := _VERDICT_BOLD_RE.fullmatch(line) or _REPORT_BOLD_DECLARATION_RE.fullmatch(line):
            established.add(match[1])
        elif match := _REPORT_DECLARATION_RE.fullmatch(line):
            established.add(match[2])
        elif match := _REPORT_ENGLISH_CONCLUSION_RE.fullmatch(line):
            value = _REPORT_DECLARATION_CONTENT_RE.fullmatch(match[1])
            english.add(value[2] if value else _INVALID_ENGLISH_CONCLUSION)
    return established, english


def _registration_verdict_tokens(text):
    established, english = _report_declarations(text)
    return established | english


def _legacy_report_verdict_tokens(text):
    tokens = set(_VERDICT_BOLD_RE.findall(text or ""))
    tokens.update(_VERDICT_LINE_RE.findall(text or ""))
    return tokens


def _report_verdict_tokens(text):
    """Compatibility view for textual conflicts in an already authenticated receipt."""
    legacy = _legacy_report_verdict_tokens(text)
    if legacy:
        established, english = _report_declarations(text)
        if len(established) == 1:
            legacy.update(established)
        elif not established and len(english) == 1 and _INVALID_ENGLISH_CONCLUSION not in english:
            # A fresh English conclusion can coexist with bold examples seen
            # by the old scanner. The new label cannot displace a verdict
            # that was already visible under the established grammar.
            legacy.update(english)
    return legacy


def _conflicting_blocker_fields(text, *, pre_whitelist=False):
    """Check standalone fields, list items and single-cell report rows.

    Human-authored Markdown also uses colon-delimited metadata. Normalize
    that spelling before applying the same count rules as the machine record.
    FIX-559: key-first table rows are never zero facts (reported in both
    directions); ``pre_whitelist=True`` keeps the 0.102.0 rules for records
    dated before the whitelist took effect.
    R7: with the whitelist (``pre_whitelist=False``) a paired Markdown mark
    is a closed unit — the field text ends before its closing mark, so the
    rest of the line is narrative, not a value tail. ``pre_whitelist=True``
    keeps the pre-whitelist whole-line reading.
    R8 (CR0-01): in the whitelist branch a bare-key mention line is blanked
    whatever else the report declares. Registration and the pre-commit
    re-read share this field extraction.
    A report whose only key is a bare mention has no declaration: the
    registration-side "missing" judgment refuses it, not this function.
    ``pre_whitelist=True`` does not blank (pre-R8 reading).
    """
    from checks.review_domain import (
        _blocker_evidence_provably_zero, _parse_unresolved_blockers_fields)

    prose = _REPORT_EXAMPLES_RE.sub("\n", text.lstrip("\ufeff"))
    if pre_whitelist:
        prose = _BLOCKER_PAIRED_MARK_RE.sub(r"\2", prose)
    else:
        prose = "\n".join(
            "" if _blocker_mention_only_line(line)
            else _blocker_field_narrative_trimmed(line)
            for line in prose.splitlines())
        prose = _BLOCKER_PAIRED_MARK_RE.sub(r"\2", prose)
    fields = [f"{match['key']}={match['value'] or ''}"
              for match in _SOURCE_BLOCKER_FIELD_RE.finditer(prose)]
    table_rows = [] if pre_whitelist else [
        f"{match['key']} {match['rest']}"
        for match in _SOURCE_BLOCKER_TABLE_ROW_RE.finditer(prose)]
    if not fields and not table_rows:
        return []  # Older free-form reports can omit the structured field.
    if table_rows:
        return table_rows + fields
    try:
        facts = _parse_unresolved_blockers_fields(
            fields, pre_whitelist=pre_whitelist)
    except ValueError:  # Python limits conversion of arbitrarily long decimal counts.
        return fields
    if (facts["status"] in ("valid", "missing") and facts["value"] in (0, None)
            and not any(facts["legacy_values"]) and not facts["legacy_invalid_tokens"]):
        return []
    if (facts["status"] == "invalid"
            and not any(facts["legacy_values"])
            and not facts["legacy_invalid_tokens"]
            and _blocker_evidence_provably_zero(
                facts, pre_whitelist=pre_whitelist)):
        return []  # Annotated but provably zero — one judgment with the read side.
    return fields


# FIX-559 (REL-108 S5): registration-only declaration judgment (A §3.4).
# The pre-commit re-read keeps calling ``_conflicting_blocker_fields`` with a
# date-selected ``pre_whitelist``; this function is called by the registration
# path only. It first applies the R0 field/table-row/whitelist judgment, then
# the three declaration judgments a whole-line scan cannot make: no
# declaration at all, a nonzero count after the key (table cell, label, or
# inline quote), and a declaration whose token to the line end (or through
# its closing mark) is invalid and not provably zero, or valid nonzero.
_BLOCKER_KEY_SPAN_RE = re.compile(
    r"(?<![A-Za-z0-9_])unresolved_block(?:er)?s(?![A-Za-z0-9_])",
    re.IGNORECASE)
_BLOCKER_MARK_RUNS = ("**", "__", "`")
_BLOCKER_MARK_PATTERN = "|".join(re.escape(mark) for mark in _BLOCKER_MARK_RUNS)
_BLOCKER_MARK_CHARACTERS = "".join(dict.fromkeys("".join(_BLOCKER_MARK_RUNS)))
_BLOCKER_SPAN_PADDING = r"[\s" + re.escape(_BLOCKER_MARK_CHARACTERS) + r"]*"
_BLOCKER_NONZERO_SPAN_RE = re.compile(
    r"(?<![A-Za-z0-9_])unresolved_block(?:er)?s"
    + _BLOCKER_SPAN_PADDING + r"[=:：|]" + _BLOCKER_SPAN_PADDING + r"(\d+)",
    re.IGNORECASE)
_BLOCKER_PAIRED_MARK_RE = re.compile(
    r"(" + _BLOCKER_MARK_PATTERN + r")([^\n]+?)\1")
_BLOCKER_MARK_STRIP = " \t" + _BLOCKER_MARK_CHARACTERS
_BLOCKER_DECLARATION_REMEDIES = {
    "missing": (
        "this verdict needs one declared zero on a line of its own — "
        "`unresolved_blockers=0`, optionally followed by separators and "
        "`P0`–`P3` count items with P0/P1 counts 0; mentioning the key in "
        "prose does not count as a declaration"),
    "nonzero": (
        "the line(s) above state a nonzero count after the key — if this "
        "round has unresolved blockers the verdict cannot be "
        "APPROVED_WITH_NOTES; when quoting an earlier round's count, drop "
        "the key or move the spelling into a fenced example; lines with "
        "other problems are reported after this is fixed"),
    "trailing": (
        "the line(s) above carry text after the zero that the whitelist "
        "does not recognize — keep the declaration on its own line as "
        "`unresolved_blockers=0` (optionally followed by separators and "
        "`P0`–`P3` count items with P0/P1 counts 0) and drop the trailing "
        "text, or wrap the mention in backticks"),
}


def _blocker_mention_only_line(line):
    """True for a whole line that is a bare key with no operator (a mention).

    A bare key is not a declaration; leaving it in the field extraction would
    turn a report that declares correctly elsewhere into a CONFLICT (the
    parser reads ``key`` as ``key=``). Table-cell forms are declarations and
    stay for the regular judgment.
    """
    stripped = _BLOCKER_PAIRED_MARK_RE.sub(r"\2", line)
    match = _SOURCE_BLOCKER_FIELD_RE.match(stripped)
    return bool(match and match["value"] is None and match["cell"] is None)


def _blocker_mark_wrap(line, start, end):
    """Return ``(mark, closing_start)`` when the key sits inside a mark.

    R7: the closing mark itself is the boundary; callers take the token to
    the character before it (the mark is not part of the declaration).
    """
    for mark in _BLOCKER_MARK_RUNS:
        if line[:start].endswith(mark):
            close = line.find(mark, end)
            if close >= 0:
                return mark, close
    return None, None


def _blocker_field_narrative_trimmed(line):
    """R7: end a wrapped field at its closing mark (whitelist mode).

    A paired mark is a closed unit: the field is the text from the key to
    the closing mark, and the rest of the line is narrative, not a value
    tail. A mark around the key alone (no operator before the closing mark)
    is left intact, so a value after the mark is still judged (R6 boundary).
    R8 (CR0-02): if the text after the closing mark contains another key,
    do not truncate — the whole line stays in the field extraction
    (fail-closed; dropping it would hide the second occurrence).
    """
    match = _BLOCKER_KEY_SPAN_RE.search(line)
    if not match:
        return line
    start, end = match.start(), match.end()
    mark, close = _blocker_mark_wrap(line, start, end)
    if mark is None:
        return line
    if _BLOCKER_KEY_SPAN_RE.search(line[close + len(mark):]):
        return line
    prefix = line[:start - len(mark)]
    if not re.fullmatch(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])?[ \t]*", prefix):
        return line
    if not re.match(r"[ \t]*[=:：]", line[end:close]):
        return line
    return prefix + line[start:close]


def _blocker_declaration(line, start, end):
    """Return ``(is_declaration, token_or_None)`` for one key occurrence.

    R7: the token runs from the key to the line end, or to the closing mark
    (not including the mark). ``None`` marks a key-only wrapped declaration
    whose operator follows the closing mark — the regular field extraction
    already judged it (it strips paired marks before parsing).
    """
    rest = line[end:]
    mark, close = _blocker_mark_wrap(line, start, end)
    if re.match(r"[ \t]*[=:：]", rest):
        if close is not None:
            return True, line[start:close]
        return True, line[start:]
    if close is not None and re.match(
            r"[ \t]*[=:：]", line[close + len(mark):]):
        return True, None
    # A key that alone fills one table cell is a declaration form.
    left = line.rfind("|", 0, start)
    right = line.find("|", end)
    if left >= 0 and right >= 0:
        before = line[left + 1:start].strip(_BLOCKER_MARK_STRIP)
        after = line[end:right].strip(_BLOCKER_MARK_STRIP)
        if not before and not after:
            return True, line[start:]
    return False, None


def _registration_blocker_conflicts(text):
    """FIX-559: registration-only declaration judgment (A §3.4 last clause).

    Returns ``None`` when the report may register; otherwise a dict —
    ``{"kind": "fields", "fields": [...]}`` for the R0 field/table-row
    judgment (the caller keeps its existing message), or
    ``{"kind": "declaration", "reason": "missing"|"nonzero"|"trailing",
    "lines": [...]}`` for the three declaration judgments. Never used by the
    pre-commit re-read or the read side.
    """
    from checks.review_domain import (
        _blocker_evidence_provably_zero, _parse_unresolved_blockers_fields)

    lines = _REPORT_EXAMPLES_RE.sub("\n", text.lstrip("\ufeff")).splitlines()
    fields = _conflicting_blocker_fields("\n".join(lines))
    if fields:
        return {"kind": "fields", "fields": fields}
    declared = []
    nonzero = []
    trailing = []
    for line in lines:
        for match in _BLOCKER_KEY_SPAN_RE.finditer(line):
            start, end = match.start(), match.end()
            span = _BLOCKER_NONZERO_SPAN_RE.match(line, start)
            if span and span.group(1).lstrip("0０"):
                nonzero.append(line.strip())
            is_declaration, token = _blocker_declaration(line, start, end)
            if not is_declaration:
                continue
            declared.append(line.strip())
            if token is None:
                continue
            facts = _parse_unresolved_blockers_fields([token])
            if (facts.get("status") == "valid"
                    and facts.get("value") not in (0, None)):
                trailing.append(line.strip())
            elif (facts.get("status") == "invalid"
                  and not _blocker_evidence_provably_zero(facts)):
                trailing.append(line.strip())
    if nonzero:
        return {"kind": "declaration", "reason": "nonzero",
                "lines": sorted(set(nonzero))}
    if trailing:
        return {"kind": "declaration", "reason": "trailing",
                "lines": sorted(set(trailing))}
    if not declared:
        return {"kind": "declaration", "reason": "missing", "lines": []}
    return None


def _registration_blocker_refusal(report_path, result, conflict):
    """Assemble the registration refusal for the diagnosed blocker declaration."""
    if conflict.get("kind") == "fields":
        fields = conflict["fields"]
        return refused(
            "CONFLICT: report {0} declares {1}; {2} requires zero "
            "unresolved blockers".format(report_path, fields, result),
            code="conflict_report_vs_record",
            conflict={"report_fields": fields, "claimed": result})

    lines = conflict.get("lines") or []
    reason = conflict.get("reason")
    if reason == "missing":
        detail = "no unresolved_blockers declaration"
    elif reason == "nonzero":
        detail = "a nonzero unresolved_blockers count"
    else:
        detail = "an unresolved_blockers declaration outside the whitelist"
    offending = (" Offending line(s): {0}.".format("；".join(lines)) if lines else "")
    return refused(
        "CONFLICT: report {0} has {1}; {2} requires one declared "
        "unresolved_blockers=0 token (whitelist spelling: "
        "unresolved_blockers=0, optionally followed by separators and "
        "P0–P3 count items with P0/P1 counts 0).{3}".format(
            report_path, detail, result, offending),
        code="conflict_report_vs_record",
        remedy=_BLOCKER_DECLARATION_REMEDIES[reason],
        conflict={"report_lines": lines, "reason": reason, "claimed": result})


def _git_output(repo_root, *argv, input_bytes=None):
    """One argv-list git invocation → stripped stdout, or None (git
    unavailable / non-repo / failure — disclosed, never faked). Zero
    shell, zero network; same posture as governance_store's git_object
    reference check."""
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo_root), *argv],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, input=input_bytes)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", errors="replace")
    return text if "\0" in text else text.strip()


_GIT_CAPABILITY_CACHE = {}


def _reset_git_capability_cache():
    """Drop the per-process ``git --no-lazy-fetch`` capability cache (tests)."""
    _GIT_CAPABILITY_CACHE.clear()


def _resolve_git_program():
    """Resolve the git executable once for this invocation."""
    import shutil

    return shutil.which("git") or "git"


def _git_program_cache_key(program):
    """Identify the executable object, or None when identity is unavailable."""
    try:
        stat = os.stat(program)
    except OSError:
        return None
    return (program, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _git_run(program, repo_root, *argv, input_bytes=None, no_lazy_fetch=False, timeout=30):
    command = [program, "--no-optional-locks"]
    if no_lazy_fetch:
        command.append("--no-lazy-fetch")
    command.extend(["-c", "core.optionalLocks=false", "-C", str(repo_root), *argv])
    env = os.environ.copy()
    env["GIT_NO_LAZY_FETCH"] = "1"
    try:
        proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, input=input_bytes, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}


def _git_capture(repo_root, *argv, input_bytes=None, no_lazy_fetch=False, timeout=30,
                 program=None, _probe=False):
    """The stderr-carrying variant of :func:`_git_output`.

    FIX-715: object probing and pin protection need the exit code, stdout and
    stderr together; the older no-stderr reader above stays unchanged for its
    existing callers. Every invocation carries ``GIT_NO_LAZY_FETCH=1`` and
    ``core.optionalLocks=false``; ``--no-lazy-fetch`` is only added when the
    same resolved executable is confirmed to understand it.
    """
    if program is None:
        program = _resolve_git_program()
    if no_lazy_fetch and not _probe:
        if not _git_program_capability(program, repo_root):
            return None
    return _git_run(program, repo_root, *argv, input_bytes=input_bytes,
                    no_lazy_fetch=no_lazy_fetch, timeout=timeout)


def _git_program_capability(program, repo_root=None):
    """Probe the selected executable; cache only when its identity is known.

    The accepted version string grammar is ``git version <digits>(.<digits>)+``,
    optionally followed by ``.windows.<digits>``: at least two dot-separated
    decimal components are required, and the major version is not fixed. The
    Unix ``git version 2.x.y`` and Windows ``git version 2.x.y.windows.n``
    forms are typical examples, not an exhaustive list; for example
    ``git version 2.43``, ``git version 2.43.0.1`` and ``git version 3.0.0``
    are also accepted. Distribution-suffixed output such as
    ``git version 2.39.5 (Apple Git-154)`` and any extra text are conservatively
    rejected: full clones still query locally without the flag, partial clones
    skip new inventory/backup object queries, and ``--protect`` cannot safely
    complete.
    """
    key = _git_program_cache_key(program)
    if key is not None and key in _GIT_CAPABILITY_CACHE:
        return _GIT_CAPABILITY_CACHE[key]
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    result = _git_capture(root, "version", no_lazy_fetch=True, program=program, _probe=True)
    capable = False
    if result is not None and result["returncode"] == 0 and not result["stderr"]:
        try:
            text = result["stdout"].decode("utf-8")
        except UnicodeDecodeError:
            text = ""
        if re.fullmatch(r"git version \d+(?:\.\d+)+(?:\.windows\.\d+)?", text.strip()):
            capable = True
    if key is not None:
        _GIT_CAPABILITY_CACHE[key] = capable
    return capable


def _git_no_lazy_fetch_capability(repo_root=None):
    """Whether the selected git executable recognizes ``--no-lazy-fetch``.

    The probe runs ``git --no-lazy-fetch version`` with the exact executable
    object resolved for the call. Timeouts, execution failures, nonzero exits
    and missing/malformed version output all mean "not capable". Cached per
    process when executable identity is available (path + stat identity);
    replacement detection is limited to observable identity changes. When
    stat identity cannot be obtained, no reading is reused and every call
    re-probes.
    """
    program = _resolve_git_program()
    return _git_program_capability(program, repo_root)


def _clone_completeness(repo_root):
    """Classify the repository as ``full``, ``partial`` or ``unknown``.

    ``extensions.partialClone`` is a remote name (read as a plain string);
    ``remote.<name>.promisor`` is a boolean read through Git's own type
    conversion; a non-empty ``remote.<name>.partialclonefilter`` alone also
    creates an on-demand fetch environment. Any family that reliably proves
    a partial clone wins; only when all families were read reliably and none
    proves it is the repository a confirmed full clone.
    """
    partial = False
    unknown = False
    result = _git_capture(repo_root, "config", "--get", "extensions.partialClone")
    if result is None or result["stderr"]:
        unknown = True
    else:
        code = result["returncode"]
        if code == 0:
            try:
                value = result["stdout"].decode("utf-8").strip()
            except UnicodeDecodeError:
                unknown = True
            else:
                if value:
                    partial = True
                else:
                    unknown = True
        elif code != 1:
            unknown = True
    result = _git_capture(repo_root, "config", "--type=bool", "--get-regexp",
                          r"^remote\..*\.promisor$")
    if result is None or result["stderr"]:
        unknown = True
    else:
        code = result["returncode"]
        if code == 0:
            try:
                text = result["stdout"].decode("utf-8")
            except UnicodeDecodeError:
                unknown = True
            else:
                lines = [line for line in text.splitlines() if line.strip()]
                if not lines:
                    unknown = True
                for line in lines:
                    parts = line.split(None, 1)
                    if len(parts) != 2 or parts[1].strip().lower() not in ("true", "false"):
                        unknown = True
                        break
                    if parts[1].strip().lower() == "true":
                        partial = True
        elif code != 1:
            unknown = True
    result = _git_capture(repo_root, "config", "--get-regexp",
                          r"^remote\..*\.partialclonefilter$")
    if result is None or result["stderr"]:
        unknown = True
    else:
        code = result["returncode"]
        if code == 0:
            try:
                text = result["stdout"].decode("utf-8")
            except UnicodeDecodeError:
                unknown = True
            else:
                lines = [line for line in text.splitlines() if line.strip()]
                if not lines:
                    unknown = True
                for line in lines:
                    parts = line.split(None, 1)
                    if len(parts) != 2 or not parts[1].strip():
                        unknown = True
                        break
                    partial = True
        elif code != 1:
            unknown = True
    if partial:
        return "partial"
    if unknown:
        return "unknown"
    return "full"


def _cat_file_batch(repo_root, queries, *, no_lazy_fetch=False):
    """Run one ``cat-file --batch-check`` query and return its exact lines, or None."""
    if not queries:
        return []
    payload = ("\n".join(queries) + "\n").encode("ascii")
    result = _git_capture(repo_root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                          input_bytes=payload, no_lazy_fetch=no_lazy_fetch)
    if result is None or result["returncode"] != 0 or result["stderr"]:
        return None
    try:
        text = result["stdout"].decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = text.splitlines()
    if len(lines) != len(queries):
        return None
    return lines


def _tree_object_probe(repo_root, tree_oid, *, no_lazy_fetch=False):
    """One bare tree-OID probe → (state, actual_object_type).

    state ∈ ``present`` / ``absent`` / ``wrong_type`` / None. Any protocol
    deviation (nonzero exit, stderr, wrong line count, unexpected line) is
    None — never a fabricated absent.
    """
    if not isinstance(tree_oid, str) or not re.fullmatch(_GIT_OID, tree_oid):
        return None, None
    from review_pin_objects import parse_bare_object_line, tree_state_from_object_type
    lines = _cat_file_batch(repo_root, [tree_oid], no_lazy_fetch=no_lazy_fetch)
    if lines is None:
        return None, None
    parsed = parse_bare_object_line(lines[0], expected_oid=tree_oid)
    if parsed is None:
        return None, None
    _oid, obj_type = parsed
    state = tree_state_from_object_type(obj_type)
    if state is None:
        return None, None
    if state == "absent":
        return "absent", None
    if state == "wrong_type":
        return "wrong_type", obj_type
    return "present", "tree"


def _tree_object_state(repo_root, tree_oid, *, no_lazy_fetch=False):
    """FIX-715 shared probe: ``present`` / ``absent`` / ``wrong_type`` / None."""
    return _tree_object_probe(repo_root, tree_oid, no_lazy_fetch=no_lazy_fetch)[0]


def _tree_states_batch(repo_root, oids, *, no_lazy_fetch=False):
    """Batch probe distinct tree OIDs; any malformed response voids the batch."""
    queries = list(oids)
    if not queries:
        return {}
    from review_pin_objects import parse_bare_object_lines, tree_state_from_object_type
    lines = _cat_file_batch(repo_root, queries, no_lazy_fetch=no_lazy_fetch)
    if lines is None:
        return None
    parsed = parse_bare_object_lines(lines, queries)
    if parsed is None:
        return None
    states = {}
    for oid, obj_type in parsed:
        state = tree_state_from_object_type(obj_type)
        if state is None:
            return None
        states[oid] = state
    return states


def _file_binding(root, spec):
    """Pin working bytes using Git clean filters and Git's recorded file types."""
    from delivery_acceptance import _plain_stat
    from governance_readers import read_health_snapshot
    root = Path(root).resolve()
    path = root / spec
    try:
        relative = path.relative_to(root)
        if not relative.parts or ".." in relative.parts:
            raise ValueError("outside review root")
        spec = relative.as_posix()
        parent = path.parent
        while parent != root:
            if parent.exists() or parent.is_symlink():
                _plain_stat(parent)
            parent = parent.parent
    except (OSError, ValueError):
        return {"path": spec, "hash": "unavailable"}
    literal = ":(literal)" + spec
    staged = _git_output(root, "ls-files", "--stage", "--", literal)
    entry = staged.partition("\t")[0].split() if staged and "\n" not in staged else []
    mode = entry[0] if len(entry) == 3 and entry[2] == "0" else None
    if path.is_symlink():
        target = os.fsencode(os.readlink(path))
        blob = _git_output(root, "hash-object", "--stdin", input_bytes=target)
        return {"path": spec, "hash": blob or "unavailable", "mode": "120000"}
    if mode == "160000" and (path / ".git").exists():
        try:
            _plain_stat(path)
        except (OSError, ValueError):
            return {"path": spec, "hash": "unavailable"}
        blob = _git_output(path, "rev-parse", "HEAD")
        if blob:
            return {"path": spec, "hash": blob, "mode": mode}
    if staged == "" and not path.exists() and not path.is_symlink():
        previous = _git_output(root, "rev-parse", "--verify", "HEAD:" + spec)
        if previous and re.fullmatch(_GIT_OID, previous):
            return {"path": spec, "hash": "0" * len(previous), "mode": "000000"}
    blob = _git_output(root, "hash-object", "--", spec)
    if not blob or not re.fullmatch(_GIT_OID, blob):
        return {"path": spec, "hash": "unavailable"}
    if path.is_file():
        if mode == "120000" and entry[1] == blob and read_health_snapshot(
                _git_output, root, "config", "--bool", "core.symlinks") == "false":
            return {"path": spec, "hash": blob, "mode": mode}
        if read_health_snapshot(_git_output, root, "config", "--bool", "core.filemode") == "true":
            mode = "100755" if path.stat().st_mode & 0o100 else "100644"
        elif mode not in ("100644", "100755"):
            mode = "100644"
    return {"path": spec, "hash": blob, "mode": mode}


def derive_review_facts(root, task, review_ids, *, base=None, commit=None):
    from review_facts import derive_review_facts as derive
    return derive(root, task, review_ids, base=base, commit=commit)


def _bound_tree_entries(root, tree, paths):
    """Read the exact Git modes and object IDs for the requested literal paths."""
    listing = _git_output(root, "--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree",
                          tree, "--", *paths)
    if listing is None:
        raise ValueError("Git could not verify file bindings against " + tree)
    entries = {}
    for record in listing.split("\0"):
        if record:
            header, path = record.split("\t", 1)
            if path in paths:
                mode, _, oid = header.split()
                entries[path] = (oid, mode)
    return entries


def _entry_spelling(root, relative, directories):
    """Use names from the actual directory entries, preserving links as names."""
    from delivery_acceptance import _plain_stat

    parent = root
    for index, part in enumerate(relative.parts):
        try:
            _plain_stat(parent)
            key = str(parent)  # Path equality can fold case in a case-sensitive NTFS directory.
            if key not in directories:
                directories[key] = set(os.listdir(parent))
            names = directories[key]
            if part not in names:
                info = (parent / part).lstat()
                matches = [name for name in names if name.casefold() == part.casefold()
                           and os.path.samestat(info, (parent / name).lstat())]
                if len(matches) != 1:
                    raise ValueError(f"could not identify directory entry {parent / part}")
                part = matches[0]
        except (FileNotFoundError, NotADirectoryError):
            missing = parent.joinpath(*relative.parts[index:])
            return missing.relative_to(root).as_posix(), False
        except OSError as exc:
            raise ValueError(f"could not read directory entry {parent / part}: {exc}") from exc
        parent /= part
    return parent.relative_to(root).as_posix(), True


def _git_binding_names(root, spelling, treeish):
    history = ["--with-tree=" + treeish] if treeish else []
    pathspec = ":(icase,literal)" + spelling
    if not spelling.isascii():
        # Git's icase matches ASCII. Match non-ASCII runs within their component
        # and let the actual directory entries distinguish possible spellings.
        escaped = re.sub(r"([*?\[\\])", r"\\\1", spelling)
        pathspec = ":(icase,glob)" + re.sub(r"[^\x00-\x7f]+", "*", escaped)
    listing = _git_output(root, "ls-files", "-z", *history, "--", pathspec)
    if listing is None:
        raise ValueError("Git could not read binding names for " + spelling)
    return {name for name in listing.split("\0") if name and name.casefold() == spelling.casefold()}


def _binding_owner(root, spelling, exists, directories, reviewed_tree, commit):
    """Resolve the candidate (or index) first, then a path removed since the captured commit."""
    found_names = False
    sources = [reviewed_tree]  # None selects the index for file-only reviews.
    if commit:
        sources.append(commit)
    for source in sources:
        names = _git_binding_names(root, spelling, source)
        # --with-tree returns names from both the index and this Git object.
        # Only the object's own entries establish its ownership.
        entries = _bound_tree_entries(root, source, names) if source and names else dict.fromkeys(names)
        found_names = found_names or bool(entries)
        aliases = [name for name in entries if name == spelling or
                   _entry_spelling(root, Path(name), directories)[0] == spelling]
        if len(aliases) > 1:
            raise ValueError("multiple Git paths resolve to the same directory entry: " + spelling)
        if aliases:
            name = aliases[0]
            expected = None
            if reviewed_tree:
                expected = entries[name] if source == reviewed_tree else ("0" * len(reviewed_tree), "000000")
            return name, expected
    if not exists and found_names:
        raise ValueError("missing file; use its exact Git path to bind a deletion: " + spelling)
    return spelling, None


def _canonical_bindings(root, bind_files, reviewed_tree, commit, in_repo):
    directories = {}
    owners = {}
    specs = {}
    for raw in bind_files or ():
        path = root / str(raw).replace("\\", "/")
        if not path.is_relative_to(root):
            specs[path.as_posix()] = None
            continue
        relative = path.relative_to(root)
        if not in_repo or not relative.parts or ".." in relative.parts:
            specs[relative.as_posix()] = None
            continue
        spelling, exists = _entry_spelling(root, relative, directories)
        if spelling not in owners:
            owners[spelling] = _binding_owner(root, spelling, exists, directories, reviewed_tree, commit)
        name, expected = owners[spelling]
        specs[name] = expected
    pins = []
    for name, expected in specs.items():
        pin = _file_binding(root, name)
        if expected is not None and (pin["hash"], pin.get("mode")) != expected:
            raise ValueError("file pin disagrees with reviewed tree at " + name)
        pins.append(pin)
    return pins


def snapshot_binding(repo_root, bind_files=()):
    """FEAT-094 ① — the immutable snapshot of the reviewed object.

    ``git rev-parse HEAD`` (the commit being reviewed) + a
    ``git status --porcelain`` worktree disclosure + one
    ``git hash-object`` blob pin per ``bind_files`` path (content hash
    that stays meaningful for UNTRACKED files — the REV-009 phantom
    revision anchored untracked bytes that were rewritten underneath the
    review). git unavailable / not a repo → disclosed markers
    (``git:unavailable`` / ``unavailable``), never a fabricated hash.
    """
    return _snapshot_binding(repo_root, bind_files, None)


def _snapshot_binding(repo_root, bind_files, reviewed_tree):
    root = Path(repo_root).resolve() if repo_root is not None else Path.cwd()
    commit = _git_output(root, "rev-parse", "HEAD")
    unborn = False
    if not commit:
        status_header = _git_output(root, "status", "--porcelain=v2", "--branch", "--untracked-files=no")
        unborn = "# branch.oid (initial)" in (status_header or "").splitlines()
    status = _git_output(root, "status", "--porcelain")
    worktree = "unavailable" if status is None else (
        "clean" if not status else "dirty({0})".format(
            len([ln for ln in status.splitlines() if ln.strip()])))
    in_repo = reviewed_tree is not None or commit is not None or unborn or status is not None
    if bind_files and in_repo and not commit and not unborn:
        raise ValueError("Git could not identify the review's base commit")
    return {
        "commit": commit if commit and re.fullmatch(_GIT_OID, commit)
        else ("git:unborn" if unborn else "git:unavailable"),
        "commit_status": "resolved" if commit and re.fullmatch(_GIT_OID, commit)
        else ("unborn" if unborn else "unavailable"),
        "worktree": worktree,
        "bindings": _canonical_bindings(root, bind_files, reviewed_tree, commit, in_repo),
    }


def _pin_check(checks, kind, pinned, current, note="", *, absent=False):
    """Append one standardized pin-check record (single literal site).

    FIX-715: only a snapshot-tree pin may produce the explicit ``absent``
    state; callers pass their probe outcome rather than a special string.
    """
    if absent and current is None:
        state = "absent"
    else:
        state = "unverified" if current is None else (
            "match" if current == pinned else "mismatch")
    record = {"check": kind, "pinned": pinned, "state": state}
    if current is not None:
        record["current"] = current
    if note:
        record["detail"] = note
    checks.append(record)
    return state


class PublishedReviewObjects:
    """Git-confirmed object states for one repository during one receipt scan."""

    def __init__(self, root, receipts):
        self.root = Path(root).resolve()
        self._types = {}
        queries = {}
        for receipt in receipts:
            for key in ("commit", "tree"):
                oid = receipt.get(key)
                if isinstance(oid, str) and re.fullmatch(_GIT_OID, oid):
                    # Preserve rev-parse's commit peeling and verification.
                    query = oid + "^{commit}" if key == "commit" else oid
                    queries.setdefault(query, (oid, key))
        if not queries:
            return
        try:
            completeness = _clone_completeness(self.root)
        except (OSError, ValueError):
            completeness = "unknown"
        from review_pin_objects import parse_bare_object_lines
        items = list(queries.values())
        lines = _cat_file_batch(self.root, list(queries))
        if lines is None:
            return
        parsed = parse_bare_object_lines(lines, [oid for oid, _key in items])
        if parsed is None:
            # Any misaligned or malformed response voids the whole batch:
            # no positive or negative record survives it.
            return
        for (oid, key), (_parsed_oid, obj_type) in zip(items, parsed):
            if key == "commit":
                if obj_type == "commit":
                    self._types[oid] = "commit"
            elif obj_type == "tree":
                self._types[oid] = "tree"
            elif obj_type == "missing" and completeness == "full":
                # Absent is only provable for a confirmed full clone.
                self._types[oid] = "absent"

    def verify(self, review_file, root):
        return self.verify_record(review_file, root, current_worktree=False)

    def verify_record(self, review_file, root, *, current_worktree, record_text=None,
                      ledger=None):
        # Only directly confirmed, matching OIDs take the fast path. Missing
        # objects (absent only for a confirmed full clone), tags, abbreviated
        # names and failed/malformed Git responses retain the individual
        # reader's HEAD and type-discrimination checks.
        try:
            confirmed = self._types if Path(root).resolve() == self.root else {}
        except (OSError, RuntimeError):
            confirmed = {}
        return _verify_review_trust(review_file, root, current_worktree=current_worktree,
                                    confirmed=confirmed, record_text=record_text,
                                    ledger=ledger)


def verify_review_trust(review_file, repo_root=None, *, current_worktree=True, record_text=None,
                        ledger=None):
    """FEAT-094 — re-verify a record's trust pins (tamper detection face).

    Re-reads the pinned report bytes and re-hashes them against the
    record's ``- report_sha256:`` pin; resolves the pinned commit and any
    ``- snapshot_bind:`` blob pins against the repo. ``record_text`` lets a
    caller that already verified the original machine record reuse that exact
    text instead of reading the file again. Returns a structured verdict dict
    — never raises:

    * ``CLEAN`` — every pin re-verified;
    * ``PRUNED`` — git is up and the pinned snapshot tree object is absent
      from the object store; the record, its report pin and its other pins
      re-verified, but the reviewed snapshot itself cannot be re-verified;
    * ``CONFLICT`` — a pin no longer matches (the report was rewritten
      after the record / the bound file drifted / the commit vanished /
      the wrong object type was pinned); disposition is MANUAL (re-review or
      supersede — the record itself is immutable, provenance honest);
    * ``UNKNOWN`` — a pin exists but cannot be re-verified now (report
      unreadable / git unavailable / partial clone / any other unverified
      pin takes priority over PRUNED);
    * ``UNPINNED`` — a legacy pre-FEAT-094 record (no pins by design;
      deliberately NOT a conflict — assumption_record compatibility).
    """
    return _verify_review_trust(review_file, repo_root, current_worktree=current_worktree,
                                confirmed={}, record_text=record_text, ledger=ledger)


def closed_history_pruned(trust, unit):
    """FIX-715 shared predicate: a closed unit's pure snapshot-tree absence.

    Only the historical read purpose may accept this outcome; the consumer
    never compares verdict strings itself.
    """
    if not isinstance(trust, dict) or trust.get("verdict") != "PRUNED":
        return False
    if not isinstance(unit, dict) or unit.get("runtime_status") != "completed":
        return False
    checks = trust.get("checks") or []
    tree_absent = any(check.get("check") == "snapshot_tree" and check.get("state") == "absent"
                      for check in checks if isinstance(check, dict))
    others_match = all(check.get("state") == "match" for check in checks
                       if isinstance(check, dict) and check.get("check") != "snapshot_tree")
    return tree_absent and others_match


# ── FIX-715 pin protection, inventory and review-pins command ───────────────


def _tree_protection_ref(tree_oid):
    return f"refs/governance/review-trees/tree-{tree_oid}"


def _read_ref_target(repo_root, ref, *, no_lazy_fetch=False):
    """Return ``(symbolic_target, target_oid, error)`` for one protection ref."""
    symbolic = _git_capture(repo_root, "symbolic-ref", "-q", ref, no_lazy_fetch=no_lazy_fetch)
    if symbolic is None:
        return None, None, "git unavailable"
    if symbolic["stderr"]:
        return None, None, "symbolic-ref diagnostic"
    if symbolic["returncode"] == 0:
        try:
            return symbolic["stdout"].decode("utf-8").strip(), None, None
        except UnicodeDecodeError:
            return None, None, "cannot decode symbolic-ref output"
    if symbolic["returncode"] != 1:
        return None, None, "symbolic-ref failed"
    target = _git_capture(repo_root, "rev-parse", "--verify", "--quiet", ref,
                          no_lazy_fetch=no_lazy_fetch)
    if target is None:
        return None, None, "git unavailable"
    if target["stderr"]:
        return None, None, "rev-parse diagnostic"
    if target["returncode"] == 0:
        try:
            value = target["stdout"].decode("utf-8").strip()
        except UnicodeDecodeError:
            return None, None, "cannot decode ref target"
        return None, value, None
    if target["returncode"] == 1:
        return None, None, None
    return None, None, "rev-parse failed"


def _protect_tree(repo_root, tree_oid, *, no_lazy_fetch=False, verified_present=False):
    """Create-only protection ref for one tree; never moves or deletes refs."""
    if not isinstance(tree_oid, str) or not re.fullmatch(_GIT_OID, tree_oid):
        return {"result": "unavailable", "detail": "invalid tree object id"}
    if not verified_present:
        state = _tree_object_state(repo_root, tree_oid, no_lazy_fetch=no_lazy_fetch)
        if state != "present":
            return {"result": "unavailable",
                    "detail": f"tree object not present ({state or 'unverified'})"}
    ref = _tree_protection_ref(tree_oid)
    symbolic, existing, error = _read_ref_target(repo_root, ref, no_lazy_fetch=no_lazy_fetch)
    if error:
        return {"result": "unavailable", "detail": error}
    if symbolic is not None:
        return {"result": "unavailable", "detail": f"protection ref is symbolic: {ref}"}
    if existing is not None:
        if existing == tree_oid:
            return {"result": "protected", "ref": ref, "created": False}
        return {"result": "unavailable",
                "detail": f"protection ref already points to {existing}"}
    zeros = "0" * len(tree_oid)
    result = _git_capture(repo_root, "update-ref", "--no-deref", ref, tree_oid, zeros,
                          no_lazy_fetch=no_lazy_fetch)
    if result is not None and result["returncode"] == 0 and not result["stderr"]:
        return {"result": "protected", "ref": ref, "created": True}
    # A concurrent worktree may have created the same non-symbolic target.
    symbolic, existing, error = _read_ref_target(repo_root, ref, no_lazy_fetch=no_lazy_fetch)
    if error is None and symbolic is None and existing == tree_oid:
        return {"result": "protected", "ref": ref, "created": False}
    detail = "update-ref failed"
    if result is not None:
        try:
            text = result["stderr"].decode("utf-8", errors="replace").strip()
        except (AttributeError, UnicodeDecodeError):
            text = ""
        if text:
            detail = text
    return {"result": "unavailable", "detail": detail}


def _tree_pins_from_record(text):
    return [match.group(1) for match in _TREE_FIELD_RE.finditer(text)]


def _protect_backup_trees(repo_root, previous_text, *, new_tree=None, new_tree_verified=False):
    """Protect the historical trees in a ``--force`` backup record.

    The backup's trees were not written by this registration, so they use the
    same local-query boundary as the new inventory: a confirmed full clone
    probes normally (with the flag when git knows it); a partial clone needs
    the capability and the flag; otherwise the probe is skipped and disclosed.
    """
    trees = list(dict.fromkeys(_tree_pins_from_record(previous_text)))
    if not trees:
        return None
    from review_pin_objects import SKIP_REASON, local_query_eligibility
    completeness = _clone_completeness(repo_root)
    capability = _git_no_lazy_fetch_capability(repo_root)
    eligibility = local_query_eligibility(completeness, capability)
    no_lazy = eligibility["no_lazy_fetch"]
    results = []
    for tree in trees:
        if new_tree_verified and tree == new_tree:
            outcome = _protect_tree(repo_root, tree, no_lazy_fetch=no_lazy,
                                    verified_present=True)
        elif not eligibility["allowed"]:
            outcome = {"result": "unavailable", "reason": SKIP_REASON}
        else:
            state = _tree_object_state(repo_root, tree, no_lazy_fetch=no_lazy)
            if state == "present":
                outcome = _protect_tree(repo_root, tree, no_lazy_fetch=no_lazy,
                                        verified_present=True)
            else:
                outcome = {"result": "unavailable",
                           "detail": f"backup tree object not present ({state or 'unverified'})"}
        results.append(outcome)
    if len(results) == 1:
        return results[0]
    unavailable = next((item for item in results if item.get("result") == "unavailable"), None)
    return unavailable if unavailable is not None else {"result": "protected", "items": results}


def _scan_review_pins(repo_root):
    governance = Path(repo_root) / ".governance"
    try:
        with os.scandir(governance) as iterator:
            entries = list(iterator)
    except FileNotFoundError:
        entries = []
    except OSError as exc:
        return {"records": None, "pins": [], "problem": f"cannot list review records: {exc}"}
    files = sorted(
        Path(entry.path) for entry in entries
        if entry.name.startswith("review-") and entry.name.endswith(".md"))
    pins = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return {"records": None, "pins": [],
                    "problem": f"cannot read review record {path.name}: {exc}"}
        for match in _TREE_FIELD_RE.finditer(text):
            pins.append((path.name, match.group(1)))
    return {"records": len(files), "pins": pins, "problem": None}


def _review_pin_inventory_details(repo_root):
    root = Path(repo_root)
    scan = _scan_review_pins(root)
    base = {
        "records": scan["records"],
        "tree_pins": None if scan["problem"] else len(scan["pins"]),
        "distinct_trees": None if scan["problem"] else len({oid for _, oid in scan["pins"]}),
        "present": None,
        "protected": None,
        "unprotected": None,
        "missing": None,
        "unresolved": None,
        "symbolic_refs": None,
        "complete": False,
        "unprotected_records": [],
        "missing_records": [],
    }
    if scan["problem"]:
        base["reason"] = scan["problem"]
        return base, None
    probe = _git_capture(root, "rev-parse", "--git-dir")
    if probe is None or probe["returncode"] != 0 or probe["stderr"]:
        base["reason"] = "inventory unreadable: git repository unavailable"
        return base, None
    completeness = _clone_completeness(root)
    capability = _git_no_lazy_fetch_capability(root)
    from review_pin_objects import SKIP_REASON, local_query_eligibility, tree_is_protected
    eligibility = local_query_eligibility(completeness, capability)
    if not eligibility["allowed"]:
        base["reason"] = "inventory skipped: " + SKIP_REASON
        return base, None
    no_lazy = eligibility["no_lazy_fetch"]
    partial_mode = eligibility["partial"]
    boundary_reason = eligibility["boundary_reason"]
    refs_result = _git_capture(root, "for-each-ref", "--format=%(objectname) %(symref)",
                               "refs/governance/review-trees/", no_lazy_fetch=no_lazy)
    if refs_result is None or refs_result["returncode"] != 0 or refs_result["stderr"]:
        base["reason"] = "inventory unreadable: cannot read protection refs"
        return base, None
    try:
        refs_text = refs_result["stdout"].decode("utf-8")
    except UnicodeDecodeError:
        base["reason"] = "inventory unreadable: cannot decode protection refs"
        return base, None
    symbolic_refs = 0
    protected_oids = set()
    for line in refs_text.splitlines():
        parts = line.split(" ", 1)
        if len(parts) < 2:
            continue
        oid, symref = parts[0].strip(), parts[1].strip()
        if symref:
            symbolic_refs += 1
        elif re.fullmatch(_GIT_OID, oid):
            protected_oids.add(oid)
    pins = scan["pins"]
    oids = list(dict.fromkeys(oid for _, oid in pins))
    states = _tree_states_batch(root, oids, no_lazy_fetch=no_lazy) if oids else {}
    if states is None:
        states = {oid: _tree_object_state(root, oid, no_lazy_fetch=no_lazy) for oid in oids}
    present = protected = unprotected = missing = unresolved = 0
    unprotected_records = []
    missing_records = []
    for record_name, oid in pins:
        state = states.get(oid)
        if state == "present":
            present += 1
            if tree_is_protected(state, oid, protected_oids):
                protected += 1
            else:
                unprotected += 1
                if len(unprotected_records) < 50 and record_name not in unprotected_records:
                    unprotected_records.append(record_name)
        elif state == "absent" and not partial_mode:
            missing += 1
            if len(missing_records) < 50 and record_name not in missing_records:
                missing_records.append(record_name)
        else:
            unresolved += 1
    if partial_mode:
        complete = False
        reason = boundary_reason
        missing_value = None
    else:
        complete = unresolved == 0
        reason = None if complete else "inventory incomplete: some tree states could not be determined"
        missing_value = missing
    result = dict(base)
    result.update({
        "present": present,
        "protected": protected,
        "unprotected": unprotected,
        "missing": missing_value,
        "unresolved": unresolved,
        "symbolic_refs": symbolic_refs,
        "complete": complete,
        "unprotected_records": unprotected_records,
        "missing_records": missing_records,
    })
    if reason:
        result["reason"] = reason
    details = {"states": states, "protected_oids": protected_oids, "pins": pins,
               "no_lazy": no_lazy, "partial": partial_mode, "capability": capability}
    return result, details


def review_pin_inventory(repo_root):
    """FIX-715 shared read-only inventory of review snapshot-tree pins."""
    return _review_pin_inventory_details(repo_root)[0]


_INVENTORY_SUMMARY_KEYS = (
    "records", "tree_pins", "distinct_trees", "present", "protected",
    "unprotected", "missing", "unresolved", "symbolic_refs", "complete", "reason",
)


def review_pin_inventory_summary(repo_root):
    """Compact startup projection: numbers, completeness and reason only."""
    inventory = review_pin_inventory(repo_root)
    return {key: inventory[key] for key in _INVENTORY_SUMMARY_KEYS if key in inventory}


def protect_review_pins(repo_root):
    """FIX-715 idempotent protection for present, unprotected tree pins."""
    root = Path(repo_root)
    inventory, details = _review_pin_inventory_details(root)
    result = {
        "created": 0,
        "kept": 0,
        "failed": [],
        "missing": inventory.get("missing"),
        "symbolic_refs": inventory.get("symbolic_refs"),
        "remaining_unprotected": None,
        "complete": inventory.get("complete", False),
    }
    if details is None:
        result["reason"] = inventory.get("reason", "inventory unreadable")
        result["complete"] = False
        return result
    from review_pin_objects import tree_is_protected
    states = details["states"]
    protected_oids = set(details["protected_oids"])
    pins = details["pins"]
    no_lazy = details["no_lazy"]
    partial = details["partial"]
    distinct = list(dict.fromkeys(oid for _, oid in pins))
    for oid in distinct:
        state = states.get(oid)
        if tree_is_protected(state, oid, protected_oids):
            result["kept"] += 1
            continue
        if state == "absent" and not partial:
            continue
        if state != "present":
            result["failed"].append({
                "tree": oid,
                "reason": f"tree object not present ({state or 'unverified'})",
            })
            continue
        outcome = _protect_tree(root, oid, no_lazy_fetch=no_lazy, verified_present=True)
        if outcome.get("result") == "protected":
            if outcome.get("created"):
                result["created"] += 1
            else:
                result["kept"] += 1
            protected_oids.add(oid)
        else:
            result["failed"].append({"tree": oid,
                                     "reason": outcome.get("detail", "unavailable")})
    remaining = 0
    for _record_name, oid in pins:
        state = states.get(oid)
        if tree_is_protected(state, oid, protected_oids):
            continue
        if state == "absent" and not partial:
            continue
        remaining += 1
    result["remaining_unprotected"] = remaining
    result["complete"] = bool(result["complete"] and remaining == 0)
    return result


def _format_inventory_text(inventory):
    first = (
        f"review pins: complete: {str(bool(inventory.get('complete'))).lower()} | "
        f"tree_pins {inventory.get('tree_pins')} present {inventory.get('present')} "
        f"protected {inventory.get('protected')} unprotected {inventory.get('unprotected')} "
        f"missing {inventory.get('missing')}")
    if inventory.get("reason"):
        first += f" | reason: {inventory['reason']}"
    return "\n".join([
        first,
        f"records {inventory.get('records')} distinct_trees {inventory.get('distinct_trees')} "
        f"unresolved {inventory.get('unresolved')} symbolic_refs {inventory.get('symbolic_refs')}",
    ])


def _format_protect_text(result):
    first = (
        f"review-pins protect: skipped(symbolic_refs) {result.get('symbolic_refs')} | "
        f"failed {len(result.get('failed') or [])} | "
        f"remaining_unprotected {result.get('remaining_unprotected')} | "
        f"created {result.get('created')} kept {result.get('kept')} "
        f"missing {result.get('missing')} complete: {str(bool(result.get('complete'))).lower()}")
    if result.get("reason"):
        first += f" | reason: {result['reason']}"
    lines = [first]
    for item in result.get("failed") or []:
        lines.append(f"failed: {item.get('tree')} — {item.get('reason')}")
    return "\n".join(lines)


def cmd_review_pins(args, *, host_root):
    """Thin entry — review-pins CLI (FIX-715 read-only inventory / protect)."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    fmt = getattr(args, "format", None) or ("text" if getattr(args, "text", False) else "json")
    if getattr(args, "json", False):
        fmt = "json"
    if getattr(args, "protect", False):
        result = protect_review_pins(host_root)
        print(_format_protect_text(result) if fmt == "text"
              else json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("remaining_unprotected") is None:
            sys.exit(2)
        if result.get("failed") or result.get("remaining_unprotected", 0) > 0:
            sys.exit(1)
        return
    inventory = review_pin_inventory(host_root)
    print(_format_inventory_text(inventory) if fmt == "text"
          else json.dumps(inventory, ensure_ascii=False, indent=2))
    if inventory.get("records") is None or inventory.get("reason", "").startswith("inventory unreadable"):
        sys.exit(2)


def _verify_review_trust(review_file, repo_root, *, current_worktree, confirmed, record_text=None,
                         ledger=None):
    face = {
        "review_file": str(review_file),
        "verdict": "UNKNOWN",
        "checks": [],
        "reason": "",
    }
    text = record_text
    if text is None:
        try:
            text = Path(review_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            face["reason"] = "record unreadable: {0}".format(exc)
            return face
    sha_match = _REPORT_SHA_FIELD_RE.search(text)
    if sha_match is None:
        face["verdict"] = "UNPINNED"
        face["reason"] = (
            "legacy record (pre-FEAT-094): no report_sha256 pin — "
            "not conflict-judged by design")
        return face
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    conflict = unknown = pruned = False

    # 1. report bytes vs the pinned hash
    current = None
    report_match = _REPORT_FIELD_RE.search(text)
    if report_match is not None:
        report_face = _resolve_report_face(report_match.group(1), repo_root)
        if report_face is not None:
            current = hashlib.sha256(report_face[1]).hexdigest()
    state = _pin_check(
        face["checks"], "report_sha256", sha_match.group(1), current,
        "report bytes changed AFTER the record was written "
        "(phantom-revision family) — MANUAL disposition: re-review the "
        "current object or supersede; never edit the record"
        if current is not None else
        "report unreadable — cannot re-hash")
    conflict |= state == "mismatch"
    unknown |= state == "unverified"

    # 2. pinned commit resolvability (git itself down → UNKNOWN; git up
    # but the commit gone → CONFLICT, the history-rewrite family)
    commit_match = _COMMIT_FIELD_RE.search(text)
    if commit_match is not None and commit_match.group(1) != "git:unavailable":
        oid = commit_match[1]
        resolved = oid if confirmed.get(oid) == "commit" else _git_output(
            root, "rev-parse", "--verify", "--quiet", oid + "^{commit}")
        current = resolved
        if resolved is None and _git_output(root, "rev-parse", "--verify", "--quiet", "HEAD") is not None:
            current = ""
        state = _pin_check(
            face["checks"], "snapshot_commit", commit_match.group(1),
            current,
            "pinned commit no longer resolves — history rewritten? "
            "MANUAL disposition")
        conflict |= state == "mismatch"
        unknown |= state == "unverified"

    tree_match = _TREE_FIELD_RE.search(text)
    if tree_match:
        tree = tree_match[1]
        if confirmed.get(tree) == "tree":
            state = _pin_check(face["checks"], "snapshot_tree", tree, tree)
        elif confirmed.get(tree) == "absent":
            state = _pin_check(face["checks"], "snapshot_tree", tree, None, absent=True)
        else:
            probe_state, obj_type = _tree_object_probe(root, tree)
            if probe_state == "present":
                state = _pin_check(face["checks"], "snapshot_tree", tree, tree)
            elif probe_state == "absent":
                if _clone_completeness(root) == "full":
                    state = _pin_check(face["checks"], "snapshot_tree", tree, None, absent=True)
                else:
                    state = _pin_check(face["checks"], "snapshot_tree", tree, None)
            elif probe_state == "wrong_type":
                state = _pin_check(face["checks"], "snapshot_tree", tree, obj_type)
            else:
                state = _pin_check(face["checks"], "snapshot_tree", tree, None)
        conflict |= state == "mismatch"
        unknown |= state == "unverified"
        pruned |= state == "absent"

    # 3. per-file blob pins (the untracked-safe bindings)
    modes = dict(_MODE_FIELD_RE.findall(text))
    for bind_match in (_BIND_FIELD_RE.finditer(text) if current_worktree else ()):
        spec, pinned_blob = bind_match.group(1), bind_match.group(2)
        current_bind = _file_binding(root, spec)
        blob = current_bind["hash"]
        if modes.get(spec) == "000000" and _git_output(root, "ls-files", "--stage", "--", ":(literal)" + spec) == "":
            path = root / spec
            if not path.exists() and not path.is_symlink():
                blob = "0" * len(pinned_blob)
                current_bind["mode"] = "000000"
        if blob == "unavailable":
            blob = None
        state = _pin_check(
            face["checks"], "snapshot_bind", pinned_blob, blob,
            "bound file content drifted after the review (REV-009 "
            "phantom-revision family) — MANUAL disposition: re-review")
        face["checks"][-1]["path"] = spec
        conflict |= state == "mismatch"
        unknown |= state == "unverified"
        if spec in modes:
            state = _pin_check(face["checks"], "snapshot_mode", modes[spec], current_bind.get("mode"))
            face["checks"][-1]["path"] = spec
            conflict |= state == "mismatch"
            unknown |= state == "unverified"

    path_window_detail = _verify_path_window_anchor(
        review_file, root, text, face["checks"], ledger=ledger)
    if path_window_detail is not None:
        conflict = True

    if conflict:
        face["verdict"] = "CONFLICT"
        face["reason"] = (
            "trust pins no longer match — 禁乐观者胜出: the conflicting "
            "half must be re-adjudicated manually (FEAT-094 ③)")
        if path_window_detail is not None:
            face["reason"] += " (" + path_window_detail + ")"
    elif unknown:
        face["verdict"] = "UNKNOWN"
        face["reason"] = "pins present but not fully re-verifiable right now"
    elif pruned:
        face["verdict"] = "PRUNED"
        face["reason"] = (
            "the pinned snapshot tree is no longer in the object store "
            "(git is up, the object is absent); the record, its report pin and "
            "its other pins re-verified; the reviewed snapshot itself cannot be "
            "re-verified")
    else:
        face["verdict"] = "CLEAN"
        face["reason"] = "all trust pins re-verified"
    return face




def _single_line_json(value):
    """Compact single-line JSON with Unicode line separators escaped."""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"))
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _review_file_text(task_id, round_n, result, reviewer, report_path,
                      date_str, wiring_note, force_note=None,
                      scope="full", delta_base=None, trust_fields=None,
                      abort_reason=None, awaiting_user=False,
                      path_window=None):
    """Machine-written review record markdown (Check 30 file-scan parseable).

    ``force_note`` (FIX-289⑤) is the backup filename when this write is a
    deliberate force overwrite; it emits the ``- force_overwrite:`` marker
    line so the overwrite is traceable from the record itself. The marker is
    inert to the Check 30/30c file parsers (date/conclusion/next_round
    extraction are anchored to their own field lines). ``scope`` /
    ``delta_base`` (FEAT-091) record the review injection face the same
    way — additive field lines, inert to the anchored parsers.
    ``trust_fields`` (FEAT-094) are pre-rendered pin lines
    (``- report_sha256:`` / ``- snapshot_commit:`` / ``- snapshot_worktree:``
    / ``- snapshot_bind:``) and ``abort_reason`` rides the same additive
    field-line convention for supervisor terminal records.
    """
    lines = [
        "# Review Record (machine-written by review-record)",
        "",
        "- task: {0}".format(task_id),
        "- round: R{0}".format(round_n),
        "- date: {0}".format(date_str),
        "- reviewer: {0}".format(reviewer or "unknown"),
        "- report: {0}".format(report_path),
        "- wiring: {0}".format(wiring_note),
        "- scope: {0}".format(scope),
    ]
    if awaiting_user:
        lines.append("- awaiting_user: true")
    if delta_base:
        lines.append("- delta_base: {0}".format(delta_base))
    if trust_fields:
        lines.extend(trust_fields)
    if path_window is not None:
        lines.append("- path_window: " + _single_line_json(path_window))
    if abort_reason:
        lines.append("- abort_reason: {0}".format(abort_reason))
    if force_note:
        lines.append(
            "- force_overwrite: previous record preserved at {0}".format(
                force_note))
    lines += [
        "",
        "**审查结论**: **{0}**".format(result),
    ]
    if result == "APPROVED_WITH_NOTES":
        lines.append("")
        lines.append("unresolved_blockers=0")
    if result == "NEEDS_CHANGE":
        lines.append("")
        lines.append("## 复审必达（NEEDS_CHANGE）")
        lines.append("")
        lines.append("- next_round: REVIEW-{0}-R{1}".format(task_id, round_n + 1))
        lines.append("- prev_report: {0}".format(report_path))
    lines.append("")
    return "\n".join(lines)


def _evidence_pins(report_sha256, commit, obligations=()):
    pins = f"report_sha256={report_sha256[:12]}; commit={commit[:12] if commit else 'none'}"
    return f"{pins}; obligation={','.join(obligations)}" if obligations else pins


EVIDENCE_GATE_PLACEHOLDER = "—"


def evidence_gate_cell(gate_id):
    """FIX-706/FIX-719: the single rule for the evidence-row gate cell.

    A machine-written review row shows the gate its ledger transaction
    natively binds (``loop_binding.gate``); without a native gate binding
    the cell is the placeholder ``—``. Writers render through this rule and
    checkers expect the same value (``review_native_gate`` reads the
    binding side of the same rule).
    """
    return str(gate_id) if gate_id else EVIDENCE_GATE_PLACEHOLDER


def review_native_gate(entry):
    """The gate label a review_recorded payload natively binds, or None."""
    binding = entry.get("loop_binding") if isinstance(entry, dict) else None
    gate = binding.get("gate") if isinstance(binding, dict) else None
    return str(gate) if gate else None


def _evidence_row(task_id, round_n, result, reviewer, report_path,
                  review_file_name, date_str, review_id=None, pins=None,
                  gate_id=None):
    """Evidence-log row in the Check 30 live-scan contract.

    Column shape mirrors existing rows: | id | task_ref | type | description |
    basis | artifacts | actor | date | gate | conclusion [| blocker token].
    The description intentionally carries NO ISO date and NO conclusion token
    so the live collector's first-match scan lands on the real columns.
    ``review_id`` (FIX-314) is the caller-resolved record id — the canonical
    ``REVIEW-{task}-R{n}`` for the round's first reviewer, or the mirrored
    ``REVIEW-{task}-R{n}-{SLUG}`` for a namespaced second reviewer; either
    way the Check 30/30c row scans keep matching its canonical prefix.
    ``pins`` (FEAT-094) appends short grep-able trust pins to the artifacts
    cell (full hashes live in the review record; the row carries the
    12-char identification prefix).
    """
    cells = [
        review_id or "REVIEW-{0}-R{1}".format(task_id, round_n),
        task_id,
        "治理记录",
        "review-record CLI 机器写入 review 结论记录（round {0}）".format(round_n),
        "事实依据：review-record 输出摘要（机器写入）",
        "{0}; {1}".format(report_path, review_file_name),
        reviewer or "unknown",
        date_str,
        evidence_gate_cell(gate_id),
        result,
    ]
    if pins:
        cells[5] = "{0}; {1}".format(cells[5], pins)
    if result == "APPROVED_WITH_NOTES":
        cells.append("unresolved_blockers=0")
    return "| " + " | ".join(cells) + " |\n", cells


# FIX-686: the "obligation line" helpers below belong to recheck
# obligations (reviewer slug), NOT the N-2 review line (task, gate) built by
# _line_binding / line_gate in the CLI path.
def _recheck_line_identity(reviewer):
    """FIX-686: record-only obligation-line identity (reviewer-only).

    Returns ``(line_reviewer, line_reviewer_slug)``. A missing/empty or
    case-insensitive ``unknown`` reviewer has no obligation-line identity:
    callers fall back to the legacy task+round obligation key with a ``None``
    slug.
    """
    text = str(reviewer or "")
    if text.strip() and text.strip().lower() != "unknown":
        slug = _reviewer_slug(text).upper()
        if slug:
            return text, slug
    return text or "unknown", None


def _death_handoff_targets(task_id, round_n, reviewer, open_items, reviews):
    """FIX-686 3.4(c): obligations owed by a dead record-only line.

    Only same-task, same-target-round, non-gate obligations are candidates.
    A slug-suffixed obligation clears only when a same-round death record
    marked ``line_kind="record_only"`` names that obligation's reviewer and
    the current record names another reviewer. A unique slug-less candidate
    is the conservative fallback (canonical writers route those through the
    legacy-key branch first; ambiguity is never guessed).
    """
    deaths = {
        str(item.get("line_reviewer_slug") or "").strip().upper()
        for item in reviews or ()
        if (item.get("task_id") == task_id
            and item.get("round") == round_n
            and item.get("verdict") in ("ABORTED", "UNKNOWN")
            and item.get("line_kind") == RECORD_ONLY_LINE_KIND
            and item.get("line_reviewer_slug"))
    }
    if not deaths:
        return []
    current_slug = _recheck_line_identity(reviewer)[1]
    slug_targets = []
    slugless_targets = []
    for key, item in open_items:
        if (item.get("task_id") != task_id or item.get("gate_scope")
                or item.get("round") != round_n):
            continue
        slug = str(item.get("line_reviewer_slug") or "").strip().upper()
        if slug:
            if slug in deaths and current_slug and current_slug != slug:
                slug_targets.append(key)
        else:
            slugless_targets.append(key)
    if slug_targets:
        return slug_targets
    return slugless_targets if len(slugless_targets) == 1 else []


def _prepare_review_ledger(evidence_dir, *, task_id, round_n,
                               result_norm, review_id, reviewer,
                               report_path, report_sha256, binding,
                               scope_norm, review_file_name, today,
                               native_binding=None, observed_loop=None,
                               awaiting_user=False, record_only=False,
                               path_window=None):
    """FEAT-094 steps 3+4 — the ATOMIC ledger core of the review
    transaction: the ``review_recorded`` event and the recheck-obligation
    lifecycle events land in ONE ``transact`` batch (validation atomicity,
    single sequential append — a NEEDS_CHANGE record can never exist
    without its R{n+1} obligation, and an obligation can never be
    double-registered or phantom-cleared; the writer's batch contract
    enforces both).

    Returns the writer, pending events, obligation summary, and checked row. Raises
    ``authority_ledger.LedgerError`` on refusal (caller converts to the
    structured error dict — the whole five-step transaction is refused,
    nothing written).
    """
    from authority_ledger import LedgerWriter, obligation_key
    writer = LedgerWriter(evidence_dir, actor="review_record")
    open_obligations = list(writer.state.get("open_recheck_obligations", ()))
    open_by_key = {obligation_key(item): item for item in open_obligations}
    open_keys = set(open_by_key)
    line_reviewer = line_reviewer_slug = None
    if record_only and native_binding is None:
        line_reviewer, line_reviewer_slug = _recheck_line_identity(reviewer)
    legacy_this_key = recheck_obligation_key(task_id, round_n)
    legacy_next_key = recheck_obligation_key(task_id, round_n + 1)
    if native_binding:
        # A repair gate cannot discharge the parent gate's outstanding recheck.
        scope_key = f"{native_binding['unit']}-{native_binding['gate']}"
        this_key = next((obligation_key(o) for o in open_obligations
                         if o.get("gate_scope") == scope_key), "")
        next_key = recheck_obligation_key(task_id, round_n + 1, scope=scope_key)
    elif record_only:
        this_key = recheck_obligation_key(
            task_id, round_n, line_reviewer_slug=line_reviewer_slug)
        next_key = recheck_obligation_key(
            task_id, round_n + 1, line_reviewer_slug=line_reviewer_slug)
    else:
        this_key = legacy_this_key
        next_key = legacy_next_key
    review_payload = {
        "review_id": review_id,
        "task_id": task_id,
        "round": round_n,
        "verdict": result_norm,
        "reviewer": reviewer or "unknown",
        "report_path": str(report_path),
        "report_sha256": report_sha256,
        "commit": binding["commit"],
        "worktree": binding["worktree"],
        "bindings": binding["bindings"],
        "scope": scope_norm,
    }
    if observed_loop:
        review_payload["observed_loop"] = observed_loop
    if "tree" in binding:
        review_payload["tree"] = binding["tree"]
    if native_binding:
        review_payload["loop_binding"] = native_binding
    if awaiting_user:
        review_payload["awaiting_user"] = True
    if record_only and not awaiting_user and native_binding is None:
        review_payload.update(_record_only_line_markers(
            line_reviewer, line_reviewer_slug))
    if path_window is not None:
        # FIX-720: the review record's `- path_window:` display line is not an
        # authorization input (DEC-656), but an unchanged copy in the ledger
        # event payload makes shape-valid alterations detectable on replay and
        # in trust verification.  The key is optional so pre-FIX-720 events
        # remain readable without migration.
        review_payload["path_window"] = dict(path_window)
    batch = [("review_recorded", review_payload)]
    obligations = []
    if awaiting_user:
        if native_binding:
            if this_key and this_key in open_keys:
                obligations.append({"id": this_key, "state": "kept_open",
                                    "by": review_id})
        elif record_only:
            for item in open_obligations:
                if (item.get("task_id") == task_id
                        and not item.get("gate_scope")):
                    obligations.append({"id": obligation_key(item),
                                        "state": "kept_open",
                                        "by": review_id})
        elif (result_norm in _OBLIGATION_DISCHARGING_RESULTS
              and this_key in open_keys):
            obligations.append({"id": this_key, "state": "kept_open",
                                "by": review_id})
    elif result_norm in _OBLIGATION_DISCHARGING_RESULTS:
        clear_keys = []
        if native_binding:
            if this_key and this_key in open_keys:
                clear_keys = [this_key]
        elif record_only:
            if this_key in open_keys:
                clear_keys = [this_key]
            else:
                legacy = open_by_key.get(legacy_this_key)
                if (legacy is not None and not legacy.get("gate_scope")
                        and not legacy.get("line_reviewer_slug")):
                    clear_keys = [legacy_this_key]
                else:
                    clear_keys = _death_handoff_targets(
                        task_id, round_n, reviewer,
                        list(open_by_key.items()),
                        writer.state.get("reviews", ()))
        else:
            # 0.103.3 legacy observation path: same task+round key only.
            if this_key in open_keys:
                clear_keys = [this_key]
        for clear_key in clear_keys:
            batch.append(("recheck_obligation_cleared", {
                "obligation_id": clear_key,
                "task_id": task_id,
                "round": round_n,
                "cleared_by": review_id,
                "verdict": result_norm,
            }))
            obligations.append({"id": clear_key, "state": "cleared",
                                "by": review_id})
    if result_norm == "NEEDS_CHANGE":
        if next_key in open_keys:
            obligations.append({"id": next_key, "state": "already_open",
                                "by": review_id})
        else:
            registration = {
                "obligation_id": next_key,
                "task_id": task_id,
                "round": round_n + 1,
                "created_by": review_id,
                **({"gate_scope": scope_key} if native_binding else {}),
                "prev_report": str(report_path),
                "prev_report_sha256": report_sha256,
                "commit": binding["commit"],
            }
            if record_only and native_binding is None:
                registration.update(_record_only_line_markers(
                    line_reviewer, line_reviewer_slug))
            batch.append(("recheck_obligation_registered", registration))
            obligations.append({"id": next_key, "state": "registered",
                                "by": review_id})
    registered = [ob["id"] for ob in obligations
                  if ob["state"] in ("registered", "already_open")]
    pins = _evidence_pins(report_sha256,
                          binding["commit"] if binding["commit_status"] == "resolved" else None,
                          registered)
    row, cells = _evidence_row(
        task_id, round_n, result_norm, reviewer, report_path,
        review_file_name, today, review_id=review_id, pins=pins,
        gate_id=review_native_gate(review_payload))
    from governance_store import validate_machine_evidence_row
    validate_machine_evidence_row(row, with_notes=result_norm == "APPROVED_WITH_NOTES",
                                  source_cells=cells)
    return writer, batch, obligations, row


def _commit_review_ledger(evidence_dir, writer, batch):
    evidence_dir.mkdir(parents=True, exist_ok=True)
    outcome = writer.transact(batch)
    ledger_face = {
        "transaction_id": outcome.get("transaction_id"),
        "events": [kind for kind, _ in batch],
        "event_count": outcome.get("event_count"),
        "last_seq": outcome.get("last_seq"),
    }
    return ledger_face


def _interrupted_gate_review(root, unit, review_id, binding, error):
    from checks.loop_receipts import checked_review_ledger, formal_review, review_events
    txn = []
    try:
        ledger = checked_review_ledger(root)
        txn = [e.get("transaction_id") for e in review_events(ledger, review_id)]
        formal_review(root, unit, binding["gate"], review_id, ledger=ledger)
        proof = "the three original registration faces can be verified"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        proof = str(exc)
    return refused(f"{error}; {proof}", code="loop_gate_pending", details=getattr(error, "details", {}),
                   review_id=review_id, transactions=txn,
                   unit=binding["unit"], gate=binding["gate"], attempt=binding["attempt"],
                   cas_version=unit["loop_state"].get("cas_version"),
                   remedy="Preserve the original transaction and restore any missing verified originals; "
                          f"then run loop gate --unit {binding['unit']} --gate {binding['gate']} --review {review_id}")


def _require_original_delta_base(root, recorded, requested):
    """Opaque diff anchors keep their spelling. Existing files can have equivalent paths."""
    if not recorded:
        raise ValueError(f"the original receipt has no delta_base to confirm {requested!r}")
    if len(recorded) != 1:
        raise ValueError("the original receipt contains ambiguous delta_base fields")
    anchor = recorded[0]
    if anchor == str(requested):
        return
    original_path = Path(root) / anchor
    try:
        if original_path.is_file() and original_path.samefile(Path(root) / requested):
            return
    except (OSError, ValueError):
        pass
    raise ValueError(f"requested delta_base {str(requested)!r} does not match the original {anchor!r}")


def _review_summary_artifacts(report, record, review_id, wiring):
    return {
        "artifacts": {
            "report": str(report),
            "record": str(record),
            "evidence_id": review_id,
            "gate_applied": wiring["wired"],
        },
        "notes": [
            f"Inspect the unit's next action with loop status --unit {wiring['unit']} --json."
            if wiring["wired"] else
            f"Find this observation under {review_id} in the evidence log."
        ],
    }


def _existing_gate_review(root, units, events, review_id, task, rnd, reviewer, result, report_path,
                          unit_id, gate_id, scope, record_only, ledger, bind_files, bind_tree, delta_base,
                          awaiting_user, *, alias_identity=False):
    from loop_workflow import _review_receipt
    txns = [e.get("transaction_id") for e in events]
    try:
        if len(events) != 1 or events[0].get("actor") != "review_record":
            raise ValueError("expected exactly one original review registration")
        original = events[0]["payload"]
        binding = original["loop_binding"]
        unit = next((u for u in units if u["flow_unit_id"] == binding["unit"]), None)
        if unit is None:
            raise ValueError(f"original unit {binding['unit']} is missing")
        # FIX-717 E3: only a confirmed old alias receipt is verified under
        # its ORIGINAL task identity (the caller passes the alias unit id
        # and receipt id).  Canonical receipts keep the real unit ownership.
        verify_unit = unit
        if alias_identity and str(unit.get("task_id") or "") != str(task):
            verify_unit = {**unit, "task_id": str(task)}
        name, _, receipt = _review_receipt(root, verify_unit, binding["gate"], review_id, ledger=ledger,
                                           expected_delta_base=delta_base)
        if awaiting_user != (receipt.get("awaiting_user") is True):
            raise ValueError("requested --awaiting-user mode differs from the original registration")
        face = _resolve_report_face(report_path, root)
        if (record_only or (task, rnd, reviewer, result, str(report_path), scope) !=
                (original["task_id"], original["round"], original["reviewer"], original["verdict"],
                 original["report_path"], original["scope"])
                or (unit_id and unit_id != binding["unit"]) or (gate_id and gate_id != binding["gate"])
                or face is None or hashlib.sha256(face[1]).hexdigest() != original["report_sha256"]
                or (bind_tree and bind_tree != original.get("tree"))
                or (bind_files and _snapshot_binding(root, bind_files, bind_tree)["bindings"] != original["bindings"])):
            raise ValueError("registration conflicts with the original reviewer, scope, report, result or candidate")
        history = unit.get("gate_history", [])
        attempt = binding["attempt"]
        consumed = attempt < len(history)
        if consumed:
            entry = history[attempt]
            if (entry["evidence_ref"], entry["result"], entry["gate"], entry["iteration"]) != (
                    name, result, binding["gate"], binding["iteration"]):
                raise ValueError("another receipt already consumed the original attempt")
        elif (len(history), unit["gate_state"]["gate_id"], unit["loop_state"]["loop_count"]) != (
                attempt, binding["gate"], binding["iteration"]):
            raise ValueError("original attempt no longer matches the open gate")
        record = Path(root) / ".governance" / name
        wiring = {"wired": consumed, "replayed": consumed, "unit": binding["unit"], "gate": binding["gate"]}
        return {"review_id": review_id, "review_file": str(record),
                **_review_summary_artifacts(face[0], record, review_id, wiring),
                "ledger": {"transaction_id": txns[0]}, "evidence_row_written": True,
                **({"awaiting_user": True} if awaiting_user else {}),
                "wiring": wiring,
                "remedy": f"loop gate --unit {binding['unit']} --gate {binding['gate']} --review {review_id}"}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return refused(f"{review_id} original transaction(s) {txns}: {exc}", code="loop_gate_pending",
                       review_id=review_id, transactions=txns,
                       remedy="Preserve the original registration and restore its verified originals before gate consumption.")


def _path_window_output(*, evidence_dir, task_id, raw_task_id, task_contract,
                        line_gate, round_n, result_norm, limit,
                        alias_note=None, snapshot=None):
    """FIX-717 4.1 — the registration's path_window output contract.

    Returns ``(face, window)``; ``window`` is the underlying
    ``review_path_window`` result (or None) used for the limit judgment.
    When the state is not ``ok`` the numeric fields are null and ``reason``
    is present (A7 note 2); a third-contract input is
    ``{"line": "alias:<id>", "state": "not_applicable"}``.  The route
    selection handles every non-success snapshot classification explicitly:
    an unreadable/shape-invalid/parse-failed snapshot is a no-conclusion
    window, never an ``ok`` window and never "no path records".
    """
    face = {"line": None, "state": None, "nc": None, "limit": None,
            "switches": None}
    window = None
    if task_contract == "third":
        face["line"] = "alias:{0}".format(raw_task_id)
        face["state"] = "not_applicable"
        face["reason"] = ("this id has no PREFIX-NNN owning task; "
                          "task-level path records cannot be registered "
                          "under it")
    if line_gate and result_norm not in ("ABORTED", "UNKNOWN"):
        usable_state = "none"
        switches = None
        line_name = ("goal:{0}".format(line_gate)
                     if task_contract == "third" else "task")
        try:
            from goal_bridge import (line_path_records, review_path_window,
                                     _review_event_rows,
                                     _review_round_number,
                                     verified_task_line_path_records)
            scan = (snapshot if snapshot is not None
                    else _goal_line_snapshot(evidence_dir, task_id))
            if _snapshot_failure(scan):
                detail = (_goal_line_unreadable_detail(scan)
                          or "goal artifact unreadable")
                window = {"ok": False, "result": "no_conclusion",
                          "detail": detail}
                switches = None
                line_name = "goal:{0}".format(line_gate)
            elif task_contract != "third":
                usable_state, _goal_id = _usable_goal_line(
                    task_id, governance_dir=evidence_dir,
                    snapshot=scan)
            if window is None:
                if task_contract == "third" \
                        or usable_state in ("ok", "multiple"):
                    line_name = "goal:{0}".format(line_gate)
                    raw_paths = line_path_records(
                        task_id, line_gate, governance_dir=evidence_dir,
                        snapshot=scan)
                    api = _goal_api()
                    line_paths = []
                    line_key = "{0}:{1}".format(task_id, line_gate)
                    for index, record in enumerate(raw_paths):
                        record_field = "path_state.line_paths[{0!r}][{1}]".format(
                            line_key, index)
                        record = api.goal_field_checked(
                            record, record_field, "dict")
                        trigger_review = api.goal_field_optional_str(
                            record, "trigger_review",
                            record_field + ".trigger_review")
                        parsed = _review_round_number(trigger_review)
                        if round_n is None or parsed is None \
                                or parsed < int(round_n):
                            line_paths.append(record)
                    window = review_path_window(
                        task_id, line_gate, governance_dir=evidence_dir,
                        line_paths=line_paths, before_round=round_n,
                        max_rounds=limit)
                    switches = len(line_paths)
                elif usable_state in ("disabled", "none"):
                    line_name = "task"
                    review_rows = _review_event_rows(evidence_dir)
                    accepted, _rejected = verified_task_line_path_records(
                        evidence_dir, task_id, rows=review_rows,
                        max_rounds=limit, before_round=round_n)
                    boundaries = [item for item in accepted
                                  if item.get("kind") == "boundary"]
                    window = review_path_window(
                        task_id, "", governance_dir=evidence_dir,
                        line_paths=boundaries, before_round=round_n,
                        max_rounds=limit, rows=review_rows)
                    switches = len(accepted)
                else:
                    detail = (_goal_line_unreadable_detail(scan)
                              or "goal artifact unreadable")
                    window = {"ok": False, "result": "no_conclusion",
                              "detail": detail}
                    switches = None
                    line_name = "goal:{0}".format(line_gate)
        except Exception as exc:  # noqa: BLE001 — disclosed as no conclusion
            window = {"ok": False, "result": "no_conclusion",
                      "detail": str(exc)}
            switches = None
        if task_contract != "third":
            face["line"] = line_name
            if window and window.get("ok"):
                nc = 0
                if result_norm == "NEEDS_CHANGE":
                    nc = int(window.get("nc", 0)) + 1
                face.update({"state": "ok", "nc": nc,
                             "limit": int(limit) if limit is not None else None,
                             "switches": switches})
            else:
                face.update({
                    "state": "no_conclusion",
                    "reason": str((window or {}).get("detail")
                                  or "review path window has no conclusion"),
                })
    elif task_contract != "third":
        face["line"] = "task"
        face["state"] = "not_judged"
        face["reason"] = ("no bound review line" if not line_gate
                          else "supervisor terminal result")
    if alias_note:
        face["note"] = alias_note
    return face, window


def _alias_disclosure_note(units, ledger, task_id, alias_unit=None):
    """Design 4.4 — disclose old alias-era receipts in path_window.note."""
    if ledger is None:
        return None
    unit_ids = {str(u.get("flow_unit_id") or "") for u in units or ()
                if str(u.get("task_id") or "") == str(task_id)
                and not is_task_id(str(u.get("flow_unit_id") or ""))}
    old_ids = []
    for event in ledger.events:
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload") or {}
        if str(payload.get("task_id") or "") in unit_ids \
                and str(payload.get("task_id") or "") != str(task_id):
            rid = str(payload.get("review_id") or "")
            if rid and rid not in old_ids:
                old_ids.append(rid)
    if alias_unit or old_ids:
        detail = ", ".join(sorted(old_ids)) or "none"
        return ("alias-era receipts ({0}) stay under their original unit "
                "identity in the ledger; they are not migrated and do not "
                "participate in task {1}'s task-level path window".format(
                    detail, task_id))
    return None


def _alias_receipt_candidates(evidence_dir, ledger, units, task_id, round_n,
                              reviewer):
    """Old alias-era receipts for canonical task ``task_id`` at round ``n``.

    Candidates are found by identity (unit of the canonical task, round,
    reviewer key) — report differences never exclude a candidate (D1).
    """
    from checks.loop_receipts import review_events
    reviewer_text = str(reviewer).strip() if reviewer else None
    slug = _reviewer_slug(reviewer) if reviewer else None
    candidates = {}
    for unit in units or ():
        if str(unit.get("task_id") or "") != str(task_id):
            continue
        uid = str(unit.get("flow_unit_id") or "")
        if not uid or is_task_id(uid):
            continue
        review_ids = ["REVIEW-{0}-R{1}".format(uid, round_n)]
        if slug:
            review_ids.append("REVIEW-{0}-R{1}-{2}".format(
                uid, round_n, slug.upper()))
        for rid in review_ids:
            events = review_events(ledger, rid)
            if not events:
                continue
            matching_events = []
            for event in events:
                payload = event.get("payload") or {}
                if event.get("actor") != "review_record":
                    continue
                event_reviewer = payload.get("reviewer")
                if reviewer_text is not None:
                    if str(event_reviewer or "").strip() != reviewer_text:
                        continue
                elif event_reviewer not in (None, "", "unknown"):
                    continue
                if str(payload.get("task_id") or "") != uid:
                    continue
                binding = payload.get("loop_binding")
                if binding is not None and (
                        not isinstance(binding, dict)
                        or str(binding.get("unit") or "") != uid):
                    continue
                matching_events.append(event)
            if not matching_events:
                continue
            bound = any((e.get("payload") or {}).get("loop_binding")
                        for e in matching_events)
            event_reviewer = (matching_events[0].get("payload") or {}).get(
                "reviewer")
            if rid == "REVIEW-{0}-R{1}".format(uid, round_n):
                fname = "review-{0}-R{1}.md".format(uid, round_n)
            else:
                event_slug = _reviewer_slug(
                    event_reviewer or reviewer or "")
                fname = "review-{0}-R{1}-{2}.md".format(
                    uid, round_n, event_slug)
            candidates[(uid, rid)] = {
                "unit": uid, "review_id": rid, "events": events,
                "bound": bound, "file": evidence_dir / fname,
                "reviewer": event_reviewer,
            }
    return list(candidates.values())


_PATH_WINDOW_FIELD_PREFIX = "- path_window:"
_PATH_WINDOW_GOAL_LINE_RE = re.compile(r"^goal:[A-Za-z0-9][A-Za-z0-9._-]*$")
_PATH_WINDOW_ALIAS_LINE_RE = re.compile(
    r"^alias:[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$")


def _path_window_field_lines(text):
    """Every line carrying the path_window field name, in file order.

    Existence and duplicate counting use this ONE definition across the
    reader, replay and ``_review_receipt``: a line whose field name is
    ``- path_window:`` exists even when its value is empty, truncated or
    corrupt.  Content validation happens only after the count is decided.
    """
    return [line for line in str(text).split("\n")
            if line.startswith(_PATH_WINDOW_FIELD_PREFIX)]


def _path_window_invalid_reason(face):
    """Validate a stored path_window fact against the H1/H6 contract."""
    if not isinstance(face, dict):
        return "stored path_window is not a JSON object"
    required = ("line", "state", "nc", "limit", "switches")
    missing = [key for key in required if key not in face]
    if missing:
        return "stored path_window is missing required keys: {0}".format(
            ", ".join(missing))
    line = face.get("line")
    if not isinstance(line, str) or not line:
        return "stored path_window line must be a non-empty string"
    state = face.get("state")
    if state not in ("ok", "no_conclusion", "not_judged", "not_applicable"):
        return "stored path_window state is invalid: {0!r}".format(state)
    if line == "task":
        allowed_states = ("ok", "no_conclusion", "not_judged")
    elif _PATH_WINDOW_GOAL_LINE_RE.fullmatch(line):
        allowed_states = ("ok", "no_conclusion")
    elif _PATH_WINDOW_ALIAS_LINE_RE.fullmatch(line):
        allowed_states = ("not_applicable",)
    else:
        return ("stored path_window line is not a valid line identity: "
                "{0!r}".format(line))
    if state not in allowed_states:
        return ("stored path_window line {0!r} cannot have state {1!r}".format(
            line, state))
    nc, limit, switches = face.get("nc"), face.get("limit"), face.get("switches")
    reason = face.get("reason")
    if state == "ok":
        if type(nc) is not int or nc < 0:
            return "stored path_window nc must be a non-negative integer"
        if type(limit) is not int or limit < 1:
            return "stored path_window limit must be a positive integer"
        if type(switches) is not int or switches < 0:
            return "stored path_window switches must be a non-negative integer"
        if "reason" in face and not isinstance(reason, str):
            return "stored path_window reason must be a string"
    else:
        if nc is not None or limit is not None or switches is not None:
            return ("stored path_window numeric fields must be null when "
                    "state is {0}".format(state))
        if not isinstance(reason, str) or not reason.strip():
            return ("stored path_window requires a non-empty reason when "
                    "state is {0}".format(state))
    if "note" in face and not isinstance(face.get("note"), str):
        return "stored path_window note must be a string"
    return None


def _stored_path_window_text(text):
    """Classify the ``- path_window:`` field block of one record text.

    Returns a dict with status ``missing`` (legacy receipt), ``ok``
    (parsed face), ``invalid`` (line exists but fails the contract; reason
    included) or ``duplicate`` (more than one field line).
    """
    lines = _path_window_field_lines(text)
    if not lines:
        return {"status": "missing"}
    if len(lines) > 1:
        return {"status": "duplicate"}
    remainder = lines[0][len(_PATH_WINDOW_FIELD_PREFIX):]
    if not remainder.strip():
        return {"status": "invalid",
                "reason": "stored path_window value is empty"}
    if not remainder.startswith(" "):
        return {"status": "invalid",
                "reason": "stored path_window field must use "
                          "'- path_window: <json>'"}
    value = remainder[1:]
    try:
        face = json.loads(value)
    except (ValueError, RecursionError) as exc:
        return {"status": "invalid",
                "reason": "stored path_window is not valid JSON: {0}".format(
                    exc)}
    problem = _path_window_invalid_reason(face)
    if problem:
        return {"status": "invalid", "reason": problem}
    return {"status": "ok", "face": face}


def _stored_path_window(result):
    """Read and classify the first-registration path_window field.

    Returns a dict with status ``missing`` (legacy receipt), ``ok``
    (verbatim stored face), ``invalid`` (line exists but fails the contract;
    reason included) or ``duplicate`` (more than one field line).
    """
    raw = result.get("review_file")
    if not raw:
        return {"status": "missing"}
    try:
        text = Path(raw).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"status": "invalid",
                "reason": "review record unreadable: {0}".format(exc)}
    return _stored_path_window_text(text)


PATH_WINDOW_ANCHOR_CHECK = "path_window_anchor"


def _path_window_anchor_from_events(events):
    """The ledger-anchored first-registration path_window copy, or None.

    FIX-720 stores the copy in the ``review_recorded`` payload; pre-FIX-720
    events have no such key and return None so DEC-656 legacy handling wins.
    """
    for event in reversed(list(events or ())):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        anchor = payload.get("path_window")
        if (isinstance(anchor, dict)
                and _path_window_invalid_reason(anchor) is None):
            return anchor
        return None
    return None


def path_window_only_trust_conflict(trust):
    """True when the trust face's only non-match is the path_window anchor.

    DEC-656 keeps the ``- path_window:`` line non-authoritative for gate and
    status decisions; the anchor disclosure is reported by the trust face
    itself without turning the display fact into an authorization input.
    """
    if not isinstance(trust, dict) or trust.get("verdict") != "CONFLICT":
        return False
    checks = trust.get("checks")
    if not isinstance(checks, list) or not checks:
        return False
    flagged = False
    for check in checks:
        if not isinstance(check, dict):
            return False
        state = check.get("state")
        if state == "match":
            continue
        if (check.get("check") == PATH_WINDOW_ANCHOR_CHECK
                and state == "mismatch"):
            flagged = True
            continue
        return False
    return flagged


def _ledger_events_for_path(ledger, events_path):
    """The preloaded ledger's raw events when it names this exact events file."""
    if ledger is None:
        return None
    ledger_path = getattr(ledger, "events_path", None)
    if ledger_path is None:
        return None
    try:
        if not _same_resolved(Path(ledger_path), Path(events_path)):
            return None
    except OSError:
        return None
    events = getattr(ledger, "events", None)
    integrity = getattr(ledger, "integrity", None)
    if events is None or not isinstance(integrity, dict):
        return None
    return events, integrity


def _read_ledger_events_raw(events_path):
    from authority_ledger import _read_events_raw
    return _read_events_raw(Path(events_path))


def _shared_ledger_events(events_path):
    from governance_readers import read_health_snapshot
    return read_health_snapshot(_read_ledger_events_raw, Path(events_path))


def _path_window_anchor_value(anchor):
    if (isinstance(anchor, dict)
            and _path_window_invalid_reason(anchor) is None):
        return anchor
    return None


def _build_ledger_path_window_index(ledger):
    """First-reversed-match anchor lookup once per loaded ledger."""
    exact = {}
    any_reviewer = {}
    complete = True
    for event in reversed(list(getattr(ledger, "events", ()) or ())):
        if event.get("kind") != "review_recorded":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        task = payload.get("task_id")
        round_n = payload.get("round")
        digest = payload.get("report_sha256")
        try:
            key = (task, round_n, digest)
            if key not in any_reviewer:
                any_reviewer[key] = _path_window_anchor_value(
                    payload.get("path_window"))
            exact_key = (task, round_n, digest, payload.get("reviewer"))
            if exact_key not in exact:
                exact[exact_key] = _path_window_anchor_value(
                    payload.get("path_window"))
        except TypeError:
            complete = False
    return {"exact": exact, "any_reviewer": any_reviewer,
            "complete": complete}


def _build_ledger_path_window_index_cached(ledger, _count, _first,
                                           _last_seq, _last_hash):
    return _build_ledger_path_window_index(ledger)


def _ledger_path_window_index(ledger):
    from governance_readers import read_health_snapshot
    events = getattr(ledger, "events", ())
    try:
        hash(ledger)
    except TypeError:
        return _build_ledger_path_window_index(ledger)
    first = events[0] if events else {}
    last = events[-1] if events else {}
    return read_health_snapshot(
        _build_ledger_path_window_index_cached, ledger, len(events),
        first.get("hash"), last.get("seq"), last.get("hash"))


def _ledger_path_window_anchor_for_record(review_file, repo_root, text, *, ledger=None):
    """Find the anchored path_window copy for this record's ledger event."""
    tasks = re.findall(r"^- task: (.*)$", text, re.MULTILINE)
    rounds = re.findall(r"^- round: R(\d+)\s*$", text, re.MULTILINE)
    reviewers = re.findall(r"^- reviewer: (.*)$", text, re.MULTILINE)
    sha_match = _REPORT_SHA_FIELD_RE.search(text)
    if (len(tasks) != 1 or len(rounds) != 1 or sha_match is None):
        return None
    task = tasks[0].strip()
    round_n = int(rounds[0])
    reviewer = reviewers[0].strip() if len(reviewers) == 1 else None
    digest = sha_match.group(1)
    candidates = []
    review_path = Path(review_file)
    if review_path.parent.name == ".governance":
        candidates.append(review_path.parent)
    if repo_root is not None:
        candidates.append(Path(repo_root) / ".governance")
    candidates.append(Path.cwd() / ".governance")
    seen = set()
    from authority_ledger import ledger_paths
    for governance_dir in candidates:
        key = str(governance_dir)
        if key in seen:
            continue
        seen.add(key)
        try:
            _, events_path, _ = ledger_paths(governance_dir)
            if not events_path.is_file():
                continue
            loaded = _ledger_events_for_path(ledger, events_path)
            if loaded is not None:
                events, integrity = loaded
            else:
                events, integrity = _shared_ledger_events(events_path)
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        if not integrity.get("ok"):
            return None
        from governance_readers import health_snapshot_active
        if loaded is not None and health_snapshot_active():
            index = _ledger_path_window_index(ledger)
            if index["complete"]:
                if reviewer is None:
                    lookup = index["any_reviewer"]
                    lookup_key = (task, round_n, digest)
                else:
                    lookup = index["exact"]
                    lookup_key = (task, round_n, digest, reviewer)
                try:
                    return lookup.get(lookup_key)
                except TypeError:
                    pass
        for event in reversed(events):
            if event.get("kind") != "review_recorded":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            if (payload.get("task_id") != task
                    or payload.get("round") != round_n
                    or payload.get("report_sha256") != digest):
                continue
            if reviewer is not None and payload.get("reviewer") != reviewer:
                continue
            anchor = payload.get("path_window")
            if (isinstance(anchor, dict)
                    and _path_window_invalid_reason(anchor) is None):
                return anchor
            return None
        return None
    return None


def _verify_path_window_anchor(review_file, root, text, checks, *, ledger=None):
    """Compare the record line to its ledger anchor; return detail on mismatch."""
    anchor = _ledger_path_window_anchor_for_record(
        review_file, root, text, ledger=ledger)
    if anchor is None:
        return None
    stored = _stored_path_window_text(text)
    status = stored.get("status")
    if status == "ok" and stored.get("face") == anchor:
        return None
    if status == "ok":
        detail = "stored path_window line differs from its ledger anchor"
        current = _single_line_json(stored["face"])
    elif status == "missing":
        detail = "stored path_window line is missing but its ledger anchor exists"
        current = "missing"
    elif status == "duplicate":
        detail = "duplicate path_window field lines against the ledger anchor"
        current = "duplicate"
    else:
        detail = ("stored path_window line is invalid against its ledger "
                  "anchor: {0}".format(stored.get("reason") or "invalid"))
        current = "invalid"
    checks.append({
        "check": PATH_WINDOW_ANCHOR_CHECK,
        "pinned": _single_line_json(anchor),
        "current": current,
        "state": "mismatch",
        "detail": detail,
    })
    return detail


def _with_path_window(result, *, evidence_dir, task_id, raw_task_id,
                      task_contract, units, ledger, unit_id, gate_id,
                      round_n, result_norm, plugin_home, alias_note,
                      events=None):
    """Return the first-registration path_window verbatim on replay.

    A legacy receipt without the field recomputes and is marked
    ``replay: "recomputed"``.  A present-but-invalid field is never silently
    treated as legacy: the display face is recomputed but marked
    ``replay: "stored_invalid"`` with ``replay_reason``.  Duplicate field
    lines are refused by the same duplicate-field contract.
    """
    if result.get("error"):
        return result
    stored = _stored_path_window(result)
    status = stored.get("status")
    anchor = _path_window_anchor_from_events(events)
    if status == "duplicate":
        return refused("duplicate review receipt field path_window",
                       code="loop_gate_pending")
    if status == "ok":
        if anchor is None or stored["face"] == anchor:
            result["path_window"] = stored["face"]
            return result
        face = dict(anchor)
        face["replay"] = "stored_mismatch"
        face["replay_reason"] = (
            "stored path_window line differs from its ledger anchor; "
            "showing the anchored first-registration fact")
        result["path_window"] = face
        return result
    if status == "missing" and anchor is not None:
        face = dict(anchor)
        face["replay"] = "stored_mismatch"
        face["replay_reason"] = (
            "stored path_window line is missing but its ledger anchor "
            "exists; showing the anchored first-registration fact")
        result["path_window"] = face
        return result
    from checks.review_fuse import load_segment_fuse_limit
    limit, _warnings = load_segment_fuse_limit(plugin_home)
    line_gate = gate_id
    if not line_gate and events:
        for event in events:
            binding = (event.get("payload") or {}).get("loop_binding") or {}
            if binding.get("gate"):
                line_gate = binding.get("gate")
                break
    if not line_gate:
        line_gate = _line_binding(
            task_id, units=units, ledger=ledger, unit_id=unit_id).get("gate")
    face, _window = _path_window_output(
        evidence_dir=evidence_dir, task_id=task_id, raw_task_id=raw_task_id,
        task_contract=task_contract, line_gate=line_gate, round_n=round_n,
        result_norm=result_norm, limit=limit, alias_note=alias_note)
    if status == "invalid":
        face["replay"] = "stored_invalid"
        face["replay_reason"] = (stored.get("reason")
                                 or "stored path_window is invalid")
    else:
        face["replay"] = "recomputed"
    result["path_window"] = face
    return result


_REQUIRE_RUNTIME_LOCK = object()


def _serialize_native_review(writer):
    from functools import wraps
    from contextlib import ExitStack
    @wraps(writer)
    def guarded(**kwargs):
        awaiting_user = kwargs.get("awaiting_user", False)
        if type(awaiting_user) is not bool:
            return refused("awaiting_user must be a boolean")
        if awaiting_user:
            if str(kwargs.get("result") or "").strip().upper() != "BLOCKED":
                return refused("--awaiting-user requires result BLOCKED")
            if kwargs.get("record_only") and kwargs.get("gate_id"):
                return writer(**kwargs, _preflight=True)
        from ledger_identifiers import control_character_refusal

        bindings = tuple(kwargs.get("bind_files") or ())
        if "bind_files" in kwargs:
            kwargs["bind_files"] = bindings
        refusal = control_character_refusal(
            ("--reviewer", kwargs.get("reviewer")),
            ("--report", str(kwargs.get("report_path") or "")),
            ("--bind-file", [str(path) for path in bindings]),
            ("--delta-base", str(kwargs.get("delta_base") or "")),
            ("--abort-reason", str(kwargs.get("abort_reason") or "")))
        if refusal:
            return refusal.envelope()
        root = kwargs.get("root")
        evidence = kwargs.get("evidence_dir") or (Path(root) / ".governance" if root else None)
        if evidence and (kwargs.get("require_loop") or (Path(evidence) / "flow-unit-runtime.json").is_file()):
            from loop_event_log import _cross_process_lock
            try:
                with _cross_process_lock(Path(evidence) / "review-record"), ExitStack() as locks:
                    if not kwargs.get("record_only"):
                        runtime = Path(evidence) / "flow-unit-runtime.json"
                        if not runtime.exists():
                            # Legacy hosts may have no runtime or lock artifact at all. Complete
                            # the read-only validation before creating their first native lock.
                            result = writer(**kwargs, _preflight=True)
                            if result is not _REQUIRE_RUNTIME_LOCK:
                                return result
                        locks.enter_context(_cross_process_lock(runtime))
                    with ExitStack() as registration:
                        return writer(**kwargs, _registration=registration)
            except OSError as exc:
                return refused(str(exc), code="review_io")
        return writer(**kwargs)
    return guarded


@_serialize_native_review
def write_review_record(
    *,
    task_id,
    round_n,
    result,
    report_path,
    reviewer=None,
    unit_id=None,
    gate_id=None,
    root=None,
    evidence_dir=None,
    runtime_file=None,
    plugin_home=None,
    actor=None,
    force=False,
    scope="full",
    delta_base=None,
    bind_files=(),
    bind_tree=None,
    abort_reason=None,
    require_loop=False,
    record_only=False,
    awaiting_user=False,
    _registration=None,
    _preflight=False,
):
    """Persist one review conclusion + Wire A (FIX-236.1) — as the FEAT-094
    five-step indivisible review transaction (提交报告→验证结构与修订→登记
    发现→自动生成后续义务→更新状态).

    Args:
        task_id: task id of the reviewed artifact (e.g. ``FIX-236``).
        round_n: review round (0-based; R0 is the first review).
        result: ``APPROVED`` | ``APPROVED_WITH_NOTES`` | ``NEEDS_CHANGE`` |
            ``BLOCKED`` | ``ABORTED`` | ``UNKNOWN`` (the last two are
            supervisor-recorded agent-death terminal states, FEAT-094 ⑤ —
            they never trigger a revisit and never discharge an open
            recheck obligation).
        report_path: path of the reviewer's full report (embedded in the
            record, hashed into the trust pin, and reused as prev_report
            for the R+1 revisit). MUST be readable — no report, no binding,
            no record (fail-closed).
        reviewer: reviewer/agent name (also the loop actor when given).
            FIX-314: part of the record key — the FIRST reviewer of a
            task+round keeps the canonical ``review-{task}-R{n}.md`` name, a
            DIFFERENT reviewer is namespaced to
            ``review-{task}-R{n}-{reviewer-slug}.md`` (mirrored evidence id
            ``REVIEW-{task}-R{n}-{SLUG}``). A name that does not normalize
            to an ASCII slug fails closed.
        unit_id / gate_id: bind the observation to the current unit and its own gate.
        awaiting_user: mark a BLOCKED registration as waiting for a user decision
            and preserve the matching open recheck obligation.
        root: host project root for evidence storage and revision binding.
        evidence_dir: explicit governance directory; defaults to root/.governance.
        runtime_file: when supplied, it must point to the same host's runtime file.
        plugin_home / actor: retained for compatibility with prior callers.
        force: FIX-289⑤ overwrite opt-in (FIX-314: the guard key is the full
            task+round+reviewer triple). When the reviewer's own record
            already exists, the default (``force=False``) fails closed: an
            error dict is returned and nothing is written (no overwrite, no
            evidence row). ``force=True`` overwrites deliberately WITH an
            audit trail — the previous record is backed up to
            ``review-{id}-R{n}.pre-<ts>.md`` beside the record, the new record
            carries a ``- force_overwrite:`` marker naming the backup, and the
            summary reports ``force_overwrite`` + ``previous_record_backup``.
            REL-108 S4: the overwrite is refused before any write when the
            request binds a unit or gate (with or without ``record_only``),
            when the existing record is unit/gate-bound (a ``- unit:`` /
            ``- gate:`` field line, or a ledger ``review_recorded`` event
            carrying ``loop_binding``), when the existing record cannot be
            read (``backup_unreadable``), or when it names a reviewer and the
            request supplies none. An unreadable ledger fails closed
            (``ledger_refused``).
        scope / delta_base: FEAT-091 injection-scope record (unchanged).
        bind_files: FEAT-094 ① — repo paths to pin with ``git hash-object``
            blob hashes (untracked-safe immutable binding of the reviewed
            object's files).
        abort_reason: FEAT-094 ⑤ — supervisor's reason for an ABORTED /
            UNKNOWN terminal record (agent death); rides the record as an
            additive ``- abort_reason:`` field line.

    Returns:
        dict summary: review_id, review_file, evidence_row, wiring {...},
        revisit_required / next_round / prev_report (NEEDS_CHANGE only),
        trust {...} / ledger {...} / obligations [...] (FEAT-094 additive),
        and ``error`` (fail-closed) when inputs are invalid, the report is
        unreadable, the report clearly contradicts the claimed result
        (CONFLICT — manual disposition), or the authority ledger refused
        the transaction (integrity broken / obligation contract). Never
        raises.
    """
    # Input validation (fail-closed).  FIX-717 4.4: two input contracts —
    # a PREFIX-NNN task id, or a unit alias registered in the runtime ledger
    # whose task_id is PREFIX-NNN; anything else is the compatibility third
    # input (existing registration behavior kept).
    raw_task_id = str(task_id or "")
    if not is_task_id(raw_task_id):
        from loop_workflow import UNIT_ID
        if not (root and UNIT_ID.fullmatch(raw_task_id) and
                (Path(root) / ".governance" / "flow-unit-runtime.json").is_file()):
            return refused("task_id must name a registered work unit or PREFIX-NNN task")
    try:
        round_n = int(round_n)
    except (TypeError, ValueError):
        return refused(
            "--round must be a round number such as 3, R3 or r3 (got "
            "{0!r})".format(round_n),
            code="review_round_not_integer",
            remedy="Pass the round as a number: 3, R3 and r3 all mean R3. "
                   "To refer to an existing review, pass its id "
                   "(REVIEW-<task>-R<n>) to the option that accepts review "
                   "ids, for example loop gate --review, not to --round.")
    if round_n < 0:
        return refused("round_n must be >= 0")
    result_norm = str(result or "").strip().upper()
    if not _RESULT_RE.match(result_norm):
        return refused("result must be APPROVED | APPROVED_WITH_NOTES | NEEDS_CHANGE | "
            "BLOCKED | ABORTED | UNKNOWN (got {0!r})".format(result))
    if not report_path:
        return refused("report_path is required")
    if abort_reason is not None and result_norm not in ("ABORTED", "UNKNOWN"):
        return refused("abort_reason requires result ABORTED|UNKNOWN (FEAT-094 ⑤ "
            "supervisor terminal states; got {0})".format(result_norm))
    # FEAT-091: review injection-scope record (delta revisit). Default
    # "full" keeps every pre-FEAT-091 caller byte-compatible; "delta"
    # requires an anchor (prev-round report path or diff anchor).
    scope_norm = str(scope or "full").strip().lower()
    if scope_norm not in ("full", "delta"):
        return refused("scope must be full | delta (FEAT-091; got {0!r})".format(scope))
    if delta_base is not None and not str(delta_base).strip():
        return refused("delta_base must be a non-empty path/anchor")
    if delta_base is not None and scope_norm != "delta":
        return refused("delta_base requires scope=delta (FEAT-091; scope={0})".format(
                scope_norm))

    # Resolve destinations.
    if evidence_dir is None:
        if root is None:
            return refused("root or evidence_dir is required")
        evidence_dir = Path(root) / ".governance"
    evidence_dir = Path(evidence_dir)
    native_binding = None
    runtime_path = evidence_dir / "flow-unit-runtime.json"
    if runtime_file is not None and Path(runtime_file).resolve() != runtime_path.resolve():
        return refused("the scoped runtime must belong to the review's host", code="loop_binding")
    observed_loop = None
    # S4: --force never touches a gate-bound record. The record-only face is
    # its own refusal (CR0-06); the non-record-only face falls to the
    # unit/gate registration guard below, once `assigned` is known.
    if force and record_only and gate_id:
        return refused(
            "--record-only is an independent observation and carries no gate "
            "verdict; --force cannot turn it into a gate review",
            code="loop_binding",
            cause_key="force_with_record_only_gate",
            remedy=_NEW_ROUND_REMEDY)
    if record_only and gate_id:
        return refused("an independent observation cannot apply a gate verdict")
    from loop_workflow import _payload, review_binding
    try:
        units = _payload(runtime_path)["flow_units"]
        alias_unit = None
        task_contract = "task" if is_task_id(raw_task_id) else "third"
        canonical_task = raw_task_id
        if task_contract == "third":
            alias_source = next(
                (u for u in units
                 if u.get("flow_unit_id") == raw_task_id), None)
            if alias_source is not None and is_task_id(
                    str(alias_source.get("task_id") or "")):
                canonical_task = str(alias_source["task_id"])
                alias_unit = raw_task_id
                task_contract = "alias"
        task_id = canonical_task
        matching = [u for u in units if u["task_id"] == task_id and (not unit_id or u["flow_unit_id"] == unit_id)]
        assigned = any(u["runtime_status"] in ("active", "dormant") for u in matching)
        if record_only and unit_id and not matching and result_norm != "BLOCKED":
            raise ValueError("no such unit for this observed task")
        if len(matching) == 1 and (record_only or (not assigned and not unit_id and not gate_id)):
            subject = matching[0]
            observed_loop = {"unit": subject["flow_unit_id"], "attempt": len(subject.get("gate_history", [])),
                             "cas_version": subject["loop_state"].get("cas_version")}
    except (ValueError, OSError) as exc:
        return refused_exc(exc, code="loop_binding")
    # S4 (CR0-03): the unit/gate-bound registration refusal is checked here —
    # before key resolution, the report read, tree binding and
    # review_binding — so a refused request activates no unit, writes no event
    # and takes no revalidation reading.
    if force and not record_only and (unit_id or gate_id or assigned):
        return refused(
            "--force does not apply to a registration that binds a unit or "
            "gate; that review record is never overwritten",
            code="loop_binding",
            cause_key="force_on_bound_registration",
            remedy=_NEW_ROUND_REMEDY)
    # S4: a record-only registration that names a unit is still unit-scoped,
    # so it takes the same immutable path as a gate review.
    if force and record_only and unit_id:
        return refused(
            "--force applies only to --record-only registrations that bind "
            "no unit or gate; a unit-scoped record is not overwritten",
            code="loop_binding",
            cause_key="force_with_record_only_unit",
            remedy=_NEW_ROUND_REMEDY)
    # FIX-314 key-face resolution: the record key is (task, round, reviewer).
    # The canonical name stays the FIRST reviewer's slot — backward
    # compatible with every pre-FIX-314 record (a reviewer-less legacy file
    # is an unnamed owner that is never rewritten); a DIFFERENT reviewer for
    # the same task+round is namespaced beside it. The FIX-289⑤ guard below
    # then protects each reviewer's OWN file: three identical keys are still
    # refused without force, while the two halves of one review round
    # (REL-076 M-3) never overwrite each other.
    canonical_name, review_id = _record_names(task_id, round_n)
    review_file = evidence_dir / canonical_name
    reviewer_slug = None
    original_ledger = None
    canonical_id = f"REVIEW-{task_id}-R{round_n}"
    ledger_path = evidence_dir / "authority-ledger/events.jsonl"
    if (runtime_path.is_file() or require_loop) and ledger_path.is_file():
        from checks.loop_receipts import checked_review_ledger, review_events
        try:
            original_ledger = checked_review_ledger(evidence_dir.parent)
        except ValueError as exc:
            return refused_exc(exc, code="ledger_refused")
    canonical_events = review_events(original_ledger, canonical_id) if original_ledger else []
    canonical_bound = [e for e in canonical_events if e["payload"].get("loop_binding")]
    if canonical_bound and (len(canonical_events) != 1 or canonical_bound[0].get("actor") != "review_record"
                            or canonical_bound[0]["payload"].get("task_id") != task_id
                            or canonical_bound[0]["payload"].get("round") != round_n):
        return refused(f"ambiguous original review {canonical_id} in {ledger_path}", code="loop_gate_pending",
                       transactions=[e["transaction_id"] for e in canonical_events])
    if reviewer:
        reviewer_slug = _reviewer_slug(reviewer)
        if not reviewer_slug:
            return refused("reviewer does not normalize to a filename-safe slug "
                "(ASCII alnum runs joined by dashes): {0!r}".format(reviewer))
        if review_file.exists() or canonical_bound:
            try:
                owner = (_read_record_reviewer(review_file) if review_file.exists()
                         else canonical_bound[0]["payload"]["reviewer"])
                if canonical_bound and owner != canonical_bound[0]["payload"]["reviewer"]:
                    return refused(f"machine receipt {review_file} disagrees with its original reviewer",
                                   code="loop_gate_pending")
            except (OSError, UnicodeDecodeError) as exc:
                # UnicodeDecodeError is a ValueError, NOT an OSError: a
                # non-UTF-8 record (the Windows GBK/ANSI mojibake family)
                # must fail closed to the same error dict — review-FIX-314-
                # CODE-R0 P1-1 — never escape as a raw traceback.
                return refused("cannot read existing review record to resolve the "
                    "(task, round, reviewer) key: {0}".format(exc))
            if owner != str(reviewer).strip():
                name, review_id = _record_names(task_id, round_n, reviewer_slug)
                review_file = evidence_dir / name
    evidence_path = evidence_dir / "evidence-log.md"
    today = date.today().isoformat()

    # 0. FIX-289⑤ overwrite guard (READ-ONLY face; the backup itself is
    # deferred to the file-write phase so a refused transaction leaves no
    # stray artifacts): a task+round+reviewer review record is immutable by
    # default. Historical backfill / migrated records must never be silently
    # replaced (REL-073 same-number overwrite near-miss). force=True opts in
    # with an audit trail.
    file_preexisted = review_file.exists()
    prior_events = review_events(original_ledger, review_id) if original_ledger else []
    alias_note = _alias_disclosure_note(
        units, original_ledger, task_id, alias_unit)
    if any(e["payload"].get("loop_binding") for e in prior_events):
        if force:
            return refused("the existing review record is bound to a unit or gate and is immutable; --force does not overwrite it",
                           code="loop_binding", cause_key="force_on_bound_existing_record", remedy=_NEW_ROUND_REMEDY)
        replay = _existing_gate_review(evidence_dir.parent, units, prior_events, review_id, task_id, round_n,
                                     reviewer, result_norm, report_path, unit_id, gate_id, scope_norm,
                                     record_only, original_ledger, bind_files, bind_tree, delta_base,
                                     awaiting_user)
        return _with_path_window(
            replay, evidence_dir=evidence_dir, task_id=task_id,
            raw_task_id=raw_task_id, task_contract=task_contract,
            units=units, ledger=original_ledger, unit_id=unit_id,
            gate_id=gate_id, round_n=round_n, result_norm=result_norm,
            plugin_home=plugin_home, alias_note=alias_note,
            events=prior_events)
    if file_preexisted and not force:
        return refused(
            "review record already exists: {0} — refusing to overwrite "
            "(FIX-289⑤ task+round+reviewer record guard; historical "
            "backfill data is protected). An independent record can be "
            "replaced deliberately with force=True (CLI: --record-only "
            "--force, plus the record's own --reviewer when it names one): "
            "the previous record is backed up and the overwrite is marked "
            "in the new record. A gate review cannot be overwritten — "
            "register a new review round instead.".format(review_file),
            code="review_record_exists",
            remedy=_NEW_ROUND_REMEDY)

    # FIX-717 D1/C2/E3: canonical receipt priority is already applied above.
    # With no canonical receipt/file at this key, look up old alias-era
    # receipts by identity (unit of the canonical task, round, reviewer).
    if not file_preexisted and not prior_events and original_ledger is not None:
        candidates = _alias_receipt_candidates(
            evidence_dir, original_ledger, units, task_id, round_n, reviewer)
        if len(candidates) > 1:
            if unit_id:
                matches = [item for item in candidates
                           if item.get("unit") == unit_id]
                if len(matches) == 1:
                    candidates = matches
                else:
                    return refused(
                        "multiple alias-era review receipts match task {0} "
                        "round R{1}, and --unit {2} matches none of them: "
                        "{3}".format(
                            task_id, round_n, unit_id,
                            ", ".join(sorted(item["review_id"]
                                             for item in candidates))),
                        code="loop_gate_pending",
                        candidates=sorted(item["review_id"]
                                          for item in candidates))
            else:
                return refused(
                    "multiple alias-era review receipts match task {0} round "
                    "R{1}: {2}; name one with --unit".format(
                        task_id, round_n,
                        ", ".join(sorted(item["review_id"]
                                         for item in candidates))),
                    code="loop_gate_pending",
                    candidates=sorted(item["review_id"]
                                      for item in candidates))
        if candidates:
            candidate = candidates[0]
            if candidate.get("bound"):
                replay = _existing_gate_review(
                    evidence_dir.parent, units, candidate["events"],
                    candidate["review_id"], candidate["unit"], round_n,
                    reviewer, result_norm, report_path, unit_id, gate_id,
                    scope_norm, record_only, original_ledger, bind_files,
                    bind_tree, delta_base, awaiting_user,
                    alias_identity=True)
                return _with_path_window(
                    replay, evidence_dir=evidence_dir, task_id=task_id,
                    raw_task_id=raw_task_id, task_contract=task_contract,
                    units=units, ledger=original_ledger, unit_id=unit_id,
                    gate_id=gate_id, round_n=round_n,
                    result_norm=result_norm, plugin_home=plugin_home,
                    alias_note=alias_note, events=candidate["events"])
            return refused(
                "review record already exists: {0} — refusing to overwrite "
                "(FIX-289⑤ task+round+reviewer record guard; historical "
                "backfill data is protected). An independent record can be "
                "replaced deliberately with force=True (CLI: --record-only "
                "--force, plus the record's own --reviewer when it names "
                "one): the previous record is backed up and the overwrite "
                "is marked in the new record. A gate review cannot be "
                "overwritten — register a new review round instead.".format(
                    candidate["file"]),
                code="review_record_exists",
                remedy=_NEW_ROUND_REMEDY)

    # 0b. REL-108 S4 overwrite guards (CR0-01): an existing record is read
    # once here — the binding face and the reviewer-signature face share this
    # read. A record bound to a unit or gate (field line, or a ledger
    # review_recorded event carrying loop_binding) is never overwritten; a
    # record that names a reviewer cannot be replaced anonymously. Both
    # refusals precede the report read and any write.
    if file_preexisted and force:
        try:
            existing_text = review_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return refused(
                "cannot read existing review record for backup: {0} "
                "(nothing written; repair the record encoding, then "
                "re-run)".format(exc), code="backup_unreadable")
        if re.search(r"^[-*][ \t]*(?:unit|gate):", existing_text,
                     re.MULTILINE | re.IGNORECASE):
            return refused(
                "the existing review record is bound to a unit or gate and "
                "is immutable; --force does not overwrite it",
                code="loop_binding",
                cause_key="force_on_bound_existing_record",
                remedy=_NEW_ROUND_REMEDY)
        try:
            from authority_ledger import _read_events_raw, ledger_paths
            import inspect
            _ledger_call_ok = any(
                p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                           inspect.Parameter.POSITIONAL_OR_KEYWORD,
                           inspect.Parameter.VAR_POSITIONAL)
                for p in inspect.signature(_read_events_raw).parameters.values())
        except (ImportError, AttributeError, TypeError, ValueError):
            _ledger_call_ok = False  # ledger-face fallback: record face holds
        if _ledger_call_ok:
            try:
                _ledger_dir, events_path, _snapshot_path = ledger_paths(
                    evidence_dir)
                events, integrity = _read_events_raw(events_path)
            except UnicodeDecodeError as exc:
                return refused(
                    "the authority ledger events file is not valid UTF-8: "
                    "{0} (nothing written; repair the ledger, then re-run)"
                    .format(exc), code="ledger_refused")
            except OSError as exc:
                return refused(
                    "cannot read the authority ledger events file: {0} "
                    "(nothing written; repair the ledger, then re-run)"
                    .format(exc), code="ledger_refused")
            except Exception as exc:  # a JSON line that is not an object
                return refused(
                    "the authority ledger events file is malformed: a line "
                    "is valid JSON but not an object ({0}); nothing written"
                    .format(exc), code="ledger_refused")
            if not integrity.get("ok"):
                return refused(
                    "the authority ledger integrity check failed: {0} "
                    "(nothing written; repair the ledger, then re-run)"
                    .format("; ".join(integrity.get("problems") or [])
                            or "torn tail"),
                    code="ledger_refused")
            for event in events:
                payload = event.get("payload") or {}
                if (event.get("kind") == "review_recorded"
                        and event.get("actor") == "review_record"
                        and payload.get("review_id") == review_id
                        and payload.get("loop_binding")):
                    return refused(
                        "the existing review record is bound to a unit or "
                        "gate and is immutable; --force does not overwrite it",
                        code="loop_binding",
                        cause_key="force_on_bound_existing_record",
                        remedy=_NEW_ROUND_REMEDY)
        match = _RECORD_REVIEWER_RE.search(existing_text)
        existing_reviewer = match.group(1).strip() if match else None
        if (not reviewer and existing_reviewer
                and existing_reviewer.lower() != "unknown"):
            return refused(
                "overwriting an existing record requires --reviewer: an "
                "unnamed overwrite would replace its reviewer with unknown",
                code="command_refused",
                cause_key="force_overwrite_requires_reviewer",
                remedy="Re-run with {0}, naming the reviewer whose record "
                       "is replaced".format(_OVERWRITE_COMMAND))

    # ── FEAT-094 step 1 — 提交报告: read the report + pin its bytes ──
    report_face = _resolve_report_face(report_path, root)
    if report_face is None:
        return refused("report not readable: {0} — FEAT-094 trust chain requires the "
            "reviewed report's bytes (sha256 pin); no report, no record "
            "(fail-closed)".format(report_path))
    report_resolved, report_bytes, report_text = report_face
    report_sha256 = hashlib.sha256(report_bytes).hexdigest()

    repo_root = root if root is not None else evidence_dir.parent
    if bind_tree is not None:
        if (not re.fullmatch(_GIT_OID, bind_tree) or _git_output(repo_root, "cat-file", "-t", bind_tree) != "tree"
                or not re.search(r"(?<![0-9a-f])" + re.escape(bind_tree) + r"(?![0-9a-f])", report_text)):
            return refused("the review report must identify the existing immutable candidate tree", code="tree_binding")
    try:
        binding = _snapshot_binding(repo_root, bind_files, bind_tree)
        if bind_tree is not None:
            binding["tree"] = bind_tree
    except ValueError as exc:
        return refused_exc(exc, code="tree_binding")
    # FIX-659 §3.2: only --bind-file paths count (the report never binds; a
    # reviewed tree is its own scope). Warning only — never a refusal.
    binding_scope = _binding_scope(repo_root, bind_files, bind_tree,
                                   report_path=report_resolved)

    # Select and validate the prospective gate without activating dormant work.
    if not record_only and (unit_id or gate_id or assigned):
        try:
            if not reviewer:
                raise ValueError("a scoped gate requires an identified reviewer")
            from loop_engine import reviewer_gates
            allowed = reviewer_gates(reviewer)
            native_binding = review_binding(root or evidence_dir.parent, task_id, unit_id, gate_id,
                                            allowed_gates=allowed, prepare_only=True)
            if native_binding.get("release_reviewer") and reviewer != native_binding["release_reviewer"]:
                raise ValueError("this version requires its designated release reviewer")
        except (ValueError, OSError) as exc:
            return refused_exc(exc, code="loop_binding")

    # ── FIX-664 §3.7 — write-side review line + four rules ────────────────
    # Insertion point: after the existing record/replay branch (replays are
    # never re-judged) and after the native binding. The line is
    # ``(task, gate)``; the unit only binds the receipt.
    if native_binding and gate_id and gate_id != native_binding.get("gate"):
        return _line_refusal(
            "the requested --gate {0} disagrees with the resolved review line "
            "{1}; run loop status --unit {2} --json and register against its "
            "current gate".format(gate_id, native_binding.get("gate"),
                                  native_binding.get("unit")),
            "line_conflict")
    if native_binding and unit_id and unit_id != native_binding.get("unit"):
        return _line_refusal(
            "the requested --unit {0} disagrees with the resolved review line "
            "unit {1}; run loop status --unit {1} --json and re-run with the "
            "matching scope".format(unit_id, native_binding.get("unit")),
            "line_conflict")
    line = _line_binding(task_id, native_binding=native_binding, units=units,
                         ledger=original_ledger, unit_id=unit_id)
    gate_lines = _task_gate_lines(original_ledger, task_id)
    if (record_only and not unit_id and result_norm != "BLOCKED"
            and result_norm not in ("ABORTED", "UNKNOWN")
            and len(gate_lines) > 1):
        return _line_refusal(
            "this task has multiple review lines ({0}); name the line with "
            "--unit <open-unit>, or drop --record-only and register a gate "
            "review with --gate <Gx>".format(", ".join(sorted(gate_lines))),
            "line_unbound")
    line_gate = line.get("gate")
    if record_only and result_norm == "BLOCKED":
        if unit_id:
            if not line_gate:
                return _line_refusal(
                    "a record-only BLOCKED must name the review line: unit {0} "
                    "has no current or recorded gate; bind an open unit or "
                    "register a gate review".format(unit_id),
                    "record_only_unbound")
        else:
            if (not any(str(raw).strip() for raw in (bind_files or ()))
                    or len(gate_lines) != 1):
                return _line_refusal(
                    "a record-only BLOCKED must name the review line: pass "
                    "--unit <open-unit> or, on a single-line task, --bind-file "
                    "<reviewed path>; this receipt is kept as an observation "
                    "record for review coverage and the machine trail.",
                    "record_only_unbound")
            line_gate = next(iter(gate_lines))
            line = {"task": task_id, "unit": None, "gate": line_gate,
                    "source": "implicit"}
    # FIX-690 §3.1 (RD-K2-M-7): a parked review line refuses every new
    # round, including --record-only observations and the blocking receipt
    # (N-38); the exit is a new-information re-registration.  ABORTED /
    # UNKNOWN are supervisor terminal facts, not review rounds (N-12).
    registration_snapshot = None
    if result_norm not in ("ABORTED", "UNKNOWN"):
        registration_snapshot = _goal_line_snapshot(evidence_dir, task_id)
        parked_guard = line_parked_guard(
            task_id, line_gate, round_n, governance_dir=evidence_dir,
            snapshot=registration_snapshot)
        if parked_guard is not None:
            return parked_guard
    # FIX-690 K2: the accepted-degraded line chain (FIX-664 C5) is retired
    # with the escalation face — a further round on the same line is judged
    # by the path window / V7 instead of a reopen decision.
    fuse_guidance = None
    limit_hit = False
    limit_branch = None
    limit_value = None
    nc_after = None
    path_window_face = None
    path_window_out = None
    if line_gate and result_norm not in ("ABORTED", "UNKNOWN"):
        from checks.review_fuse import load_segment_fuse_limit
        limit, _limit_warnings = load_segment_fuse_limit(plugin_home)
        limit_value = limit
        path_window_out, path_window_face = _path_window_output(
            evidence_dir=evidence_dir, task_id=task_id,
            raw_task_id=raw_task_id, task_contract=task_contract,
            line_gate=line_gate, round_n=round_n, result_norm=result_norm,
            limit=limit, alias_note=alias_note,
            snapshot=registration_snapshot)
        if result_norm == "NEEDS_CHANGE":
            if not path_window_face or not path_window_face.get("ok"):
                limit_hit = False
            else:
                nc_before = int(path_window_face.get("nc", 0))
                nc_after = nc_before + 1
                limit_hit = nc_before >= limit
                if limit_hit:
                    limit_branch = "limit"
                elif nc_after >= limit:
                    # MK6R-M1: the warning is NOT a limit round — no command
                    # is bound here (the current receipt would be the wrong
                    # trigger round); the next registration prints its own.
                    limit_branch = "warning"
        elif result_norm == "BLOCKED" and not awaiting_user:
            limit_hit = True
            limit_branch = "blocked"
    else:
        path_window_out, _window = _path_window_output(
            evidence_dir=evidence_dir, task_id=task_id,
            raw_task_id=raw_task_id, task_contract=task_contract,
            line_gate=line_gate, round_n=round_n, result_norm=result_norm,
            limit=limit_value or 3, alias_note=alias_note,
            snapshot=registration_snapshot)

    # ── FEAT-094 step 2 — 验证结构与修订: conflict check + snapshot ──
    declarations = _registration_verdict_tokens(report_text)
    if native_binding and result_norm in ("APPROVED", "APPROVED_WITH_NOTES") and declarations != {result_norm}:
        return refused("a scoped approval requires the review report's unambiguous verdict",
                       code="review_verdict", remedy=_SCOPED_VERDICT_REMEDY)
    if native_binding and native_binding.get("release_version"):
        version = re.escape(native_binding["release_version"])
        if not re.search(r"(?<![0-9.])" + version + r"(?![0-9]|\.[0-9])", report_text):
            return refused("the release report must identify the reviewed candidate version", code="release_version")
    # Keep the old no-declaration refusal for observations. It cannot authorize a gate.
    report_verdicts = declarations if native_binding else declarations or _legacy_report_verdict_tokens(report_text)
    if (result_norm not in _CONFLICT_EXEMPT_RESULTS
            and (len(declarations) > 1 or (report_verdicts and result_norm not in report_verdicts))):
        return refused("CONFLICT: report {0} clearly carries verdict token(s) "
                "{1} but the claimed result is {2} — refused (FEAT-094 ③ "
                "禁乐观者胜出: report/machine-record divergence is never "
                "auto-resolved). Disposition (manual): align the two (fix "
                "the report's conclusion or the --result claim) and re-run; "
                "a supervisor may instead record BLOCKED / "
                "ABORTED / UNKNOWN without a matching token".format(
                    report_path, sorted(report_verdicts), result_norm),
                code="conflict_report_vs_record",
                conflict={"report_verdicts": sorted(report_verdicts),
                          "claimed": result_norm})
    if result_norm == "APPROVED_WITH_NOTES":
        blocker_conflict = _registration_blocker_conflicts(report_text)
        if blocker_conflict:
            return _registration_blocker_refusal(report_path, result_norm, blocker_conflict)
    try:
        writer, batch, obligations, row = _prepare_review_ledger(
            evidence_dir, task_id=task_id, round_n=round_n,
            result_norm=result_norm, review_id=review_id, reviewer=reviewer,
            report_path=report_path, report_sha256=report_sha256,
            binding=binding, scope_norm=scope_norm, review_file_name=review_file.name,
            today=today,
            native_binding=native_binding, observed_loop=observed_loop,
            awaiting_user=awaiting_user, record_only=record_only,
            path_window=path_window_out)
    except Refusal as exc:
        return refused_exc(exc)
    except Exception as exc:
        return refused("authority ledger refused the review transaction — the five-step transaction is refused wholesale (nothing written; FEAT-094 fail-closed): {0}".format(exc), code="ledger_refused", ledger_detail=str(exc))
    if _preflight:
        return _REQUIRE_RUNTIME_LOCK
    gate_action = bool(native_binding and result_norm not in ("ABORTED", "UNKNOWN"))
    if gate_action:
        from loop_workflow import (
            _pending_release_review, _require_dependencies, _unit, _validate_review_inputs, start_review_work,
        )
        import loop_paro_engine

        review_snapshot = dict(binding, scope=scope_norm)

        def confirm_review():
            face = _resolve_report_face(report_path, repo_root)
            latest = _snapshot_binding(repo_root, bind_files, bind_tree)
            if (face is None or hashlib.sha256(face[1]).hexdigest() != report_sha256
                    or any(latest[k] != binding[k] for k in ("commit", "bindings"))):
                raise ValueError("the reviewed report or candidate changed before registration")

        started = None
        try:
            from checks.loop_receipts import _formal_rows
            if prior_events or _formal_rows(repo_root).get(review_id):
                raise ValueError(f"{review_id} already has an original ledger or evidence entry; preserve it")
            deferred = _pending_release_review(_unit(_payload(runtime_path), native_binding["unit"]))
            if deferred:
                # On a release recheck, keep registration read-only until the final candidate check.
                # Gate consumption, including recovery, owns the eventual activation.
                _registration.enter_context(loop_paro_engine._commit_lock(runtime_path))
            prepared = start_review_work(repo_root, task_id, native_binding, result_norm, binding["bindings"],
                                         confirm_review, review_snapshot=review_snapshot, registration_only=deferred)
            if not deferred:
                started = prepared
                _registration.enter_context(loop_paro_engine._commit_lock(runtime_path))
            current_state = _payload(runtime_path)
            current = _unit(current_state, native_binding["unit"])
            if loop_paro_engine._json_value_text(current) != loop_paro_engine._json_value_text(prepared):
                raise ValueError("unit changed after admitting the review; inspect its current attempt and CAS")
            confirm_review()
            _require_dependencies(repo_root, current_state, current)
            _validate_review_inputs(repo_root, current_state, current, native_binding["gate"], native_binding,
                                    result_norm, binding["bindings"], review_snapshot=review_snapshot)
            started = current
        except (ValueError, OSError) as exc:
            if started:
                return _interrupted_gate_review(repo_root, started, review_id, native_binding, exc)
            return refused_exc(exc, code="loop_gate_pending")

    # ── FEAT-094 steps 3+4 — the atomic ledger core (登记发现 event +
    # 自动生成后续义务, one transact batch; anti-evaporation ordering:
    # the ledger commits FIRST, files follow) ──
    try:
        ledger_face = _commit_review_ledger(evidence_dir, writer, batch)
    except Refusal as exc:
        return refused_exc(exc)
    except Exception as exc:  # LedgerError family — structured, never raise
        if gate_action:
            return _interrupted_gate_review(repo_root, started, review_id, native_binding, exc)
        return refused("authority ledger refused the review transaction — the "
                "five-step transaction is refused wholesale (nothing "
                "written; FEAT-094 fail-closed): {0}".format(exc), code="ledger_refused", ledger_detail=str(exc))

    # ── FIX-690 §1.2 step 4 — best-effort line hooks AFTER the ledger
    # commit (the ledger is the source of truth; a hook failure is a
    # disclosure and the next entry point reconciles the markers) ──
    bridge_face = _review_bridge_hooks(
        task_id=task_id, gate=line_gate, round_n=round_n,
        review_id=review_id, result_norm=result_norm,
        awaiting_user=awaiting_user, limit_hit=limit_hit,
        governance_dir=evidence_dir)

    # FIX-690 MK6R2-M1/M2/M3: the guidance is rendered from the ACTUAL
    # post-commit bridge result (marker id/round, hook failure, bridge
    # disabled) and the bridge's own goal-line applicability condition;
    # the pre-limit warning never binds this round's receipt.
    if limit_branch is not None:
        try:
            fuse_guidance = _render_limit_guidance(
                branch=limit_branch, task_id=task_id, line_gate=line_gate,
                review_id=review_id, governance_dir=evidence_dir,
                bridge_face=bridge_face, nc_after=nc_after,
                limit=limit_value,
                unit_id=(line.get("unit")
                         or (native_binding or {}).get("unit")))
        except Exception as exc:  # noqa: BLE001 — post-commit guidance read
            # failure: keep the committed registration and finish the record
            # and evidence row; disclose only a verification path.
            goal_hint = ""
            if isinstance(bridge_face, dict):
                goal_hint = str(bridge_face.get("goal_id") or "")
            verify = ("`goal-bridge --action status --goal {0}`".format(
                goal_hint) if goal_hint else
                "`goal-bridge --action status --goal <goal>`")
            fuse_guidance = (
                "the goal line cannot be verified (limit guidance read "
                "failure: {0}) — a read error is not an absent goal and not "
                "an absent marker. Run {1} (READ-ONLY) and register only "
                "after the goal artifact and line marker state are confirmed. "
                "Do not register on the task-level line; do not stop to ask "
                "the user.".format(exc, verify))

    # ── FEAT-094 step 3 (file faces) + step 5 (状态) ──
    force_note = None
    backup_pin_protection = None
    if file_preexisted:
        try:
            previous_text = review_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            # P1-1 (review-FIX-314-CODE-R0): same half-face on the force
            # backup read — a non-UTF-8 record fails closed to the error
            # dict, not to a raw UnicodeDecodeError. The ledger transaction
            # already committed — disclosed via ledger_face.
            return refused("cannot read existing review record for backup: {0} "
                    "(ledger transaction {1} already committed — the "
                    "review events are durable, re-run with --record-only "
                    "--force, plus the record's own --reviewer when it names "
                    "one, after repairing the record encoding)".format(
                        exc, ledger_face.get("transaction_id")), code="backup_unreadable", ledger=ledger_face)
        backup_name = "{0}.pre-{1}.md".format(
            review_file.name[: -len(".md")],
            datetime.now().strftime("%Y%m%dT%H%M%S%f"))
        try:
            (evidence_dir / backup_name).write_text(
                previous_text, encoding="utf-8")
        except OSError as exc:
            return refused("cannot write overwrite backup: {0} (ledger "
                         "transaction {1} already committed)".format(
                             exc, ledger_face.get("transaction_id")), code="backup_unwritable", ledger=ledger_face)
        force_note = backup_name
        try:
            backup_pin_protection = _protect_backup_trees(
                repo_root, previous_text, new_tree=binding.get("tree"),
                new_tree_verified="tree" in binding)
        except Exception as exc:  # protection is a disclosure, never a refusal
            backup_pin_protection = {"result": "unavailable", "detail": str(exc)}

    trust_fields = [
        "- report_sha256: {0}".format(report_sha256),
        "- snapshot_commit: {0}".format(binding["commit"]),
        "- snapshot_worktree: {0}".format(binding["worktree"]),
    ]
    if observed_loop:
        trust_fields.append("- observed_loop: " + json.dumps(observed_loop, sort_keys=True, separators=(",", ":")))
    if "tree" in binding:
        trust_fields.append(f"- snapshot_tree: {binding['tree']}")
    if native_binding:
        trust_fields.extend(f"- {key}: {value}" for key, value in native_binding.items())
    for bound in binding["bindings"]:
        trust_fields.append("- snapshot_bind: {0}={1}".format(
            bound["path"], bound["hash"]))
        if bound.get("mode"):
            trust_fields.append("- snapshot_mode: {0}={1}".format(bound["path"], bound["mode"]))
    review_text = _review_file_text(
        task_id, round_n, result_norm, reviewer, report_path, today, "pending",
        force_note=force_note, scope=scope_norm, delta_base=delta_base,
        trust_fields=trust_fields,
        abort_reason=str(abort_reason) if abort_reason else None,
        awaiting_user=awaiting_user, path_window=path_window_out)
    try:
        review_file.write_text(review_text, encoding="utf-8")
    except OSError as exc:
        if gate_action:
            return _interrupted_gate_review(repo_root, started, review_id, native_binding, exc)
        return refused("cannot write review file: {0} (ledger transaction "
                     "{1} already committed — the review events are "
                     "durable; re-running this command converges: the "
                     "obligation is already_open so no duplicate "
                     "registers)".format(
                         exc, ledger_face.get("transaction_id")), code="review_file_unwritable", ledger=ledger_face)

    from contextlib import nullcontext
    from governance_store import _TargetLock, StoreError
    try:
        with (_TargetLock(evidence_path) if gate_action else nullcontext()):
            with evidence_path.open("a", encoding="utf-8") as fh:
                fh.write("\n" + row)
    except (OSError, StoreError) as exc:
        if gate_action:
            return _interrupted_gate_review(repo_root, started, review_id, native_binding, exc)
        # Compensation (five-step atomicity, no half-commit window): a
        # review file THIS transaction created is removed again; a forced
        # overwrite keeps the new record + backup (the previous record is
        # preserved at the backup path — disclosed, never destroyed).
        if not file_preexisted:
            try:
                review_file.unlink()
            except OSError:
                pass
        return refused("cannot append evidence row: {0} — review file "
                "{1}was removed again (transaction compensated); the "
                "ledger transaction {2} already committed (durable, "
                "disclosed — re-run to converge)".format(
                    exc,
                    "" if not file_preexisted else
                    "kept (force overwrite; previous record preserved at "
                    "{0}) ".format(force_note),
                    ledger_face.get("transaction_id")), code="evidence_row_unwritable", ledger=ledger_face)

    pin_protection = None
    if "tree" in binding:
        try:
            capability = _git_no_lazy_fetch_capability(repo_root)
            pin_protection = _protect_tree(repo_root, binding["tree"],
                                           no_lazy_fetch=capability, verified_present=True)
        except Exception as exc:  # protection is a disclosure, never a refusal
            pin_protection = {"result": "unavailable", "detail": str(exc)}

    wiring = {"wired": False, "decision": "recorded", "reason": "independent or interrupted observation"}
    if gate_action:
        _registration.close()
        from loop_workflow import _gate_review_locked
        try:
            wiring = _gate_review_locked(root or evidence_dir.parent, native_binding["unit"], native_binding["gate"], review_id)
        except (ValueError, OSError) as exc:
            try:
                actual = _unit(_payload(runtime_path), native_binding["unit"])
            except (ValueError, OSError):
                actual = {**started, "loop_state": {"cas_version": None}}
            return _interrupted_gate_review(repo_root, actual, review_id, native_binding, exc)

    summary = {
        "review_id": review_id,
        "task_id": task_id,
        "round": round_n,
        "reviewer": reviewer,
        "result": result_norm,
        "review_file": str(review_file),
        "evidence_row_written": True,
        "wiring": wiring,
        **_review_summary_artifacts(report_resolved, review_file, review_id, wiring),
        "revisit_required": result_norm == "NEEDS_CHANGE",
        "scope": scope_norm,
        "trust": {
            "report_path": str(report_resolved),
            "report_sha256": report_sha256,
            "report_bytes": len(report_bytes),
            "commit": binding["commit"],
            "commit_status": binding["commit_status"],
            "worktree": binding["worktree"],
            "bindings": binding["bindings"],
        },
        "ledger": ledger_face,
        "obligations": obligations,
        "binding_scope": binding_scope,
        "line": line,
        "path_window": path_window_out,
    }
    if pin_protection is not None or backup_pin_protection is not None:
        protection = dict(pin_protection or {})
        if backup_pin_protection is not None:
            protection["backup"] = backup_pin_protection
        summary["pin_protection"] = protection
    if awaiting_user:
        summary["awaiting_user"] = True
    if delta_base is not None:
        summary["delta_base"] = str(delta_base)
    if result_norm == "NEEDS_CHANGE":
        summary["next_round"] = "REVIEW-{0}-R{1}".format(task_id, round_n + 1)
        summary["prev_report"] = str(report_path)
    if fuse_guidance:
        summary["next_round_guidance"] = fuse_guidance
        print("review-record: FUSE GUIDANCE: " + fuse_guidance,
              file=sys.stderr)
    if bridge_face is not None:
        summary["bridge_trigger"] = bridge_face
        if bridge_face.get("result") in ("disclosed", "no_conclusion",
                                         "disabled", "invalid"):
            summary["bridge_trigger_disclosed"] = True
    if force_note is not None:
        summary["force_overwrite"] = True
        summary["previous_record_backup"] = str(evidence_dir / force_note)
    if binding_scope == "governance-only":
        print("review-record: WARNING: " + _BINDING_SCOPE_WARNING,
              file=sys.stderr)
    elif binding_scope == "none":
        print("review-record: WARNING: " + _BINDING_SCOPE_NO_OBJECT,
              file=sys.stderr)
    return summary


__all__ = [
    "write_review_record",
    "snapshot_binding",
    "verify_review_trust",
]


def cmd_review_record(args, *, host_root):
    """Thin entry — review-record CLI (FIX-236.1 / ADR-017 §3.4 Wiring A).

    Delegates to infra/review_record.py: the single machine-written
    review-conclusion persistence path (review-{id}-R{n}.md + evidence-log
    row) + best-effort process_gate_result wiring. Prints the JSON summary;
    exits 2 on a fail-closed input error (the record was not written).
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    force = getattr(args, "force", False)
    record_only = getattr(args, "record_only", False)
    if force and not record_only and not args.unit and not args.gate:
        summary = refused(
            "--force is effective only together with --record-only: an "
            "independent record can be replaced deliberately, a registration "
            "that may bind a unit or gate cannot",
            code="loop_binding",
            cause_key="force_without_record_only",
            remedy=("Re-run with --record-only --force to replace an "
                    "independent record (the previous record is backed up; "
                    "add the record's own --reviewer when it names one). To "
                    "bind a unit or gate, register a new review round "
                    "instead: " + _NEW_ROUND_COMMAND))
    else:
        summary = write_review_record(
            task_id=args.task,
            round_n=args.round,
            result=args.result,
            report_path=args.report,
            reviewer=args.reviewer,
            unit_id=args.unit,
            gate_id=args.gate,
            scope=getattr(args, "scope", "full"),
            delta_base=getattr(args, "delta_base", None),
            bind_files=getattr(args, "bind_file", None) or (), bind_tree=getattr(args, "bind_tree", None),
            abort_reason=getattr(args, "abort_reason", None),
            root=host_root,
            require_loop=True, record_only=record_only,
            awaiting_user=getattr(args, "awaiting_user", False), force=force,
        )
    from cli_diagnostics import with_command_remedy
    print(json.dumps(with_command_remedy("review-record", summary),
                     ensure_ascii=False, indent=2))
    if summary.get("error"):
        sys.exit(2)
