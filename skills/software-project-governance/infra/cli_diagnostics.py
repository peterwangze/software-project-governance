"""The single diagnostic envelope for expected CLI refusals (REL-108 S1a).

Today's expected refusals leave the CLI as one line (``{"error": …}`` on
stdout or ``command: error: …`` on stderr) and exit non-zero.  This module
gives every such exit ONE shape — the string ``error`` plus ``code`` /
``disposition`` / ``cause`` / ``remedy`` / ``details`` (design-0.102.1
§K1) — without touching any command family's exit-code ladder.

Two rules carry the slice:

* "expected refusal" is decided by the command's EXISTING exit (the
  boundary ``except (OSError, ValueError)`` catches and the returned
  ``{"error": …}`` faces), never by exception type — so the ~75
  ``raise ValueError`` sites in ``loop_workflow`` keep their behavior;
* exit codes stay per-family.  ``Refusal`` deliberately carries NO exit
  code: the family reads its own documented table (:func:`exit_code_for`).
  The same ``3`` means "validation" in ``task_row_update``, "retryable"
  in ``governance_store`` and "throttle" in ``enforcement-check``.

Only stdlib + ``contracts`` may be imported here (the module sits on the
import path of every command family); the per-family ladders mirror the
owning modules and a guard test pins them value-for-value.
"""

import json
import os
import sys
import traceback
from types import MappingProxyType


from contracts import (
    ERROR_CODE_DISPOSITIONS,
    ERROR_DISPOSITIONS,
    RESULT_OK,
)

FILES_ARGUMENT_HELP = "仓库相对路径用逗号或分号分隔，写在同一个 --files 参数中"
REF_ARGUMENT_METAVAR = "KIND:VALUE"


def split_ref_argument(text):
    """Split before the first delimiter, preserving later URL/path punctuation."""
    for index, char in enumerate(text):
        if char in ":=":
            return text[:index].strip(), text[index + 1:].strip()
    return text.strip(), ""


__all__ = [
    "DIAGNOSTIC_CODES",
    "EXISTING_STRING_CODES",
    "NEW_DIAGNOSTIC_CODES",
    "CODE_DISPOSITIONS",
    "COMMAND_FAMILIES",
    "COMMAND_REMEDIES",
    "GENERIC_REMEDY",
    "GOVERNANCE_STORE_REMEDY",
    "Refusal",
    "refused",
    "refused_exc",
    "envelope_fields",
    "disposition_for",
    "family_for",
    "exit_code_for",
    "render_text",
]

# ── Exit-code ladders (mirrors; value-pinned by tests) ─────────────────────

FAMILY_TASK_ROW_UPDATE = "task_row_update"
FAMILY_GOVERNANCE_STORE = "governance_store"
FAMILY_ENFORCEMENT_CHECK = "enforcement-check"
FAMILY_LOOP = "loop"
FAMILY_DEFAULT = "default"

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_RETRYABLE = 3
EXIT_STALE_NOTICE = 4
EXIT_MANUAL = 6
#: Out-of-table codes in the task_row_update family land on their
#: disposition class (design-addendum §2.8); the nine table codes keep
#: their own values below.
_TASK_ROW_UPDATE_DISPOSITION_EXIT = MappingProxyType({
    "validation": 3,
    "conflict": 4,
    "retryable": 5,
    "manual": EXIT_MANUAL,
})

#: Mirror of ``task_row_update.TASK_ROW_UPDATE_RESULT_CODES`` (six-value
#: scale: 2 usage, 3 validation, 4 conflict, 5 retryable, 6 manual; a
#: replay is code ``ok`` → 0).
TASK_ROW_UPDATE_EXIT_CODES = MappingProxyType({
    RESULT_OK: EXIT_OK,
    "schema_violation": 3,
    "cross_record_violation": 3,
    "illegal_transition": 3,
    "schema_version_unsupported": 3,
    "revision_conflict": 4,
    "operation_id_conflict": 4,
    "lock_contention": 5,
    "manual_intervention": EXIT_MANUAL,
})

#: Mirror of ``enforcement.EXIT_*`` keyed by the decision constant.
ENFORCEMENT_EXIT_CODES = MappingProxyType({
    "ALLOW": EXIT_OK,
    "HARD_BLOCK": 2,
    "THROTTLE": 3,
    "STALE_NOTICE": EXIT_STALE_NOTICE,
})

