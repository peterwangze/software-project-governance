"""Register work planning, review, write controls and governance ledgers."""

import re

_REVIEW_ROUND_ARG_RE = re.compile(r"[Rr]?([0-9]+)")

#: FIX-694: synced copy of loop_alignment.TECHNICAL_LINKAGE_REMEDY (asserted
#: equal by test_audit175_k5_admission_rule.py). Importing loop_alignment here
#: would only add two modules without in-repo dependencies (loop_alignment and
#: delivery_acceptance) at startup, but it would change ArchGuard R6's startup
#: import-set fingerprint; the parser registers every subcommand on each
#: invocation, so the copy keeps that fingerprint stable.
_TECHNICAL_LINKAGE_REMEDY = (
    "技术联动无需用户授权，也不改根契约：由协调者用 decision-append 把技术决定记为决定记录，"
    "经独立复核；任务行在下一次状态迁移时用 task-row-update --refs governance_id:<决定号> 引用它，"
    "没有待迁移时决定记录本身即为留痕；在进度摘要披露。技术联动可补充取证入口或证据路径，"
    "不改单元的固定验收命令；固定验收命令的变更按 core/lifecycle.md:45 另建获授权单元；"
    "不手工改行，不写自由文本约束字段。")


def review_round_arg(text):
    """``3``/``R3``/``r3`` → 3; anything else is returned unchanged.

    Normalization only — the command that owns the parameter refuses what it
    cannot use, on its own refusal face (FIX-557).
    """
    match = _REVIEW_ROUND_ARG_RE.fullmatch(text.strip())
    return int(match.group(1)) if match else text


def _register_question_actions(parser):
    actions = parser.add_subparsers(dest="question_action", required=True)
    for action, help_text in (("check", "Check a draft without writing"),
                              ("new", "Freeze and register a draft"),
                              ("revise", "Replace a registered draft under the same machine check")):
        draft = actions.add_parser(action, help=help_text)
        draft.add_argument("--sheet", metavar="FILE", default="-",
                           help="UTF-8 JSON draft relative to the project root; '-' reads stdin (default)")
        draft.add_argument("--allow-term", dest="allowed_terms", action="append", default=[],
                           metavar="NAME", help="Allow this complete term in user-facing text (repeatable)")
        if action == "new":
            draft.add_argument("--blocking", action="store_true", help="This decision blocks work in progress")
        elif action == "revise":
            draft.add_argument("--id", required=True, metavar="Q-ID")

    ask = actions.add_parser("ask", help="Issue frozen questions")
    ask.add_argument("--id", dest="ids", required=True, action="append", metavar="Q-ID",
                     help="Include this item in one host call (repeatable)")
    ask.add_argument("--user-requested", action="store_true", help="The user explicitly requested another attempt")

    listing = actions.add_parser("list", help="List items oldest first with blocking and ghost flags")
    listing.add_argument("--json", action="store_true", help="Emit the JSON report (also the default)")
    listing.add_argument("--state", help="Only list items in this state")

    record = actions.add_parser(
        "record",
        help="Persist the outcome or disposition; per-question review is not a gate (DEC-640)",
    )
    results = record.add_subparsers(dest="result", required=True)
    # FIX-690 K4R / K-07(6): the conflict path is gone, so ``conflicting`` is
    # no longer a result subcommand (the domain refuses it as state-invalid).
    for result in ("review", "provisional", "answered", "unanswered", "host_cannot_ask",
                   "not_sent", "ratified", "parked", "withdrawn", "batch"):
        outcome = results.add_parser(result)
        if result == "batch":
            outcome.add_argument("--records", required=True, metavar="FILE",
                                 help="UTF-8 JSON array of item outcomes; '-' reads stdin")
        else:
            outcome.add_argument("--id", required=True, metavar="Q-ID")
        if result == "answered":
            outcome.add_argument("--answers", metavar="FILE",
                                 help="JSON object keyed by question number; '-' reads stdin")
        if result in ("answered", "unanswered", "host_cannot_ask", "ratified", "batch"):
            raw = outcome.add_mutually_exclusive_group(required=True)
            raw.add_argument("--raw-reply", help="The host's complete, unmodified reply")
            raw.add_argument("--raw-reply-file", metavar="FILE", help="Read the exact UTF-8 reply from a file")
        if result in ("unanswered", "host_cannot_ask"):
            outcome.add_argument("--error", help="Original host error text, if any")
        if result == "review":
            # FIX-702: per-question review is still not required to ask
            # (DEC-640); a receipt is recorded only with --bases/--bases-json.
            # Without either option the old call keeps the named cancellation.
            outcome.add_argument("--review", required=True,
                                 help="Design-review receipt file (project-relative); "
                                      "with --bases/--bases-json records an evidence-bearing receipt, "
                                      "otherwise returns the DEC-640 cancellation")
            outcome.add_argument("--conclusion", dest="conclusions", required=True, action="append",
                                 metavar="N=RESULT",
                                 help="Per-question verdict (通过/属技术取法/需修改 or "
                                      "review_pass/review_technical/review_needs_change)")
            bases = outcome.add_mutually_exclusive_group()
            bases.add_argument("--bases", metavar="FILE",
                               help="UTF-8 JSON object keyed by question number -> "
                                    "{decision, internal_terms}; '-' reads stdin")
            bases.add_argument("--bases-json", metavar="JSON",
                               help="Inline JSON object keyed by question number -> "
                                    "{decision, internal_terms} (alternative to --bases)")
        if result == "provisional":
            for field in ("assumption", "basis", "reversibility", "validation", "rollback"):
                outcome.add_argument("--" + field, required=True)
            link = outcome.add_mutually_exclusive_group()
            link.add_argument("--decision", metavar="DEC-ID")
            link.add_argument("--evidence", metavar="EVD-ID")


def _question_json_parse(raw):
    import json

    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"Invalid JSON number: {value}")

    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return json.loads(text, object_pairs_hook=unique_fields, parse_constant=invalid_constant)


def _question_cli_json(root, name):
    import sys

    raw = sys.stdin.buffer.read() if name == "-" else (root / name).read_bytes()
    return _question_json_parse(raw)


def _question_wait_minutes(plan_path):
    from governance_readers import project_config

    try:
        value = project_config(plan_path.read_text(encoding="utf-8")).get("无人值守等待时限")
    except FileNotFoundError:
        return 30
    if value is None:
        return 30
    match = re.fullmatch(r"([0-9]+)\s*分钟", value.strip())
    if not match:
        raise ValueError("项目配置的无人值守等待时限须为非负整数分钟")
    return int(match.group(1))


def run_question_batch(args, *, root, plan_path):
    """Decode CLI inputs once, then submit one operation to the question register."""
    import json
    from cli_diagnostics import refused
    from question_batch import question_batch

    action = args.question_action
    fields = ("id", "ids", "state", "blocking", "allowed_terms", "user_requested",
              "result", "review", "bases", "decision", "evidence", "raw_reply", "error")
    values = {key: getattr(args, key) for key in fields if getattr(args, key, None) is not None}
    try:
        for key in ("sheet", "answers", "records"):
            name = getattr(args, key, None)
            if name is not None:
                values[key] = _question_cli_json(root, name)
        if getattr(args, "bases", None) is not None:
            values["bases"] = _question_cli_json(root, args.bases)
        if getattr(args, "bases_json", None) is not None:
            values["bases"] = _question_json_parse(args.bases_json)
        if "bases" in values and not isinstance(values["bases"], dict):
            raise ValueError("逐问依据必须是按问号键控的 JSON 对象")
        if getattr(args, "raw_reply_file", None) is not None:
            values["raw_reply"] = (root / args.raw_reply_file).read_bytes().decode("utf-8")
        if getattr(args, "conclusions", None) is not None:
            conclusions = {}
            for entry in args.conclusions:
                number, separator, outcome = entry.partition("=")
                if not separator or number in conclusions:
                    raise ValueError("每个问号须有唯一的 问号=结论")
                conclusions[number] = outcome
            values["conclusions"] = conclusions
        if getattr(args, "result", None) == "provisional":
            values["assumption"] = {key: getattr(args, key) for key in
                                    ("assumption", "basis", "reversibility", "validation", "rollback")}
        if action == "list":
            values["wait_minutes"] = _question_wait_minutes(plan_path)
    except (OSError, ValueError) as exc:
        code, result = 2, refused(str(exc), cause_key="question_input_invalid",
                                  remedy="核对输入原件与项目配置后重试。")
    else:
        code, result = question_batch(root, action, **values)
    print(json.dumps(result, ensure_ascii=False))
    return code