#: Command key → family.  The ``governance_store`` family is the writer
#: CLI group (``infra/governance_store.py:_emit``); everything not listed
#: keeps the historical "expected refusal → 2" value.
COMMAND_FAMILIES = MappingProxyType({
    "task-row-update": FAMILY_TASK_ROW_UPDATE,
    "evidence-append": FAMILY_GOVERNANCE_STORE,
    "decision-append": FAMILY_GOVERNANCE_STORE,
    "agent-locks-acquire": FAMILY_GOVERNANCE_STORE,
    "check-locks": FAMILY_GOVERNANCE_STORE,
    "locks-amend": FAMILY_GOVERNANCE_STORE,
    "locks-extend": FAMILY_GOVERNANCE_STORE,
    "locks-release": FAMILY_GOVERNANCE_STORE,
    "enforcement-check": FAMILY_ENFORCEMENT_CHECK,
    "loop": FAMILY_LOOP,
})

#: The per-command "what to do next" line.  Kept next to the ladder so a
#: refusal's ``remedy`` names an action of the same command family.
COMMAND_REMEDIES = MappingProxyType({
    "loop": "按 `cause` 处理后重试；状态与下一步用 "
            "`loop status --unit <id> --json` 查看",
    "change-triage": "按 `cause` 修正入参后重试；重放要求受理声明逐项相同，"
                     "记录已存在且范围不同时先人工处置 change-triage/<ID>.json",
    "review-record": "按 `cause` 修正输入后重新登记；报告须可读且与候选树一致，"
                     "状态用 `loop status --unit <id> --json` 查看",
    "review-pins": "按 `cause` 修正输入后重试；库存读数用 "
                   "`review-pins --status --format json` 查看",
    "gate-check": "按 `cause` 修正单元/门/回执参数后重试；"
                  "状态用 `loop status --unit <id> --json` 查看",
    "isolation-write": "按 `cause` 处理后重试；当前状态用 `isolation-status` 查看"
                       "（文本模式加 `--text`）",
    "goal-bridge": "按 `cause` 处理后重试；当前状态用 "
                   "`goal-bridge --action status` 查看（文本模式加 `--text`）",
    "closure-chain": "按 `cause` 处理后重试；逐 closure 的当前状态用 "
                     "`status --closure-id <ID>` 查看",
})

#: The closure-chain remedy for a ``validation`` disposition — an input the
#: caller can correct; it must NOT point at ``status --closure-id <ID>``
#: (an unknown-ID refusal would send the caller to look up that same ID).
#: Every other disposition uses ``COMMAND_REMEDIES["closure-chain"]``.
CLOSURE_VALIDATION_REMEDY = "按 `cause` 修正输入后重试"

GENERIC_REMEDY = ("按 `cause` 修正输入后重试；参数形态用 `<command> --help` "
                  "查看，机器可读状态用 `--json` 查看")

#: The writer family's next step: its refusals are operation-id idempotent,
#: so a retryable refusal is genuinely the same operation retried.
GOVERNANCE_STORE_REMEDY = ("按 `cause` 修正后重试；锁竞争与限流可原操作重试"
                           "（同一 operation id 会重放）")


def family_for(command):
    """Return the exit-code family of a command key (``None`` → default)."""
    return COMMAND_FAMILIES.get(command, FAMILY_DEFAULT)


def _disposition_of(code):
    """Non-raising disposition lookup (``None`` for unknown/``ok``)."""
    if code in ERROR_CODE_DISPOSITIONS:
        return ERROR_CODE_DISPOSITIONS[code]
    return CODE_DISPOSITIONS.get(code)


#: Keys that only the envelope builder may set; ``**extra`` may not touch
#: them (``refused("x", error=…)`` would otherwise silently re-shape the
#: envelope).
RESERVED_ENVELOPE_KEYS = ("error", "code", "disposition", "cause", "remedy", "details")


def disposition_for(code):
    """Disposition class of a diagnostic code (``ValueError`` if unknown)."""
    if code == RESULT_OK:
        raise ValueError(
            "'ok' is the success result code (contracts.RESULT_OK), never a "
            "refusal code; pass the refusal's own registered code")
    disposition = _disposition_of(code)
    if disposition is None:
        raise ValueError(
            "unknown diagnostic code {0!r}; codes are a closed table "
            "(cli_diagnostics.DIAGNOSTIC_CODES)".format(code))
    return disposition


def exit_code_for(command, code):
    """Process exit code for ``code`` in ``command``'s family.

    The ladder is read per family — the same ``3`` is validation in
    ``task_row_update``, retryable in ``governance_store`` and throttle in
    ``enforcement-check`` (design §K1).  ``ok`` is always success; unknown
    codes fall to the family's expected-refusal value.
    """
    family = family_for(command)
    if code == RESULT_OK:
        return EXIT_OK
    if family == FAMILY_TASK_ROW_UPDATE:
        if code in TASK_ROW_UPDATE_EXIT_CODES:
            return TASK_ROW_UPDATE_EXIT_CODES[code]
        # Codes outside the source table fall on their disposition class
        # (design-addendum §2.8): validation 3 / conflict 4 / retryable 5 /
        # manual (and anything unregistered) 6.
        return _TASK_ROW_UPDATE_DISPOSITION_EXIT.get(
            _disposition_of(code), EXIT_MANUAL)
    if family == FAMILY_GOVERNANCE_STORE:
        return (EXIT_RETRYABLE if _disposition_of(code) == "retryable"
                else EXIT_REFUSED)
    if family == FAMILY_ENFORCEMENT_CHECK:
        return ENFORCEMENT_EXIT_CODES.get(code, ENFORCEMENT_EXIT_CODES["HARD_BLOCK"])
    return EXIT_REFUSED


# ── Closed code table (three pairwise-disjoint segments) ───────────────────

#: Existing string codes already emitted by non-test source before this
#: slice (probe-24 §9a, 38 values) minus the eight L0 codes below.  ``ok``
#: is ``RESULT_OK`` — a success result, carried here so the inventory is
#: closed, never a refusal.  Current count: 40 = 38 (step-0 inventory,
#: including ``ok``) − 8 (the L0 codes below) + 10 (the writer-family codes
#: T4 registered).
EXISTING_STRING_CODES = (
    "ok",
    "refused",
    "retryable",
    "archive_target_conflict",
    "migration_state_conflict",
    "hot_table_diverged",
    "decision_store_authority_conflict",
    "identity_conflict",
    "migration_journal_conflict",
    "migration_context_changed",
    "migration_cursor_ahead_of_artifacts",
    "migration_journal_unreadable",
    "migration_batch_unreadable",
    "integrity_broken",
    "backup_unreadable",
    "backup_unwritable",
    "review_file_unwritable",
    "evidence_row_unwritable",
    "ledger_refused",
    "family_scan_output_refused",
    "row_family_write_migration_rejected",
    "schema_violation_row",
    "loop_binding",
    "tree_binding",
    "review_verdict",
    "release_version",
    "conflict_report_vs_record",
    "unknown_task_id",
    "review_io",
    "loop_gate_pending",
    # execution_isolation.py / goal_bridge.py closed vocabularies (their
    # own disposition tables, registered here per design-addendum §2.1 T4).
    "write_conflict",
    "under_review",
    "write_in_progress",
    "snapshot_immutable",
    "lease_expired",
    "not_holder",
    "draining_new_work_refused",
    "scope_ruling_required",
    "blocked_unauthorized",
    "unauthorized_resume",
    # Existing write-guard management refusals, structured as of S1b.
    "task_status_inventory_unreadable",
    "task_status_inventory_invalid",
    "unknown_family",
    "posture_config_unreadable",
    "no_block_active",
    "ledger_corrupt",
    "break_glass_active",
    "ledger_lock_busy",
    "no_active_break_glass",
    "unknown_action",
)

#: Nine S1a codes, the S1b composition-root internal error, and the FIX-664
#: review-line write-side refusals (REL-113 B2, DEC-570).
#: None collides with an existing code.
NEW_DIAGNOSTIC_CODES = (
    "command_refused",
    "unit_already_exists",
    "review_round_not_integer",
    "review_record_exists",
    "unknown_governance_id",
    "governance_root_unresolved",
    "control_character",
    "task_table_parse_error",
    "unknown_dependency",
    "internal_error",
    "degraded_line_closed",
    "degraded_line_unverified",
    "record_only_unbound",
    "line_conflict",
    "line_unbound",
)

#: Closed table: existing string codes + the eight L0 codes + the new codes.
DIAGNOSTIC_CODES = frozenset(
    EXISTING_STRING_CODES + tuple(ERROR_CODE_DISPOSITIONS)
    + NEW_DIAGNOSTIC_CODES)