def register_task_review(subparsers):
    questions = subparsers.add_parser("question-batch", help="Check and record questions for the user")
    _register_question_actions(questions)

    # task-priority-analysis (FIX-226 / AUDIT-141 / DEC-134)
    tpa_p = subparsers.add_parser(
        "task-priority-analysis",
        help="Parse plan-tracker dependencies, build DAG, recommend next task (FIX-226)",
    )
    tpa_p.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when the dependency graph contains a cycle (default: "
             "exit 0 + WARNING banner; FIX-237.3 cycle tolerance)",
    )
    tpa_p.add_argument(
        "--evidence-task",
        dest="evidence_task",
        metavar="TASK_ID",
        help="Machine-write a RECO-{TASK_ID} recommendation-snapshot row to "
             "the evidence log (M7.4 step 6 completion evidence; FIX-262 / "
             "REQ-108). Fail-closed (exit 2, no write) on a malformed id.",
    )
    tpa_p.add_argument(
        "--force",
        action="store_true",
        help="Bypass the same-session duplicate-run suppression (FEAT-012 "
             "G5): re-run the full analysis even when a cached same-day run "
             "over an unchanged plan-tracker matches, and re-append the "
             "RECO row even when one is already recorded today.",
    )

    # review-record (FIX-236.1 / ADR-017 §3.4 Wiring A — the single
    # machine-written review-conclusion persistence path; FEAT-094 extends
    # it into the five-step review trust transaction: report-hash pin +
    # immutable snapshot binding + CONFLICT refusal + R2 obligation
    # auto-registration in the authority ledger + supervisor ABORTED /
    # UNKNOWN terminal states)
    rr_p = subparsers.add_parser(
        "review-record",
        help="Machine-write one review conclusion + wire it to the loop engine (FIX-236)",
    )
    rr_p.add_argument("--task", required=True,
                      help="Reviewed task id (PREFIX-NNN, e.g. FIX-236)")
    rr_p.add_argument("--round", type=review_round_arg, default=0,
                      help="Review round number (e.g. 3 = R3; default 0 = R0). "
                           "Advance for a genuine re-review after rework.")
    rr_p.add_argument("--result", required=True,
                      choices=["APPROVED", "APPROVED_WITH_NOTES",
                               "NEEDS_CHANGE", "BLOCKED",
                               "ABORTED", "UNKNOWN"],
                      help="Review conclusion (ABORTED/UNKNOWN = supervisor-"
                           "recorded agent-death terminal states, FEAT-094 — "
                           "no revisit, no obligation discharge)")
    rr_p.add_argument("--report", required=True,
                      help="Path to the reviewer's full report (MUST be "
                            "readable — its bytes are sha256-pinned into "
                            "the record, FEAT-094). For a gate approval, state the current verdict "
                            "on its own line outside examples. Use Conclusion, 结论, 审查结论, "
                            "裁决, or 审查裁决 followed by : or ： and the verdict "
                            "(for example Conclusion: APPROVED or 审查结论：APPROVED). "
                            "A standalone bold verdict such as **APPROVED** also works. "
                            "Reference earlier rounds by their report paths.")
    rr_p.add_argument("--reviewer", default=None,
                      help="Reviewer/agent name")
    rr_p.add_argument("--record-only", action="store_true", help="Archive an independent review without a gate decision")
    rr_p.add_argument("--awaiting-user", action="store_true",
                      help="With BLOCKED, wait for a user decision and keep the matching recheck obligation open")
    rr_p.add_argument("--force", action="store_true",
                      help="Overwrite an existing record, with the previous "
                           "record backed up beside it. A record that names a "
                           "reviewer is overwritten only with its own "
                           "--reviewer (--record-only --force --reviewer "
                           "<同一角色>); a record without a reviewer name is "
                           "overwritten without it. Effective only for "
                           "--record-only registrations (no --unit/--gate); "
                           "it cannot overwrite a gate review — register a "
                           "new review round instead: review-record --task <T> "
                           "--round <n+1> --result <结论> --report <path> "
                           "--reviewer <同一角色> --unit <id> --gate <Gx> "
                           "--bind-file <path>")
    rr_p.add_argument("--unit", default=None,
                      help="Flow-unit id (wiring; optional — else registry mapping)")
    rr_p.add_argument("--gate", default=None,
                      help="Gate id G1..G11 (wiring; optional — else registry mapping)")
    rr_p.add_argument("--scope", default=None, choices=["full", "delta"],
                      help="Review injection scope (FEAT-091/FEAT-153): 'delta' "
                           "= revisit reviews the fix diff + prev-round report "
                           "+ acceptance criteria (M7.4 T1 R2 injection face); "
                           "when omitted, round >= 2 defaults to 'delta' and "
                           "round 0/1 to 'full' (explicit full overrides)")
    rr_p.add_argument("--delta-base", default=None,
                      help="Delta anchor for --scope delta (FEAT-091): "
                           "prev-round review report path or diff anchor")
    rr_p.add_argument("--bind-tree", help="Full Git tree OID declared in the signed review report")
    rr_p.add_argument("--bind-file", action="append", default=None,
                      metavar="PATH",
                      help="FEAT-094: pin one reviewed repo file with a "
                           "git hash-object blob hash (repeatable; "
                           "untracked-safe immutable binding)")
    rr_p.add_argument("--abort-reason", default=None,
                      help="FEAT-094: supervisor's reason for an ABORTED / "
                           "UNKNOWN terminal record (agent death)")

    # review-pins (FIX-715 — read-only inventory / create-only protection
    # refs for review snapshot-tree pins; TOOL-059)
    rp_p = subparsers.add_parser(
        "review-pins",
        help="Inspect or protect pinned review snapshot trees (FIX-715)",
    )
    rp_mode = rp_p.add_mutually_exclusive_group(required=True)
    rp_mode.add_argument("--status", action="store_true",
                         help="Read-only inventory of review snapshot-tree pins")
    rp_mode.add_argument("--protect", action="store_true",
                         help="Create missing create-only protection refs for present tree pins")
    rp_p.add_argument("--format", choices=["json", "text"], default="json",
                      help="Output format (default json)")

    # next-candidates (FIX-236.3 / ADR-017 §3.4, P3-5 — read end of the
    # loop_exit → next-unit recommendation bridge)
    nc_p = subparsers.add_parser(
        "next-candidates",
        help="Read the loop_exit → next-unit recommendation snapshot (FIX-236)",
    )
    nc_p.add_argument("--top-n", type=int, default=3,
                      help="Number of candidates (default 3)")
    nc_p.add_argument("--refresh", action="store_true",
                      help="Recompute from plan-tracker + loop event log")
    nc_p.add_argument("--write", action="store_true",
                      help="Persist the recomputed snapshot")
    nc_p.add_argument("--goal", help="Read current recommendations for a bound goal without writing")