#: Code → disposition for everything that is not an L0 code (those keep
#: ``contracts.ERROR_CODE_DISPOSITIONS``).  ``ok`` has no disposition.
CODE_DISPOSITIONS = MappingProxyType({
    "refused": "validation",
    "retryable": "retryable",
    "archive_target_conflict": "conflict",
    "migration_state_conflict": "conflict",
    "hot_table_diverged": "conflict",
    "decision_store_authority_conflict": "conflict",
    "identity_conflict": "conflict",
    "migration_journal_conflict": "conflict",
    "migration_context_changed": "conflict",
    "migration_cursor_ahead_of_artifacts": "conflict",
    "migration_journal_unreadable": "manual",
    "migration_batch_unreadable": "manual",
    "integrity_broken": "manual",
    "backup_unreadable": "manual",
    "backup_unwritable": "manual",
    "review_file_unwritable": "manual",
    "evidence_row_unwritable": "manual",
    "ledger_refused": "manual",
    "review_io": "manual",
    "family_scan_output_refused": "validation",
    "row_family_write_migration_rejected": "validation",
    "schema_violation_row": "validation",
    "loop_binding": "validation",
    "tree_binding": "validation",
    "review_verdict": "validation",
    "release_version": "validation",
    "conflict_report_vs_record": "conflict",
    "unknown_task_id": "validation",
    "loop_gate_pending": "validation",
    "degraded_line_closed": "conflict",
    "degraded_line_unverified": "manual",
    "record_only_unbound": "validation",
    "line_conflict": "conflict",
    "line_unbound": "validation",
    "command_refused": "validation",
    "unit_already_exists": "conflict",
    "review_round_not_integer": "validation",
    "review_record_exists": "conflict",
    "unknown_governance_id": "validation",
    "governance_root_unresolved": "manual",
    "control_character": "validation",
    "task_table_parse_error": "validation",
    "unknown_dependency": "validation",
    "write_conflict": "conflict",
    "under_review": "conflict",
    "write_in_progress": "conflict",
    "snapshot_immutable": "validation",
    "lease_expired": "conflict",
    "not_holder": "validation",
    "draining_new_work_refused": "conflict",
    "scope_ruling_required": "conflict",
    "blocked_unauthorized": "conflict",
    "unauthorized_resume": "conflict",
    "task_status_inventory_unreadable": "manual",
    "task_status_inventory_invalid": "manual",
    "unknown_family": "validation",
    "posture_config_unreadable": "manual",
    "no_block_active": "validation",
    "ledger_corrupt": "manual",
    "break_glass_active": "conflict",
    "ledger_lock_busy": "retryable",
    "no_active_break_glass": "validation",
    "unknown_action": "validation",
    "internal_error": "manual",
})


def _validate_tables():
    """Load-time guard: closed codes, known dispositions, disjoint segments."""
    existing = set(EXISTING_STRING_CODES)
    l0 = set(ERROR_CODE_DISPOSITIONS)
    new = set(NEW_DIAGNOSTIC_CODES)
    if existing & l0 or existing & new or l0 & new:
        raise RuntimeError("DIAGNOSTIC_CODES segments must be pairwise disjoint")
    if len(existing) + len(l0) + len(new) != len(DIAGNOSTIC_CODES):
        raise RuntimeError("DIAGNOSTIC_CODES contains duplicates")
    for code in DIAGNOSTIC_CODES - {RESULT_OK}:
        disposition = _disposition_of(code)
        if disposition is None:
            raise RuntimeError("no disposition for diagnostic code {0!r}".format(code))
        if disposition not in ERROR_DISPOSITIONS:
            raise RuntimeError(
                "disposition {0!r} of {1!r} is outside contracts.ERROR_DISPOSITIONS"
                .format(disposition, code))
    unknown = set(CODE_DISPOSITIONS) - (existing | new)
    if unknown:
        raise RuntimeError("CODE_DISPOSITIONS holds unregistered codes: {0}".format(
            sorted(unknown)))


_validate_tables()


# ── Envelope construction ─────────────────────────────────────────────────


def envelope_fields(code, message, *, cause=None, remedy=None, cause_key=None,
                    details=None):
    """The five envelope fields for an existing payload (no ``error`` key).

    Used by families whose refusal payload already carries its own
    ``error``/``detail`` shape (``governance_store``'s ``error: true``),
    so the members still come from ONE table.
    """
    if code not in DIAGNOSTIC_CODES:
        raise ValueError(
            "unknown diagnostic code {0!r}; codes are a closed table "
            "(cli_diagnostics.DIAGNOSTIC_CODES)".format(code))
    merged_details = dict(details or {})
    if cause_key is not None:
        merged_details["cause_key"] = cause_key
    return {
        "code": code,
        "disposition": disposition_for(code),
        "cause": str(message) if cause is None else cause,
        "remedy": GENERIC_REMEDY if remedy is None else remedy,
        "details": merged_details,
    }


def refused(message, *, code="command_refused", cause=None, remedy=None,
            cause_key=None, details=None, **extra):
    """Build the §K1 envelope for an expected refusal.

    ``error`` stays the human string; ``code``/``disposition``/``cause``/
    ``remedy``/``details`` are additive.  ``cause`` defaults to the
    message and ``remedy`` to the generic next step; ``cause_key`` is a
    subdivision of the cause (never an error code).  ``extra`` carries the
    fields the old dict already had (``findings``, ``record_path``, …) but
    may never override an envelope key.
    """
    clashes = sorted(set(extra) & set(RESERVED_ENVELOPE_KEYS))
    if clashes:
        raise ValueError(
            "refused() extra fields may not override the reserved envelope "
            "keys {0}; got {1}".format(list(RESERVED_ENVELOPE_KEYS), clashes))
    payload = {"error": str(message)}
    payload.update(envelope_fields(
        code, message, cause=cause, remedy=remedy,
        cause_key=cause_key, details=details))
    payload.update(extra)
    return payload


#: Fixed cause line for a verdict payload that carries no reason text
#: (non-zero exit without an ``error`` key — the §2.1 verdict row).
VERDICT_CAUSE = "the command returned a non-success verdict (no error payload)"


def variant_envelope(payload, *, remedy, code=None, cause=None, details=None):
    """Envelope members for a writer-shaped payload (§2.2 variant).

    The row keeps its existing shape: a refusal keeps its boolean ``error``
    and ``detail``; a verdict (non-zero exit without ``error``) gets the
    members only.  The caller decides which face and applies ``setdefault``.
    Code: explicit → payload ``code`` → first refusal's ``reason`` →
    ``command_refused``.  Cause: explicit → ``detail`` → first refusal's
    ``detail`` → ``reason`` → first issue → :data:`VERDICT_CAUSE`.
    """
    first = {}
    refusals = payload.get("refusals")
    if isinstance(refusals, list) and refusals and isinstance(refusals[0], dict):
        first = refusals[0]
    if not isinstance(code, str):
        code = payload.get("code")
    if not isinstance(code, str):
        code = first.get("reason")
    if not isinstance(code, str):
        code = "command_refused"
    if cause is None:
        cause = (payload.get("detail") or first.get("detail")
                 or payload.get("reason"))
    if cause is None:
        issues = payload.get("issues")
        if isinstance(issues, list) and issues and isinstance(issues[0], str):
            cause = issues[0]
    if cause is None:
        cause = VERDICT_CAUSE if "error" not in payload else str(payload.get("error"))
    return envelope_fields(code, cause, remedy=remedy, details=details)


def with_command_remedy(command, payload):
    """Swap the generic remedy for the command's own at a print exit (§2.7).

    Only the generic value is replaced; a payload that already carries a
    specific remedy is left alone.
    """
    if (isinstance(payload, dict) and payload.get("remedy") == GENERIC_REMEDY
            and command in COMMAND_REMEDIES):
        payload["remedy"] = COMMAND_REMEDIES[command]
    return payload


def render_command_json(run, *, command, fallback=None):
    """Call a command once, preserving its exit status and native JSON payload."""
    from contextlib import redirect_stdout
    from io import StringIO

    class Capture(StringIO):
        encoding = "utf-8"

        def reconfigure(self, **_settings):
            pass

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    payload = None
    with redirect_stdout(Capture()) as captured:
        try:
            result = run()
        except SystemExit as exc:
            result = exc.code
            if result is not None and not isinstance(result, int):
                print(result, file=sys.stderr)
                payload = refused(result)
                result = 1
        except Refusal as exc:
            payload = refused_exc(exc)
            result = exit_code_for(command(), exc.code)
        except Exception as exc:
            payload = refused(str(exc), code="internal_error",
                              details={"traceback": traceback.format_exc()})
            result = 1

    if fallback is not None and result is fallback:
        return fallback

    output = captured.getvalue()
    if payload is None:
        try:
            json.loads(output)
        except ValueError:
            code = result or 0
            payload = {"schema": "governance-cli/1",
                       "command": command(), "ok": code == 0,
                       "exit_code": code, "output": output}
        else:
            print(output, end="" if output.endswith("\n") else "\n")
            return result
    print(json.dumps(payload, ensure_ascii=False))
    return result