def register_change_requests(subparsers):
    # change-triage (FIX-237.4 / ADR-017 §4.4 — mandatory change-control
    # triage for product-code task intake; fail-closed: no record → the task
    # MUST NOT be created)
    ctri_p = subparsers.add_parser(
        "change-triage",
        help="Run the mandatory 5-step triage (dependency/priority/conflict/"
             "version/side-effect) for a new product-code task (FIX-237/FIX-271)",
    )
    ctri_p.add_argument("--task", default=None,
                        help="New task id (PREFIX-NNN, e.g. FIX-241); "
                             "required for intake, optional when --withdraw names the task")
    ctri_p.add_argument("--withdraw", nargs="?", const="", default=None, metavar="TASK",
                        help="Withdraw an existing triage record: move the original "
                             "unchanged into event material, append a withdrawal event, "
                             "and remove its mistakenly created loop unit")
    ctri_p.add_argument("--title", default="",
                        help="One-line task title")
    ctri_p.add_argument("--tier", choices=("setup", "inner", "middle", "outer"), default="inner")
    ctri_p.add_argument("--gate")
    ctri_p.add_argument("--parent")
    ctri_p.add_argument("--priority", default=None,
                        choices=["P0", "P1", "P2", "P3"],
                        help="Proposed priority (determined with in-flight + "
                             "version-chain context)")
    # FEAT-080 / ADR-021 §2.2.1 写路径窗口关闭 (DEC-290(5)): the B2-era
    # conservative machine-signal default could not be passed through the
    # locked CLI; the intake entry validates presence and exits 2 — a missing
    # flag is refused and the library-level default path stays unreachable
    # from this CLI (user-named additionally requires --demand-basis and
    # defaults to P1 per DEC-286(7), library-side enforcement).
    ctri_p.add_argument("--demand-source", dest="demand_source",
                        choices=["user-named", "active-defect", "machine-signal"],
                        help="Demand provenance (ADR-021 §2.2.1 three-value "
                             "enum; REQUIRED for intake — the intake window "
                             "default is closed, FEAT-080)")
    ctri_p.add_argument("--demand-basis", default="", dest="demand_basis",
                        help="Traceability basis REQUIRED for user-named "
                             "(user quote / DEC ref / session-record anchor; "
                             "BC-4 防 出身洗白)")
    ctri_p.add_argument("--prior-art", action="append", metavar="REF",
                        help="Precedent or external source. Repeat for each reference or "
                             "separate with commas/semicolons. Required for FEAT, DESIGN, "
                             "RESEARCH and AUDIT.")
    ctri_p.add_argument("--version", default="未规划版本",
                        help="Target version (semver X.Y.Z or 未规划版本)")
    ctri_p.add_argument("--depends-on", default="",
                        help="Comma-separated prerequisite references (e.g. --depends-on FIX-123). An exact unit ID takes priority. "
                             "Otherwise an exact task ID binds all of its current units. Every bound unit must complete. "
                             "If a task shares a unit ID, list individual unit IDs to wait for the other units. "
                             "Replaying an intake keeps its original members. Tasks without a unit and unknown task IDs are refused. "
                             "Non-task references such as RISK-/DEC- are listed as hints. Other text is checked for task IDs; "
                             "unmatched or partial entries are reported as hints.")
    from cli_diagnostics import FILES_ARGUMENT_HELP
    ctri_p.add_argument("--files", default=None, help=FILES_ARGUMENT_HELP)
    ctri_p.add_argument("--reason", default="",
                        help="Triage rationale (priority determination)")
    ctri_p.add_argument("--acceptance", default="",
                        help="Acceptance criteria copied verbatim into triage and execution packets. R5 "
                             "banned real-env wording (真实安装/真实环境) "
                             "auto-attaches the R1 review condition "
                             "(FIX-271 / AUDIT-146)")
    ctri_p.add_argument("--authority", default="",
                        help="FIX-679: project-designated person authorized to revise the root acceptance "
                             "(optional; blank or missing records the string 未指定 — "
                             "授权人可未指定；未指定时不能改验收标准。"
                             + _TECHNICAL_LINKAGE_REMEDY + ")")
    ctri_p.add_argument("--side-effects", default="",
                        help="Side-effect declaration (surface + blast "
                             "radius) for outside-repo effects (installer "
                             "runs / profile writes / network publishing) — "
                             "R2 fifth step: undeclared detectable side "
                             "effects record a WARN issue")

    # demand-source-revise (FEAT-080 / ADR-021 §2.2.1 F-P1-3 — the revision
    # channel's B3 CLI regularization; the window-era Coordinator library
    # API becomes a first-class face)
    dsr_p = subparsers.add_parser(
        "demand-source-revise",
        help="Append one demand_source revision event (append-only jsonl "
             "+ evidence row; the triage record stays immutable — "
             "ADR-021 §2.2.1 / FEAT-080)",
    )
    dsr_p.add_argument("--task", required=True,
                       help="Task id (PREFIX-NNN) — MUST already have a "
                            "triage record")
    dsr_p.add_argument("--to", required=True,
                       choices=["user-named", "active-defect", "machine-signal"],
                       help="Target demand_source (three-value enum)")
    dsr_p.add_argument("--basis", required=True,
                       help="Traceability basis (REQUIRED non-empty — the "
                            "revision re-asserts the provenance claim, same "
                            "obligation as the initial labeling, BC-4)")
    dsr_p.add_argument("--basis-kind", default="session-record",
                       dest="basis_kind",
                       choices=["user-quote", "dec-ref", "session-record"],
                       help="Basis kind (default session-record)")
    dsr_p.add_argument("--authorized-by", default="", dest="authorized_by",
                       help="Actor annotation (e.g. Coordinator)")


def register_governance_tools(subparsers):
    import bootstrap_aggregate
    import context_burden
    import dispatch_check
    import governance_cost
    import governance_progress
    import governance_search
    import governance_card
    import handoff_export
    import closeout_cleanup

    # governance-cost-report (FEAT-032 / AUDIT-154 slice A-1 — governance
    # cost observability: TTFA, time-to-substantive-work, token breakdown,
    # tool duration distribution; read-only scan of session traces; args
    # and handler live in governance_cost.py — the engine only wires
    # dispatch, ArchGuard R4 print budget untouched)
    gcr_p = subparsers.add_parser(
        "governance-cost-report",
        help="Governance cost observability report (FEAT-032): TTFA, "
             "time-to-substantive-work, governance token breakdown, tool "
             "duration distribution (read-only scan; --format json|text)",
    )
    governance_cost.add_arguments(gcr_p)

    # governance-bootstrap (FEAT-033 / AUDIT-154 slice A-2 — read-only
    # bootstrap aggregate: resolve envelope + lean status projection +
    # v1-deferred health face + task-priority light candidates in ONE
    # output, ≤2K token projection; args and handler live in
    # bootstrap_aggregate.py — the engine only wires dispatch, ArchGuard
    # R4 print budget untouched)
    gb_p = subparsers.add_parser(
        "governance-bootstrap",
        help="Read-only bootstrap aggregate (FEAT-033): resolve envelope + "
             "status projection + deferred health face + light candidates "
             "in one output (--budget-ms/--format/--profile)",
    )
    bootstrap_aggregate.add_arguments(gb_p)

    # governance-progress (FEAT-147 / 0.104.0 D4 — read-only progress surface:
    # goal / completed / in_progress / pending / next in one screen; zero
    # writes, JSON ≤8KB, text ≤40 lines, budget fail-safe; args and handler
    # live in governance_progress.py — the engine only wires dispatch)
    gp_p = subparsers.add_parser(
        "governance-progress",
        help="Read-only progress surface (FEAT-147): goal, completed, "
             "in-progress, pending and next in one screen (--unit/--format/"
             "--budget-ms; zero writes; reports index status)",
    )
    governance_progress.add_arguments(gp_p)

    # governance-search (FEAT-145 / 0.104.0 D2 — index-backed search entry:
    # read-only by default via D1 query_index, relation trace + supplementary
    # ranking in the wrapper, 4096 B JSON/text budget, --refresh explicit
    # write authorization; args and handler live in governance_search.py —
    # the engine only wires dispatch)
    gs_p = subparsers.add_parser(
        "governance-search",
        help="Read-only search over governance records (FEAT-145): D1 index "
             "query with source fallback, relation trace, JSON/text budget; "
             "--refresh is an explicit write opt-in (--limit/--format/"
             "--governance-dir/--index/--budget-ms/--refresh)",
    )
    governance_search.add_arguments(gs_p)

    # governance-card (FEAT-152 / 0.105.0 D6 — scenario-card lookup: which
    # ≤2,000-token card(s) a scenario needs, returned as pointers within the
    # 4096 B budget; read-only over the generated core/cards/index.json; args
    # and handler live in governance_card.py — the engine only wires dispatch)
    gc_p = subparsers.add_parser(
        "governance-card",
        help="Read-only scenario-card lookup (FEAT-152): section/tool id or "
             "terms -> card pointers (id, title, path, tokens) within a 4096 B "
             "JSON/text budget; read only the needed card(s) (--limit/--format/--root)",
    )
    governance_card.add_arguments(gc_p)

    # context-burden (FEAT-153 / 0.105.0 D7 — context-burden machine signal:
    # light/medium/heavy from D0-collected fields only; missing fields disclosed
    # and excluded; read-only; args and handler live in context_burden.py)
    cb_p = subparsers.add_parser(
        "context-burden",
        help="Context-burden machine signal (FEAT-153): light/medium/heavy "
             "from D0-collected cost-report fields, closed transactions and "
             "tool-return bytes; missing fields disclosed, never estimated "
             "(--cost-report/--action-cost/--sessions-root/--format)",
    )
    context_burden.add_arguments(cb_p)

    # dispatch check (FEAT-153 / 0.105.0 D7 — pre-dispatch work-order type and
    # gate sign-off role check against core/dispatch-policy.json + the single
    # loop-engineering-registry reviewer_gates table; refusal exits 2)
    dis_p = subparsers.add_parser(
        "dispatch",
        help="Pre-dispatch checks (FEAT-153): dispatch check verifies "
             "work-order type, gate sign-off role and minimal injection "
             "surface before a subagent is spawned",
    )
    dis_actions = dis_p.add_subparsers(dest="dispatch_action", required=True)
    dis_check_p = dis_actions.add_parser(
        "check",
        help="Check work-order type and gate signing role before dispatch",
    )
    dispatch_check.add_arguments(dis_check_p)

    # handoff-export (FEAT-155 / 0.105.0 D13 — read-only handoff export
    # package: active units, root contracts, pending decisions, recent
    # decisions and checksum list; --verify validates package references
    # read-only; --output writes to a caller-named path outside .governance/;
    # default stdout with zero writes; args and handler live in handoff_export)
    he_p = subparsers.add_parser(
        "handoff-export",
        help="Read-only handoff export package (FEAT-155): active units, "
             "root contracts, pending decisions, recent decisions and the "
             "checksum list; --verify validates package references read-only; "
             "default stdout, zero writes to .governance/ (--output/--verify/"
             "--recent-decisions/--format)",
    )
    handoff_export.add_arguments(he_p)

    # closeout-cleanup (FEAT-154 / 0.105.0 D8 — governance closeout cleanup:
    # default zero-write dry-run plan; --apply deletes only registered
    # current-round temp paths and confirmed-merged round branch refs, never
    # hard exclusions / unknown-source discovery files; args and handler live
    # in closeout_cleanup.py)
    cc_p = subparsers.add_parser(
        "closeout-cleanup",
        help="Closeout cleanup (FEAT-154): default dry-run; --apply removes "
             "only registered current-round temp paths and confirmed-merged "
             "round branch refs, never hard exclusions; writes cleanup "
             "receipt (--register/--apply/--receipt/--version/--since/"
             "--check-pr/--format)",
    )
    closeout_cleanup.add_arguments(cc_p)