def _traceback_pin_enabled():
    return os.environ.get("GOVERNANCE_CLI_TRACEBACK") == "1"


def refused_exc(exc, *, code=None, cause=None, remedy=None, cause_key=None,
                details=None):
    """Envelope for an exception caught at an existing command boundary.

    A ``Refusal`` keeps its own fields; anything else is an in-boundary
    expected refusal (the historical behavior) with ``command_refused``
    unless the caller names a code.  ``GOVERNANCE_CLI_TRACEBACK=1`` appends
    the source stack to ``details`` so internal defects stay identifiable.
    """
    if isinstance(exc, Refusal):
        payload = exc.envelope()
        if remedy is not None and exc.remedy is None:
            payload["remedy"] = remedy
        if cause_key is not None:
            payload["details"].setdefault("cause_key", cause_key)
    else:
        payload = refused(str(exc), code=code or "command_refused",
                          cause=cause, remedy=remedy, cause_key=cause_key,
                          details=details)
    if _traceback_pin_enabled():
        try:
            if exc.__traceback__ is None:
                # A refusal constructed inline (never raised) has no traceback
                # of its own; pin the source stack captured here so the text
                # exits still show where the refusal came from (§2.5).
                text = "Traceback (most recent call last):\n" + "".join(
                    traceback.format_list(traceback.extract_stack()[:-1]))
                text += "{0}: {1}".format(type(exc).__name__, exc)
            else:
                text = "".join(traceback.format_exception(
                    type(exc), exc, exc.__traceback__))
        except Exception:  # noqa: BLE001 — no stack beats a broken refusal
            text = None
        if text:
            payload["details"]["traceback"] = text.strip()
    return payload


class Refusal(ValueError):
    """An expected refusal with a registered code, cause and remedy.

    Carries NO exit code: the command family decides it at the exit
    (``exit_code_for``) so the ladder stays per-family (design §K1).
    ``disposition`` is derived from the closed code table, never set by
    hand.  A subclass of ``ValueError`` so the existing
    ``except (OSError, ValueError)`` boundaries keep catching it.
    """

    def __init__(self, code, message, *, cause=None, remedy=None, details=None):
        self.code = code
        self.message = str(message)
        self.cause = cause
        self.remedy = remedy
        self.details = dict(details or {})
        disposition_for(code)  # closed-table check at construction
        super().__init__(self.message)

    @property
    def disposition(self):
        return disposition_for(self.code)

    def envelope(self):
        return refused(self.message, code=self.code, cause=self.cause,
                       remedy=self.remedy, details=self.details)


# ── Renderers ─────────────────────────────────────────────────────────────


def render_text(payload, *, program="verify_workflow", stream=None):
    """Render one envelope to the human-readable stderr shape (§K1)."""
    stream = sys.stderr if stream is None else stream
    details = payload.get("details") or {}
    cause_key = details.get("cause_key")
    code = payload.get("code") or "command_refused"
    head = "{0}: error: {1}".format(program, code)
    if cause_key:
        head += " [{0}]".format(cause_key)
    head += " — {0}".format(payload.get("error", ""))
    lines = [head]
    cause = payload.get("cause")
    if cause and cause != payload.get("error"):
        lines.append("  原因: {0}".format(cause))
    remedy = payload.get("remedy")
    if remedy:
        lines.append("  处理: {0}".format(remedy))
    extras = {key: value for key, value in details.items()
              if key not in ("cause_key", "traceback")}
    if extras:
        lines.append("  细节: {0}".format(
            json.dumps(extras, ensure_ascii=False, sort_keys=True)))
    trace = details.get("traceback")
    if trace:
        # GOVERNANCE_CLI_TRACEBACK=1 (design-addendum §2.5): the source stack
        # verbatim, two-space indent, no prefix word.
        lines.extend("  " + line for line in str(trace).splitlines())
    stream.write("\n".join(lines) + "\n")