def register_write_guard(subparsers):
    # governance-write-guard (FEAT-011 / G3 extension — structural write
    # guard over the Coordinator's DIRECT .governance writes; check-only)
    # FEAT-064: + family-posture management modes (--activate-block /
    # --deactivate-block / --show-posture) and the recovery break-glass
    # channel (--break-grant / --break-clear / --break-show); the default
    # no-flag invocation stays the check run.
    wgp = subparsers.add_parser(
        "governance-write-guard",
        help="Check .governance structural integrity after a Coordinator "
             "direct write (plan-tracker task rows / evidence-log machine "
             "rows / agent-locks / execution-packets — FEAT-011 G3 "
             "extension; check-only, zero writes) — plus FEAT-064 family "
             "posture management (--activate-block/--deactivate-block/"
             "--show-posture) and the break-glass channel (--break-grant/"
             "--break-clear/--break-show)",
    )
    wgp_action = wgp.add_mutually_exclusive_group()
    wgp_action.add_argument(
        "--activate-block", metavar="FAMILIES", default=None,
        help="FEAT-064: activate BLOCK posture for comma-listed managed "
             "families (evidence, review, decision, task_status, "
             "ops_ledger) — requires --reason/--authorized-by; writes the "
             "guard-owned posture config (.write-guard-posture.json); the "
             "REAL flip moment is the Coordinator's decision",
    )
    wgp_action.add_argument(
        "--deactivate-block", metavar="FAMILIES", default=None,
        help="FEAT-064: the audited B-12 flag rollback — set comma-listed "
             "families back to WARN (requires --reason/--authorized-by; "
             "recorded in the posture config history)",
    )
    wgp_action.add_argument(
        "--show-posture", action="store_true",
        help="FEAT-064: show the declared per-family ruling, the active "
             "postures and the break-glass state (read-only)",
    )
    wgp_action.add_argument(
        "--break-grant", action="store_true",
        help="FEAT-064: open the recovery break-glass window (限定留痕: "
             "--reason/--authorized-by required; scope --families, "
             "validity --ttl-hours, use count --max-uses; one use event "
             "per guard CLI run — 不可静默)",
    )
    wgp_action.add_argument(
        "--break-clear", action="store_true",
        help="FEAT-064: clear the active break-glass window (grant moves "
             "to break_glass_history; --authorized-by/--reason audited)",
    )
    wgp_action.add_argument(
        "--break-show", action="store_true",
        help="FEAT-064: show the active break-glass window and history "
             "(read-only)",
    )
    wgp.add_argument(
        "--families", default="",
        help="break-glass scope: comma-listed managed families (default: "
             "* = every BLOCK-active family)",
    )
    wgp.add_argument("--reason", default="",
                     help="why (posture change / break-glass audit)")
    wgp.add_argument("--authorized-by", dest="authorized_by", default="",
                     help="who authorized (posture change / break-glass "
                          "audit)")
    wgp.add_argument("--ttl-hours", type=float, default=None,
                     help="break-glass validity in hours "
                          "(default 24)")
    wgp.add_argument("--max-uses", type=int, default=None,
                     help="break-glass use-count limit (default 3)")
    wgp.add_argument(
        "--session-id", dest="session_id", default=None,
        help="FEAT-064 R3 wiring: explicit session identity for the "
             "violation state machine's same-session escalation rule "
             "(overrides GOVERNANCE_SESSION_ID)",
    )

    # write-guard-bootstrap (FIX-383 — 0.88.0 阶段 B2 发版管线自举): the
    # release chain's checker-state convergence face (guard-owned
    # artifacts only) + read-only world check (the closure-chain
    # bootstrap step's effect probe / release-window preflight audit)
    wbp = subparsers.add_parser(
        "write-guard-bootstrap",
        help="Release-window bootstrap for the write-guard's own state "
             "artifacts (FIX-383): converge mode re-generates/advances "
             "the reconciliation baseline, resumes a pending FEAT-060 "
             "consumption transaction and re-judges the world; "
             "--check-only is the read-only probe/audit face",
    )
    wbp.add_argument(
        "--check-only", action="store_true",
        help="Read-only world judgment (zero writes, zero window "
             "consumption) — the release-window preflight/audit face "
             "and the closure-chain bootstrap step's effect probe",
    )

    # agent-locks-acquire (FEAT-013 / RISK-046 — machine dispatch-lock
    # acquisition: pre-write path existence validation + expected-new
    # pre-created-file exemption + same-day change-triage files
    # cross-check; hand-writing agent-locks.json is forbidden)
    ala_p = subparsers.add_parser(
        "agent-locks-acquire",
        help="Acquire dispatch locks with write-time validation: path "
             "existence + expected-new exemption + change-triage files "
             "cross-check (FEAT-013 / RISK-046)",
    )
    ala_p.add_argument("--task", required=True,
                       help="Dispatch task id (PREFIX-NNN)")
    from cli_diagnostics import FILES_ARGUMENT_HELP
    ala_p.add_argument("--files", required=True, help=FILES_ARGUMENT_HELP)
    ala_p.add_argument("--expected-new", default="",
                       help="Comma-separated subset of --files the task "
                            "will create (not on disk yet) — the "
                            "pre-created-file exemption, persisted as "
                            "expected_new: true on those entries")
    ala_p.add_argument("--role", default="Developer",
                       help="Agent role for the active_tasks entry")
    ala_p.add_argument("--session", default="",
                       help="Coordinator session id")
    ala_p.add_argument("--description", default="",
                       help="One-line dispatch description")
    ala_p.add_argument("--ttl", type=int, default=14400,
                       help="Lock TTL in seconds (default 14400 = 4h)")
    ala_p.add_argument("--ttl-reason", default="",
                       help="Why this lock is held (recorded per entry)")


def register_ledger_writers(subparsers):
    import baseline_metadata
    import governance_store
    import pin_ledger
    import premise_tracker
    import task_row_update

    # task-row-update (FEAT-055 / 0.86.0 batch 2.0 — governed task-row
    # state-flip writer, FEAT-051): args and handler live in
    # task_row_update.py — the engine only wires dispatch, ArchGuard R4
    # print budget untouched)
    tru_p = subparsers.add_parser(
        "task-row-update",
        help="Governed single write path for plan-tracker task-row state "
             "flips (FEAT-051): state CAS + short-term lock + operation "
             "receipts; --inspect is the read-only observation surface",
    )
    task_row_update.add_arguments(tru_p)
    trc_p = subparsers.add_parser(
        "task-row-create", help="Add one governed row to the active task table")
    task_row_update.add_create_arguments(trc_p)

    # governance_store writer family (FEAT-055 / 0.86.0 batch 2.0 —
    # FEAT-046): locks-extend / locks-amend / locks-release (FIX-370) /
    # evidence-append / decision-append; args and handlers live in
    # governance_store.py — the
    # engine only wires dispatch, ArchGuard R4 print budget untouched)
    lse_p = subparsers.add_parser(
        "locks-extend",
        help="Extend dispatch file-lock TTLs (FEAT-046 governed writer; "
             "operation_id idempotent, structured JSON result)",
    )
    governance_store.add_locks_extend_arguments(lse_p)
    lsa_p = subparsers.add_parser(
        "locks-amend",
        help="Amend a dispatch lock: add files / retune TTL (FEAT-046 "
             "governed writer; operation_id idempotent)",
    )
    governance_store.add_locks_amend_arguments(lsa_p)
    lsr_p = subparsers.add_parser(
        "locks-release",
        help="Release a dispatch task's locks: the active_tasks entry and "
             "all its file_locks entries, one atomic governed write "
             "(FIX-370; operation_id idempotent; fail-closed on a lockless "
             "task)",
    )
    governance_store.add_locks_release_arguments(lsr_p)
    eva_p = subparsers.add_parser(
        "evidence-append",
        help="Append one machine-written EVD row (FEAT-046 governed "
             "writer; five typed refs machine-checked, effect-based "
             "idempotency, --dry-run preview)",
    )
    governance_store.add_evidence_append_arguments(eva_p)
    dea_p = subparsers.add_parser(
        "decision-append",
        help="Append one machine-written DEC row (FEAT-046 governed "
             "writer; effect-based idempotency, --dry-run preview)",
    )
    governance_store.add_decision_append_arguments(dea_p)

    # FIX-462: pins ledger machine writer (register / re-anchor over
    # checks/version.py STATIC_PIN_EXEMPTIONS) — args and handlers live in
    # pin_ledger.py, engine wires dispatch only (ArchGuard R4 print budget
    # untouched; exit 0 ok / 2 refusal / 3 retryable).
    pins_p = subparsers.add_parser(
        "pins",
        help="Machine writer for the STATIC_PIN_EXEMPTIONS ledger (FIX-462): "
             "pins register / pins re-anchor — AST-anchored validated edits "
             "with provenance comments; effect-idempotent, --dry-run preview",
    )
    pin_ledger.add_arguments(pins_p)

    # FIX-463: decision-premise invalidator (count / review / status over
    # .governance/premise-events.jsonl, DEC-368② class) — args and handlers
    # live in premise_tracker.py, engine wires dispatch only (ArchGuard R4
    # print budget untouched; exit 0 ok / 2 refusal / 3 retryable).
    premise_p = subparsers.add_parser(
        "premise",
        help="Decision-premise invalidator (FIX-463): premise count / "
             "premise review / premise status — replayable event ledger; "
             "a collapsed premise strips the decision's ranking authority",
    )
    premise_tracker.add_arguments(premise_p)

    # baseline_metadata commands (FEAT-055 / 0.86.0 batch 2.0 — FEAT-047):
    # baseline-register / baseline-evaluate; args and handlers live in
    # baseline_metadata.py — the engine only wires dispatch, ArchGuard R4
    # print budget untouched; exit 0/1/2 are gate verdicts, 3 is a
    # command error)
    blr_p = subparsers.add_parser(
        "baseline-register",
        help="Register one numeric-gate baseline with seven provenance "
             "elements (FEAT-047; --dry-run previews without writing)",
    )
    baseline_metadata.add_register_arguments(blr_p)
    ble_p = subparsers.add_parser(
        "baseline-evaluate",
        help="Evaluate an observation against the registered baseline "
             "(FEAT-047; exit 0 pass / 1 fail / 2 not_evaluable)",
    )
    baseline_metadata.add_evaluate_arguments(ble_p)


def register_authority_and_isolation(subparsers):
    import authority_ledger
    import enforcement
    import execution_isolation
    import goal_bridge

    # authority-ledger (FEAT-093 / 0.98.0 — the authority ledger for
    # governance core state): args and handler live in
    # authority_ledger.py — the engine only wires dispatch (the
    # governance_cost pattern); the migrate/rebuild faces carry the
    # identity contract + zero-loss counts proof.
    al_p = subparsers.add_parser(
        "authority-ledger",
        help="FEAT-093 authority ledger: task identity contract (same-id "
             "different-semantics writes REFUSED + audited) + append-only "
             "event log + rebuildable plan-tracker projection (dry-run "
             "first)",
    )
    authority_ledger.add_arguments(al_p)

    # FEAT-096 (0.98.0 — execution isolation conservative surface): args
    # and handlers live in execution_isolation.py — the engine only wires
    # dispatch (the governance_cost pattern; ArchGuard R4 print budget
    # untouched). Exit 0 ok / 2 refusal (fail-closed; judge's
    # allowed=false also exits 2).
    isw_p = subparsers.add_parser(
        "isolation-write",
        help="FEAT-096 exclusive write slot per file domain (--action "
             "begin/end/judge): shared-file write concurrency limit — a "
             "second writer on the same domain is refused with holder + "
             "expected release",
    )
    execution_isolation.add_write_arguments(isw_p)
    iss_p = subparsers.add_parser(
        "isolation-snapshot",
        help="FEAT-096 read-only review snapshot (--action create/release): "
             "domains under review refuse writes (被审/在写互斥); snapshot "
             "files + sha256 manifest are chmod read-only",
    )
    execution_isolation.add_snapshot_arguments(iss_p)
    isl_p = subparsers.add_parser(
        "isolation-lease-reclaim",
        help="FEAT-096 reclaim expired agent-locks leases with "
             "loss-of-authority verification (expired writer's residual "
             "write slot revoked; old-format lock files stay readable)",
    )
    execution_isolation.add_lease_reclaim_arguments(isl_p)
    ist_p = subparsers.add_parser(
        "isolation-status",
        help="FEAT-096 machine-readable isolation world: writers / lease "
             "expiries / reviews / waiters / reclaim log (--text for "
             "grep anchors)",
    )
    execution_isolation.add_status_arguments(ist_p)
    isc_p = subparsers.add_parser(
        "isolation-capability",
        help="FEAT-096 capability disclosure — references the FEAT-095 "
             "harness-enforcement research report; NO host-level "
             "isolation claim (U1 unverified)",
    )
    execution_isolation.add_capability_arguments(isc_p)

    # FEAT-097 (0.98.0 — goal↔budget bridge): args and handler live in
    # goal_bridge.py — the engine only wires dispatch (governance_cost
    # pattern; ArchGuard R4 print budget untouched). Exit 0 ok /
    # 2 refusal (blocked/scope-ruling gate; judge's any_danger also 2).
    gbr_p = subparsers.add_parser(
        "goal-bridge",
        help="FEAT-097 goal and budget bridge (--action record/checkpoint/"
             "ruling/status/judge/thresholds/mapping): state mapping + "
             "danger-zone collection + checkpoint artifacts + resume "
             "authorization (blocked 后禁未授权续跑)",
    )
    goal_bridge.add_goal_bridge_arguments(gbr_p)

    # FEAT-095 (0.98.0 — action-level enforcement): args and handler
    # live in enforcement.py — the engine only wires dispatch (same
    # pattern).  Exit 0 allow / 2 hard block (incl. fail-closed) /
    # 3 throttle (review-debt budget) / 4 stale notice (non-blocking);
    # GOVERNANCE_ENFORCEMENT=off = zero-drift advisory baseline.
    enf_p = subparsers.add_parser(
        "enforcement-check",
        help="FEAT-095 action-level enforcement (--facts JSON / "
             "--print-strategy): six boundaries × three layers — "
             "hard block exit 2 / throttle exit 3 / stale notice "
             "exit 4 / allow exit 0 (protocol+CLI face, no host-level "
             "interception claim)",
    )
    enforcement.add_enforcement_check_arguments(enf_p)
