"""Select active plan rows and evaluate the evidence of goal and user impact."""
import re


# FIX-669 (REL-113 B4): the SINGLE definition of the product-path vocabulary.
# checks/review_domain.py, checks/evidence_domain.py and
# workflow_context_bindings.py import this object; no consumer keeps a copy.
PRODUCT_CODE_PATTERNS = [
    "skills/", "agents/", "infra/", "commands/",
    "adapters/", ".claude-plugin/", ".codex-plugin/", ".agents/",
    "project/",
]


def parse_impact_analysis_entries(*, parse_impact_analysis_entries_with_exemptions):
    """Parse evidence-log entries that must carry goal/user impact guardrails.

    This includes explicit type=影响分析 rows and hot plan product-code delivery
    evidence rows. FIX-073: product-code evidence with no standalone impact
    analysis must not make Check 16/17 silently pass with 0 entries.

    FIX-371/DEC-227 路线 b: EVD rows whose task row is terminal-complete in
    the hot tracker (historical hand-written-era ✅ rows; writer-committed
    rows since FIX-390) are exempt from the entry set.
    Backward-compatible wrapper — returns only the non-exempt entries; use
    parse_impact_analysis_entries_with_exemptions() for the disclosure ledger.

    Returns list of dicts: {evd_id, task_id, description, file_location, raw_line}
    """
    entries, _ = parse_impact_analysis_entries_with_exemptions()
    return entries


def parse_impact_analysis_entries_with_exemptions(*, evidence_path, current_release_task_ids,
                                                  hot_status_completion_state,
                                                  plan_hot_tracker_task_statuses, split_governance_table_row,
                                                  expand_task_ids, requires_impact_evidence):
    """parse_impact_analysis_entries + historical-exemption ledger (FIX-371).

    DEC-227 路线 b: an EVD row whose task row is terminal-complete in the hot
    tracker (historical hand-written-era data) is exempt from the Check 16/17
    entry set; every exemption is disclosed in the returned ledger — never
    silent. Rows whose task is active/new or whose terminal status is
    unprovable keep zero exemption (fail-closed).

    FIX-390 (DEC-241 消解): terminal-complete is the three-state structured
    read :func:`_hot_status_completion_state` — writer-committed terminal
    cells (ops anchor, FIX-393 identity) join the legacy ✅ prefix; unknown
    tokens are never guessed. The ✅ face of the ledger is unchanged
    (S_new ⊇ S_old); the expansion is exactly the writer-committed rows and
    stays fully disclosed.

    Returns (entries, historical_exempted); historical_exempted is a list of
    {evd_id, task_id, status} dicts.
    """
    if not evidence_path.is_file():
        return [], []
    content = evidence_path.read_text(encoding="utf-8")
    entries = []
    historical_exempted = []
    hot_task_statuses = plan_hot_tracker_task_statuses()
    completed_hot_task_ids = {
        task_id
        for task_id, status in hot_task_statuses.items()
        if hot_status_completion_state(status)
    }
    hot_task_ids = current_release_task_ids() | set(hot_task_statuses)

    governance_dir = evidence_path.parent
    for line in content.split("\n"):
        # FIX-689 §2.1: one row predicate / splitter / task fanout shared
        # with the hook's carrier selection.
        parsed = parse_evidence_row(
            line, split_row=split_governance_table_row,
            expand_task_ids=expand_task_ids, governance_dir=governance_dir)
        if parsed is None:
            continue
        evd_id = parsed["evd_id"]
        task_id = parsed["task_cell"]
        # FIX-368: LIVE evidence-log column layout is
        # parts[3]=type, parts[4]=description, parts[5]=fact basis,
        # parts[6]=file location (10 data cells -> 12 split parts incl. the
        # leading/trailing empties). The pre-fix parts[4]/parts[5] read was a
        # +1 offset that matched 目标对齐/用户影响 against the fact-basis
        # column — the EVD-1118 false-FAIL root cause in Check 16/17.
        evd_type = parsed["evd_type"]
        description = parsed["description"]
        file_location = parsed["file_location"]

        covered_ids = parsed["task_ids"]
        if requires_impact_evidence(task_id, evd_type, file_location, active=bool(covered_ids & hot_task_ids)):
            hot_covered = covered_ids & hot_task_ids
            target_ids = sorted(hot_covered) if hot_covered else [task_id]
            if not target_ids:
                target_ids = [task_id]
            for covered_task_id in target_ids:
                # FIX-371/DEC-227 路线 b: ✅-terminal hot-tracker task -> exempt
                # with ledger disclosure; anything unproven stays guarded.
                if covered_task_id in completed_hot_task_ids:
                    historical_exempted.append({
                        "evd_id": evd_id,
                        "task_id": covered_task_id,
                        "status": hot_task_statuses.get(covered_task_id, ""),
                    })
                    continue
                entry = {
                    "evd_id": evd_id,
                    "task_id": covered_task_id,
                    "description": description,
                    # FIX-390: the DEC-168 machine row-family contract lands
                    # the fact basis in the independent basis column
                    # (parts[5], governance_store._build_evidence_row
                    # --basis channel). Surfaced so the Check 18/18b strict
                    # judgment reads the structured column instead of only
                    # the description narrative.
                    "fact_basis": parsed["fact_basis"],
                    "file_location": file_location,
                    "raw_line": parsed["raw_line"],
                }
                if parsed.get("body_issues"):
                    entry["body_issues"] = parsed["body_issues"]
                entries.append(entry)
    return entries, historical_exempted


def check_goal_alignment(*, parse_impact_analysis_entries_with_exemptions, parse_project_config):
    """SYSGAP-023: Check that all impact analysis entries have goal alignment.

    Checks:
    1. plan-tracker has 项目目标 field (WARN if missing)
    2. Each 影响分析 entry has 目标对齐: field with >= 30 chars (FAIL if missing/short)
    3. Identical goal alignment text across different EVD rows
       (WARN — template reuse; FIX-349 ③: entries fanned out of ONE EVD row
       share a single description by construction and are never compared)

    Returns dict with 'has_project_goal', 'entries', 'duplicates', 'pass' and
    'historical_exempted' (FIX-371 ledger: terminal-complete hot-tracker rows
    exempted from the entry set — ✅ prefix, and writer-committed cells since
    FIX-390; disclosed, never silent).
    """
    result = {
        "has_project_goal": False,
        "project_goal": "",
        "entries": [],
        "duplicates": [],
        "historical_exempted": [],
        "pass": True,
    }

    # 1. Check project goal in plan-tracker
    config = parse_project_config()
    project_goal = config.get("项目目标", "")
    result["project_goal"] = project_goal
    if project_goal:
        result["has_project_goal"] = True

    # 2. Parse impact analysis entries (FIX-371/DEC-227 路线 b: historical
    # ✅-terminal rows exempted with an explicit ledger)
    entries, historical_exempted = parse_impact_analysis_entries_with_exemptions()
    result["historical_exempted"] = historical_exempted
    if not entries:
        return result

    goal_map = {}  # goal_text -> [(evd_id, task_id)]

    # FIX-672 (REL-113 B4): the goal-alignment regex single source lives in
    # governance_store (same object as the writer's Check 16 mirror); the
    # function-level import keeps this engine importable without a cycle.
    from governance_store import GOAL_ALIGNMENT_RE

    for entry in entries:
        desc = entry["description"]
        # Extract 目标对齐: field — captures text until next known field or end
        goal_match = GOAL_ALIGNMENT_RE.search(desc)
        goal_text = goal_match.group(1).strip() if goal_match else ""
        goal_len = len(goal_text)

        has_goal = bool(goal_text)
        status = "PASS"
        if entry.get("body_issues"):
            # D11a fail-closed: missing external body is an explicit FAIL.
            status = "FAIL"
            result["pass"] = False
        elif not has_goal:
            status = "FAIL"
            result["pass"] = False
        elif goal_len < 30:
            status = "FAIL"
            result["pass"] = False
        else:
            # Track for duplicate detection
            if goal_text in goal_map:
                goal_map[goal_text].append((entry["evd_id"], entry["task_id"]))
            else:
                goal_map[goal_text] = [(entry["evd_id"], entry["task_id"])]

        goal_entry = {
            "task_id": entry["task_id"],
            "evd_id": entry["evd_id"],
            "has_goal": has_goal,
            "goal_text": goal_text[:80] + ("..." if goal_len > 80 else ""),
            "goal_len": goal_len,
            "status": status,
        }
        if entry.get("body_issues"):
            goal_entry["body_issues"] = entry["body_issues"]
        result["entries"].append(goal_entry)

    # 3. Check duplicates
    # FIX-349 ③: compare only entries from DIFFERENT evd_id rows. One EVD row
    # fanning out to several tasks (expand_task_ids in
    # parse_impact_analysis_entries) shares a single description by
    # construction, so identical goal text inside one row is structural, not
    # template reuse (live false positive: EVD-507 -> REQ-094<->REQ-095).
    # Cross-EVD comparison — the real template-reuse signal — is unchanged.
    for goal_text, evd_tasks in goal_map.items():
        if len(evd_tasks) >= 2:
            for i in range(len(evd_tasks)):
                for j in range(i + 1, len(evd_tasks)):
                    if evd_tasks[i][0] != evd_tasks[j][0]:
                        result["duplicates"].append(
                            (evd_tasks[i][1], evd_tasks[j][1]))

    return result


USER_VISIBLE_PATTERNS = [
    "CLAUDE.md", "README.md", "CHANGELOG.md",
    "plugin.json", "marketplace.json",
    "commands/", ".claude-plugin/", ".codex-plugin/",
]

_EVIDENCE_NUMBER_RE = re.compile(r"^EVD-(\d+)$")

# FIX-689: guidewords are matched LONGEST FIRST (v4 §2.2).  A value starting
# with one of these words enters the reason channel; every other value is a
# path candidate.  "不需要" must win over "无", "无需" over "无", and "暂无"
# over "暂不"/"没有".
MIGRATION_GUIDE_GUIDEWORDS = (
    "不需要", "不涉及", "暂无", "无需", "暂不", "没有", "无",
)

# Placeholder reasons (v3 §3.2, expanded by the P2 note): a reason whose
# punctuation/bracket/whitespace-normalized form is in this table is WEAK.
MIGRATION_REASON_PLACEHOLDERS = (
    "附说明", "见上", "同上", "同前", "如上", "暂无", "略", "无", "待补",
    "不适用", "TBD", "TODO", "N/A", "理由",
)

# Characters removed before judging reason quality: brackets, whitespace and
# the punctuation set named by the design (v3 §3.2).
_MIGRATION_REASON_STRIP_RE = re.compile(
    r"[，,。.；;：:、！!？?—\-_/\\（）()\[\]【】{}《》〈〉\s]")

_MIGRATION_SUBFIELD_NEXT_RE = re.compile(
    r"(?:[,，;；]\s*)?(?:获得|感知|体验变化|迁移指南)\s*="
    r"|目标对齐[:：]|范围[:：]|依赖[:：]|架构影响[:：]")

# v3 §3.3 / v4 §1.3: full-check rule 6 resolves migration paths against the
# HOST project root (the project whose .governance is being checked).  The
# default label is used by direct callers (the writer's --corrects self-check);
# delivery_check_bindings passes its own label.
_DEFAULT_MIGRATION_ROOT_LABEL = "当前宿主项目根"


def normalize_migration_reason(text):
    """Return the quality-comparison form of a reason text (FIX-689)."""
    return _MIGRATION_REASON_STRIP_RE.sub("", text or "")


# FIX-689 R0 P3-3: the placeholder comparison is case-insensitive, so
# ``n/a``/``tbd``/``todo`` cannot pass as a two-character reason.
_NORMALIZED_PLACEHOLDER_REASONS = frozenset(
    normalize_migration_reason(value).upper()
    for value in MIGRATION_REASON_PLACEHOLDERS)


def migration_reason_quality(text):
    """True when a reason carries at least two meaningful characters.

    The normalized form must not be a placeholder (v3 §3.2).  ``N/A`` and
    ``NA`` normalize to the same token; ASCII case never matters (P3-3).
    """
    normalized = normalize_migration_reason(text)
    return (len(normalized) >= 2
            and normalized.upper() not in _NORMALIZED_PLACEHOLDER_REASONS)


def _migration_guideword(value):
    stripped = (value or "").strip()
    for word in MIGRATION_GUIDE_GUIDEWORDS:
        if stripped.startswith(word):
            return word
    return None


def _matching_bracket_end(text):
    """Index of the bracket closing the first opening bracket, or None.

    Full-width and half-width brackets close each other (v4 §2.1 #4).
    """
    if not text or text[0] not in ("（", "("):
        return None
    depth = 0
    for index, char in enumerate(text):
        if char in ("（", "("):
            depth += 1
        elif char in ("）", ")"):
            depth -= 1
            if depth == 0:
                return index
    return None


def extract_migration_value(passage):
    """Extract the complete ``迁移指南=`` value from a 用户影响 passage.

    FIX-689: the shared parser stops at the first full-width comma, which
    truncated ``不需要（存量账本不迁移、不改写历史事件）``.  Guideword values
    take everything up to the next known sub-field / passage end; a following
    parenthesis is matched by depth (mixed bracket widths included); an
    unclosed parenthesis keeps the rest of the value (v3 §3.1, v4 §2.1).
    Non-guideword values keep the shared parser's value (v4a §3.1).
    """
    if not passage:
        return ""
    match = re.search(r"迁移指南\s*=\s*", passage)
    if match is None:
        return ""
    raw = passage[match.end():]
    stop = _MIGRATION_SUBFIELD_NEXT_RE.search(raw)
    if stop is not None:
        raw = raw[:stop.start()]
    raw = raw.strip()
    guideword = _migration_guideword(raw)
    if guideword:
        after = raw[len(guideword):].lstrip()
        if after.startswith(("（", "(")):
            # Find the opening bracket in the raw slice (it may follow
            # whitespace) and cut at its matching close when one exists.
            open_index = raw.index(after[0])
            close_index = _matching_bracket_end(raw[open_index:])
            if close_index is not None:
                raw = raw[:open_index + close_index + 1]
        value = raw
    else:
        from governance_store import parse_user_impact_subscores
        value = parse_user_impact_subscores(passage).get("迁移指南=", "")
        if not value:
            value = raw
    return value.strip().rstrip("。.，,；;、 ")


def migration_guide_decision(value, *, path_exists, missing_context):
    """Judge one ``迁移指南=`` value (rules 5/6 only).

    ``path_exists`` receives the raw value and returns a boolean.
    ``missing_context`` is a string or a callable returning the complete
    PATH_MISSING message (each caller names its actual lookup locations).

    Returns {channel, guideword, status, code, message, normalized_reason}.
    """
    cleaned = (value or "").strip().rstrip("。.，,；;、 ")
    guideword = _migration_guideword(cleaned)
    if guideword is None:
        if path_exists(cleaned):
            return {"channel": "path", "guideword": None, "status": "PASS",
                    "code": "PATH_OK", "message": "", "normalized_reason": ""}
        message = missing_context(cleaned) if callable(missing_context) \
            else missing_context
        return {"channel": "path", "guideword": None, "status": "BLOCKING",
                "code": "PATH_MISSING", "message": message,
                "normalized_reason": ""}

    after = cleaned[len(guideword):].lstrip()
    if after.startswith(("（", "(")):
        close_index = _matching_bracket_end(after)
        reason = after[1:] if close_index is None else after[1:close_index]
    else:
        reason = after
    reason = re.sub(r"^[，,。.；;：:、！!？?—\-_/\s]+", "", reason).strip()
    normalized = normalize_migration_reason(reason)
    if not normalized:
        return {
            "channel": "reason", "guideword": guideword, "status": "BLOCKING",
            "code": "REASON_BARE",
            "message": ("迁移指南=不需要 必须写明理由；仅写「不需要」不算迁移说明。"
                        "推荐写法：不需要（具体理由）"),
            "normalized_reason": "",
        }
    if not migration_reason_quality(reason):
        return {
            "channel": "reason", "guideword": guideword, "status": "BLOCKING",
            "code": "REASON_WEAK",
            "message": ("迁移指南 的理由不足（去掉括号、空白与标点后至少 2 个字，"
                        "且不能是「附说明」「见上」「同上」「略」「无」「待补」"
                        "「N/A」等占位）。推荐写法：不需要（具体理由）"),
            "normalized_reason": normalized,
        }
    return {"channel": "reason", "guideword": guideword, "status": "PASS",
            "code": "REASON_OK", "message": "",
            "normalized_reason": normalized}


def evaluate_migration_guide(description, *, path_exists, missing_context):
    """Rule 5/6-only verdict for one row's 用户影响 passage (hook surface).

    Rules 1–4 stay full-check-only (v3 §2.4): a row missing a non-migration
    sub-field is not a hook block.
    """
    from governance_store import _USER_IMPACT_PASSAGE_RE, parse_user_impact_subscores

    match = _USER_IMPACT_PASSAGE_RE.search(description or "")
    if match is None or not match.group(1).strip():
        return {"exp_change": "", "migration": "", "channel": None,
                "guideword": None, "status": "PASS", "code": "NO_CARRIER",
                "message": "", "normalized_reason": ""}
    passage = match.group(1)
    exp_change = parse_user_impact_subscores(passage).get("体验变化=", "")
    if not exp_change.startswith("是"):
        return {"exp_change": exp_change, "migration": "", "channel": None,
                "guideword": None, "status": "PASS", "code": "NOT_BREAKING",
                "message": "", "normalized_reason": ""}
    migration = extract_migration_value(passage)
    if not migration:
        # FIX-689 R0 P2-4(a) / v3 §6: a breaking carrier with an EMPTY
        # migration field is a block, not an allow (v2 §3.4 mapped the ABSENT
        # case to the REASON_BARE box).  Letting it pass would also let a
        # later incomplete carrier wash out an earlier block.
        return {"exp_change": exp_change, "migration": "", "channel": None,
                "guideword": None, "status": "BLOCKING", "code": "REASON_BARE",
                "message": ("迁移指南 为空：体验变化=是 时必须写明迁移说明。"
                            "推荐写法：不需要（具体理由）或 项目内相对路径"),
                "normalized_reason": ""}
    decision = migration_guide_decision(
        migration, path_exists=path_exists, missing_context=missing_context)
    decision["exp_change"] = exp_change
    decision["migration"] = migration
    return decision


def parse_evidence_row(line, *, split_row, expand_task_ids, governance_dir=None):
    """Parse one evidence-table row into the shared carrier/entry shape.

    FIX-689 §2.1: ONE row predicate (``| EVD-`` after strip), ONE splitter
    (the same ``_split_governance_table_row`` entries use) and ONE task
    fanout (``expand_task_ids``).  The hook and the full check consume this
    function, so a carrier can never be parsed differently from an entry.

    D11a (FEAT-148): when *governance_dir* is supplied, external-body
    pointers in the description/basis cells are resolved through the shared
    ``evidence_body`` helper; a missing/mismatched body is reported through
    ``body_issues`` (callers surface it explicitly, never silently use the
    inline summary).
    """
    stripped = (line or "").strip()
    if not stripped.startswith("| EVD-"):
        return None
    parts = [part.strip() for part in split_row(stripped)]
    if len(parts) < 8:
        return None
    task_cell = parts[2]
    task_ids = set()
    if task_cell and re.search(r"[A-Z]+-\d+", task_cell):
        task_ids = set(expand_task_ids(task_cell))
    description = parts[4] if len(parts) > 4 else ""
    fact_basis = parts[5] if len(parts) > 5 else ""
    body_issues = []
    if governance_dir is not None:
        import evidence_body
        resolved = evidence_body.resolve_row_fields(
            description, fact_basis, governance_dir)
        description = resolved["description"]
        fact_basis = resolved["fact_basis"]
        body_issues = resolved["issues"]
    parsed = {
        "evd_id": parts[1],
        "task_cell": task_cell,
        "task_ids": task_ids,
        "evd_type": parts[3] if len(parts) > 3 else "",
        "description": description,
        "fact_basis": fact_basis,
        "file_location": parts[6] if len(parts) > 6 else "",
        "raw_line": stripped,
    }
    if body_issues:
        parsed["body_issues"] = body_issues
    return parsed


def _has_user_impact(description):
    from governance_store import _USER_IMPACT_PASSAGE_RE
    match = _USER_IMPACT_PASSAGE_RE.search(description or "")
    return bool(match is not None and match.group(1).strip())


def scan_user_impact_rows(evidence_path, *, task_ids, excluded_pairs=(),
                          split_row=None, expand_task_ids=None):
    """Scan the ledger ONCE for a task's carriers and correction rows.

    FIX-689 R0 P2-4(b): the hook needs both surfaces from one read.
    Correction rows never compete for the latest carrier (v3 §2.2), but the
    hook judges each one intrinsically (v3 §2.1/§2.4/§6); the full check
    resolves their relations in :func:`resolve_evidence_corrections`.

    Returns ``(carriers, correction_rows)``:
      - ``carriers``: ``{task_id: entry-shaped dict}`` — the latest physical
        non-correction row carrying a non-empty 用户影响 passage, per task;
        ``(evd_id, task_id)`` pairs in ``excluded_pairs`` are skipped;
      - ``correction_rows``: parsed rows whose ``fact_basis`` carries a
        format-correct ``corrects=`` marker and whose task cell fans out to
        at least one requested task, in physical order.
    """
    from pathlib import Path
    from checks.evidence_domain import parse_evidence_correction_target

    if split_row is None:
        from plan_task_selection import _split_governance_table_row as split_row
    if expand_task_ids is None:
        from governance_archive_data import expand_task_ids as expand_task_ids

    carriers = {}
    correction_rows = []
    wanted = set(task_ids)
    if not wanted or evidence_path is None:
        return carriers, correction_rows
    path = Path(evidence_path)
    if not path.is_file():
        return carriers, correction_rows
    excluded = {(row.get("evd_id"), row.get("task_id"))
                for row in (excluded_pairs or ())}
    governance_dir = path.parent
    for line in path.read_text(encoding="utf-8").split("\n"):
        parsed = parse_evidence_row(
            line, split_row=split_row, expand_task_ids=expand_task_ids,
            governance_dir=governance_dir)
        if parsed is None:
            continue
        task_hits = parsed["task_ids"] & wanted
        if not task_hits:
            continue
        if parse_evidence_correction_target(parsed["fact_basis"]) is not None:
            correction_rows.append(parsed)
            continue
        if not _has_user_impact(parsed["description"]) and not parsed.get(
                "body_issues"):
            continue
        for task_id in task_hits:
            if (parsed["evd_id"], task_id) in excluded:
                continue
            carrier = {
                "evd_id": parsed["evd_id"],
                "task_id": task_id,
                "description": parsed["description"],
                "fact_basis": parsed["fact_basis"],
                "file_location": parsed["file_location"],
                "raw_line": parsed["raw_line"],
            }
            if parsed.get("body_issues"):
                carrier["body_issues"] = parsed["body_issues"]
            carriers[task_id] = carrier
    return carriers, correction_rows


def latest_user_impact_carriers(evidence_path, *, task_ids, excluded_pairs=(),
                                split_row=None, expand_task_ids=None):
    """Return the latest field-carrying, non-correction row per task.

    v3 §2.2/2.3: the latest physical row wins (append order), correction rows
    never compete, and ``(evd_id, task_id)`` pairs in ``excluded_pairs``
    (historical exemptions) are skipped.  ``task_ids`` bounds the synthesis
    scope to tasks the entry parser actually selected.

    Returns ``(carriers, carrier_evd_ids)``: ``{task_id: entry-shaped dict}``
    and ``{task_id: evd_id}``.
    """
    carriers, _ = scan_user_impact_rows(
        evidence_path, task_ids=task_ids, excluded_pairs=excluded_pairs,
        split_row=split_row, expand_task_ids=expand_task_ids)
    return carriers, {task_id: carrier["evd_id"]
                      for task_id, carrier in carriers.items()}


def judge_user_impact_row(description, file_location, product_root, *,
                          migration_root=None,
                          migration_root_label=_DEFAULT_MIGRATION_ROOT_LABEL):
    """Judge ONE row against Check 17 rules 1–6 (intrinsic verdict).

    Extracted (FIX-665) so the writer's ``--corrects`` self-check and target
    check consume the READ side's decision by identity: a correction row the
    writer accepts must pass this exact function. "Intrinsic" means no
    latest-wins filtering — the caller owns the judged-entry selection.

    FIX-689: rules 5/6 consume :func:`migration_guide_decision`; rule 6
    resolves paths against ``migration_root`` (default: ``product_root`` so
    the writer and external callers keep their pre-fix behaviour), while
    rules 1–4 keep reading ``product_root``/description only.
    """
    # FIX-406 F-2 predicate unification: the closed vocabulary is defined
    # ONCE in the writer domain (governance_store.VALID_OBTAIN_VALUES —
    # the intake mirror and this engine check consume the same constant;
    # the pre-fix local copy is retired so the two faces can never drift).
    # FIX-668 (REL-113 B4): the passage terminator + four-subfield parser are
    # the writer's single definitions too — imported here function-level to
    # keep the governance_store <- plan_impact import direction one-way.
    from governance_store import (
        VALID_OBTAIN_VALUES,
        _USER_IMPACT_PASSAGE_RE,
        parse_user_impact_subscores,
    )

    # Extract 用户影响: field — captures text until next known field or end
    user_impact_match = _USER_IMPACT_PASSAGE_RE.search(description)
    user_impact_text = user_impact_match.group(1).strip() if user_impact_match else ""

    has_field = bool(user_impact_text)

    # Parse sub-fields (shared parser: separators ， , ; ； + next-known-name
    # lookahead + trailing punctuation strip; missing keys stay absent).
    values = parse_user_impact_subscores(user_impact_text) if has_field else {}
    obtain = values.get("获得=", "")
    perceive = values.get("感知=", "")
    exp_change = values.get("体验变化=", "")
    migration = values.get("迁移指南=", "")
    if has_field:
        # FIX-689: the migration value needs the parenthesis-aware extractor
        # (the shared parser truncates at the first full-width comma).
        migration = extract_migration_value(user_impact_text) or migration

    status = "PASS"
    issues = []
    code = None
    channel = None
    normalized_reason = ""

    if not has_field:
        status = "FAIL"
        issues.append("缺少 用户影响: 字段")
    else:
        # Check sub-fields presence
        missing_subs = []
        if not obtain:
            missing_subs.append("获得=")
        if not perceive:
            missing_subs.append("感知=")
        if not exp_change:
            missing_subs.append("体验变化=")
        if not migration:
            missing_subs.append("迁移指南=")
        if missing_subs:
            issues.append(f"缺少子字段: {', '.join(missing_subs)}")
            status = "FAIL"

        # Value validity for 获得=
        if obtain:
            # Check if obtain value matches any valid value (lenient — contains check)
            found_valid = any(v in obtain for v in VALID_OBTAIN_VALUES)
            if not found_valid:
                issues.append(
                    f"获得= 值 '{obtain}' 不在合法范围内"
                    f" ({', '.join(VALID_OBTAIN_VALUES[:4])} 等)"
                )
                if status == "PASS":
                    status = "WARN"

        # Contradiction: 体验变化=否 but file_location contains user-visible patterns
        if exp_change == "否":
            for pattern in USER_VISIBLE_PATTERNS:
                if pattern in file_location:
                    issues.append(
                        f"体验变化=否 但证据位置涉及用户可见文件 '{pattern}'"
                    )
                    if status == "PASS":
                        status = "WARN"
                    break

        # FIX-689: rules 5/6 are the migration-guide decision.  They only
        # run on a structurally complete passage — a row missing a
        # non-migration sub-field stays FAIL (v3 §2.4), never upgraded to
        # BLOCKING by a bare 不需要.
        if not missing_subs and exp_change.startswith("是"):
            root = migration_root if migration_root is not None else product_root
            decision = migration_guide_decision(
                migration,
                path_exists=lambda value: (root / value.lstrip("/")).is_file(),
                missing_context=lambda value: (
                    f"迁移指南路径不存在（按{migration_root_label}解析，"
                    f"不在独立工作目录中查找）: {value}；"
                    f"实际基准目录: {root}。也可改写为 不需要（理由）"))
            channel = decision["channel"]
            normalized_reason = decision["normalized_reason"]
            code = decision["code"]
            if decision["status"] == "BLOCKING":
                status = "BLOCKING"
                issues.append(decision["message"])

    return {
        "has_field": has_field,
        "obtain": obtain,
        "perceive": perceive,
        "exp_change": exp_change,
        "migration": migration,
        "status": status,
        "issues": issues,
        "code": code,
        "channel": channel,
        "normalized_reason": normalized_reason,
    }


def _evidence_number(evd_id):
    """EVD numeric ordering key (None when the id is not EVD-<digits>)."""
    match = _EVIDENCE_NUMBER_RE.match(evd_id or "")
    return int(match.group(1)) if match else None


def _is_correction_entry(entry):
    """True when the row carries a format-correct ``corrects=`` marker.

    Format-correct is enough to keep the row OUT of latest-wins: an invalid
    correction must not supersede (and thereby hide) its target either.
    """
    from checks.evidence_domain import parse_evidence_correction_target
    return parse_evidence_correction_target(
        entry.get("fact_basis", "")) is not None


def _correction_issue(corrector, target, reason):
    return {"corrector": corrector, "target": target, "reason": reason}


def resolve_evidence_corrections(entries, product_root, *, migration_root=None,
                                 migration_root_label=_DEFAULT_MIGRATION_ROOT_LABEL):
    """Resolve explicit correction relations over ALL parsed entries.

    Returns ``(valid, issues)``:
      - ``valid[(target_evd_id, task_id)] = [corrector_evd_id, ...]`` — every
        corrector satisfying C1–C5 for that (target, task) pair;
      - ``issues`` — one {corrector,target,reason} dict per invalid relation
        (target-not-found / different-task / not-earlier / target-ambiguous /
        corrector-FAIL / corrector-BLOCKING). Diagnostics never change any
        verdict. A duplicate target id inside the same task is ambiguous:
        neither copy is suppressed.

    C5 is the corrector's INTRINSIC verdict (rules 1–6, no latest-wins): a
    correction row that itself fails can never validate a target, even when
    the row is later disclosed as CORRECTED by another correction.
    FIX-689: the corrector's rule 6 follows ``migration_root`` exactly like
    every other judged row.
    """
    from checks.evidence_domain import parse_evidence_correction_target

    by_id = {}
    for entry in entries:
        by_id.setdefault(entry["evd_id"], []).append(entry)

    valid = {}
    issues = []
    for entry in entries:
        target_id = parse_evidence_correction_target(
            entry.get("fact_basis", ""))
        if target_id is None:
            continue
        corrector_id = entry["evd_id"]
        target_entries = by_id.get(target_id)
        if not target_entries:
            issues.append(_correction_issue(
                corrector_id, target_id, "target-not-found"))
            continue
        same_task = [target for target in target_entries
                     if target["task_id"] == entry["task_id"]]
        if not same_task:
            issues.append(_correction_issue(
                corrector_id, target_id, "different-task"))
            continue
        if entry.get("body_issues"):
            issues.append(_correction_issue(
                corrector_id, target_id, "corrector-body-missing"))
            continue
        if any(target.get("body_issues") for target in same_task):
            issues.append(_correction_issue(
                corrector_id, target_id, "target-body-missing"))
            continue
        if len(same_task) > 1:
            # F-5 (G6 R0): a duplicate target id cannot identify ONE object.
            # Fail closed — n/either copy may be suppressed (the archive
            # classifier also refuses duplicate ids); disclose only.
            issues.append(_correction_issue(
                corrector_id, target_id, "target-ambiguous"))
            continue
        target_number = _evidence_number(target_id)
        corrector_number = _evidence_number(corrector_id)
        if (target_number is None or corrector_number is None
                or target_number >= corrector_number):
            issues.append(_correction_issue(
                corrector_id, target_id, "not-earlier"))
            continue
        verdict = judge_user_impact_row(
            entry["description"], entry["file_location"], product_root,
            migration_root=migration_root,
            migration_root_label=migration_root_label)
        if verdict["status"] not in ("PASS", "WARN"):
            issues.append(_correction_issue(
                corrector_id, target_id, f"corrector-{verdict['status']}"))
            continue
        valid.setdefault((target_id, entry["task_id"]), []).append(
            corrector_id)
    return valid, issues


def check_user_impact(*, product_root, parse_impact_analysis_entries_with_exemptions,
                      evidence_path=None, split_governance_table_row=None,
                      expand_task_ids=None, migration_root=None,
                      migration_root_label=_DEFAULT_MIGRATION_ROOT_LABEL):
    """SYSGAP-024: Check that all impact analysis entries have user impact analysis.

    Checks:
    1. Each 影响分析 entry has 用户影响: field (FAIL if missing)
    2. Required sub-fields parsed: 获得= / 感知= / 体验变化= / 迁移指南=
    3. Value validity for 获得= (WARN if unrecognized)
    4. Contradiction: 体验变化=否 but diff involves user-visible files (WARN)
    5. Breaking change: 体验变化=是 but 迁移指南=不需要 (BLOCKING)
    6. Breaking change: migration guide path does not exist (BLOCKING — if path provided)

    FIX-689 read rule (v3 §2.2/2.3, v4 §1.4): when ``evidence_path`` is
    supplied, the judged row per task is the LATEST physical row carrying a
    non-empty 用户影响: passage (append order), correction rows excluded.
    Only tasks the entry parser selected are synthesized for — completed /
    non-hot tasks never resurrect historical red rows, and
    ``historical_exempted`` ``(evd_id, task_id)`` pairs are skipped.  A
    synthesized carrier is entry-shaped and disclosed via
    ``latest_carrier_synthesized``; ``latest_wins_superseded`` counts only
    field-carrying ENTRIES displaced by the selected carrier (fieldless rows
    are never superseded — FIX-410 P1-1).

    FIX-665 / DEC-558 explicit corrections (``corrects=EVD-<n>`` in the fact
    basis cell):
      - a correction row NEVER enters latest-wins (it neither supersedes a
        row nor gets superseded) and is itself always judged;
      - the named target stays judged through its own non-correction
        membership; a FAIL target with a valid corrector becomes CORRECTED
        (disclosed in ``corrected``), which suppresses ONLY that FAIL;
      - WARN/BLOCKING/PASS targets keep their status; the ineffective
        relation is disclosed as ``target-not-FAIL`` in ``correction_issues``;
      - ``corrected`` / ``correction_issues`` appear only when non-empty.

    Rule 6 resolves paths against ``migration_root`` (default
    ``product_root`` for direct callers); the delivery binding passes the
    host project root (v3 §3.3, v4 §1.3).

    Returns dict with 'entries', 'blocking', 'pass', 'historical_exempted',
    'latest_wins_superseded', 'latest_carrier_synthesized' and
    'latest_carrier_evd'.
    """
    result = {
        "entries": [],
        "blocking": [],
        "historical_exempted": [],
        "latest_wins_superseded": 0,
        "latest_carrier_synthesized": 0,
        "latest_carrier_evd": {},
        "pass": True,
    }

    # FIX-371/DEC-227 路线 b: historical ✅-terminal rows exempted with an
    # explicit ledger — disclosed, never silent.
    entries, historical_exempted = parse_impact_analysis_entries_with_exemptions()
    result["historical_exempted"] = historical_exempted
    if not entries:
        return result

    _judged_entries = []
    _superseded = 0
    if evidence_path is not None:
        # FIX-689 read rule: the carrier set is built from the ORIGINAL rows
        # for exactly the tasks the entry parser selected.  A carrier already
        # present in entries is the selected entry itself; a carrier outside
        # entries (review/audit rows, which requires_impact_evidence filters
        # out) is synthesized into the same shape.
        _entry_keys = {(entry["evd_id"], entry["task_id"])
                       for entry in entries}
        _entry_task_ids = {entry["task_id"] for entry in entries}
        _carriers, _carrier_ids = latest_user_impact_carriers(
            evidence_path, task_ids=_entry_task_ids,
            excluded_pairs=historical_exempted,
            split_row=split_governance_table_row,
            expand_task_ids=expand_task_ids)
        _synthesized = [carrier for task_id, carrier in _carriers.items()
                        if (carrier["evd_id"], task_id) not in _entry_keys]
        _correction_flags = [_is_correction_entry(entry) for entry in entries]
        for _index, _entry in enumerate(entries):
            if _correction_flags[_index]:
                _judged_entries.append(_entry)
                continue
            _selected = _carrier_ids.get(_entry["task_id"])
            _has_field = _has_user_impact(_entry["description"])
            _carrier = _carriers.get(_entry["task_id"])
            # Duplicate EVD numbers: the entry's physical row must be the
            # selected carrier row, not merely carry the same id.
            if (_entry.get("raw_line") and _carrier is not None):
                _is_selected_row = _entry["raw_line"] == _carrier["raw_line"]
            elif _carrier is not None:
                _is_selected_row = (_entry["description"]
                                    == _carrier["description"])
            else:
                _is_selected_row = True
            # P1-1 (FIX-410 R0 review): supersede applies ONLY to
            # field-carrying rows displaced by the selected carrier.
            if (_has_field and _selected is not None and not _is_selected_row):
                _superseded += 1
            else:
                _judged_entries.append(_entry)
        _judged_entries.extend(_synthesized)
        result["latest_wins_superseded"] = _superseded
        result["latest_carrier_synthesized"] = len(_synthesized)
        result["latest_carrier_evd"] = dict(_carrier_ids)
    else:
        # Backward-compatible behaviour for callers that only inject the
        # entry parser (test_archive.py:6304 and direct engine calls): the
        # pre-FIX-689 latest-wins over entries stands.
        #
        # FIX-410 read-side latest-wins: per task, ONLY the latest
        # field-carrying (用户影响:) row is judged — a compliant correction
        # row supersedes older malformed rows of the same task (live RCA:
        # EVD-1252 kept Check 17 FAILing forever although a compliant
        # correction row was in place; the write side already prevents NEW
        # bad rows — the intake mirror — but the read side refused to
        # recognize corrections). Superseded rows stay in the log as
        # append-only history and are disclosed via a counter, never silent.
        # A task with NO field-carrying row keeps the original per-entry
        # logic (missing-field FAIL stands — fail-closed).
        #
        # FIX-665 F1: a row carrying a format-correct corrects= marker is NOT
        # part of the field-carrying competition at all (it neither supersedes
        # nor is superseded) but is ALWAYS judged. Letting a correction row
        # into this index would push a WARN/BLOCKING/malformed field target out
        # of the judged set — a read-side weakening closed by DEC-558.
        _field_re = re.compile(r'用户影响[:：]\s*(.+?)')
        _correction_flags = [_is_correction_entry(entry) for entry in entries]
        _latest_field_index = {}
        for _index, _entry in enumerate(entries):
            if _correction_flags[_index]:
                continue
            if _field_re.search(_entry["description"]):
                _latest_field_index[_entry["task_id"]] = _index
        for _index, _entry in enumerate(entries):
            if _correction_flags[_index]:
                _judged_entries.append(_entry)
                continue
            _latest = _latest_field_index.get(_entry["task_id"])
            # P1-1 (FIX-410 R0 review): supersede applies ONLY to field-carrying
            # rows — a LATER fieldless row keeps its original per-row judgment
            # (missing field -> FAIL); the earlier combination seam let such a
            # row be superseded away, swallowing the rule-1 missing-field FAIL.
            if (_latest is None or _index == _latest
                    or not _field_re.search(_entry["description"])):
                _judged_entries.append(_entry)
            else:
                _superseded += 1
        result["latest_wins_superseded"] = _superseded

    # Corrections are resolved over ALL parsed entries (the relation is a
    # property of the ledger, not of the latest-wins window).
    _valid, correction_issues = resolve_evidence_corrections(
        entries, product_root, migration_root=migration_root,
        migration_root_label=migration_root_label)
    # Distinguish "target row is exempted (completed task)" from "target row
    # does not exist at all"; both stay harmless (no suppression).
    _exempted_ids = {row.get("evd_id") for row in historical_exempted}
    for issue in correction_issues:
        if issue["reason"] == "target-not-found" \
                and issue["target"] in _exempted_ids:
            issue["reason"] = "target-not-selected"

    _judged_status = {}
    _corrected_records = []
    for entry in _judged_entries:
        key = (entry["evd_id"], entry["task_id"])
        verdict = judge_user_impact_row(
            entry["description"], entry["file_location"], product_root,
            migration_root=migration_root,
            migration_root_label=migration_root_label)
        status = verdict["status"]
        issues = list(verdict["issues"])
        if entry.get("body_issues"):
            # D11a fail-closed: a missing/mismatched external body is an
            # explicit FAIL — never silently judged from the inline summary.
            for body_issue in entry["body_issues"]:
                issues.append(body_issue.get("text")
                              or "外置正文缺失：%s" % body_issue.get("status"))
            status = "FAIL"
        _judged_status[key] = status

        if status == "FAIL" and key in _valid:
            corrected_by = sorted(set(_valid[key]), key=_evidence_number)
            _corrected_records.append({
                "task_id": entry["task_id"],
                "evd_id": entry["evd_id"],
                "corrected_by": corrected_by,
                "reason": "；".join(issues),
            })
            status = "CORRECTED"
            issues = []

        entry_result = {
            "task_id": entry["task_id"],
            "evd_id": entry["evd_id"],
            **verdict,
            "status": status,
            "issues": issues,
        }
        result["entries"].append(entry_result)

        if status in ("FAIL", "BLOCKING"):
            result["pass"] = False
        if status == "BLOCKING":
            result["blocking"].append(entry["task_id"])

    # Disclosure for relations that did not suppress anything. Never a
    # verdict change: only WARN-grade correction_issues + text lines.
    for key, correctors in _valid.items():
        sorted_correctors = sorted(set(correctors), key=_evidence_number)
        if key not in _judged_status:
            for corrector in sorted_correctors:
                correction_issues.append(_correction_issue(
                    corrector, key[0], "target-not-judged"))
        elif _judged_status[key] != "FAIL":
            for corrector in sorted_correctors:
                correction_issues.append(_correction_issue(
                    corrector, key[0], "target-not-FAIL"))

    if _corrected_records:
        result["corrected"] = _corrected_records
    if correction_issues:
        result["correction_issues"] = correction_issues

    return result


def _current_release_impact_entries(*, current_release_task_ids,
                                    parse_impact_analysis_entries_with_exemptions):
    """Return impact/product-delivery entries for the active in-progress release.

    FIX-080 avoids retroactively failing historical evidence that predates the
    fact-grounding field. The commit hook enforces every new product-code commit;
    check-governance enforces the active version row so future work cannot omit it.
    """
    release_task_ids = current_release_task_ids()
    if not release_task_ids:
        return []
    return [entry for entry in parse_impact_analysis_entries(
                                   parse_impact_analysis_entries_with_exemptions=parse_impact_analysis_entries_with_exemptions)
            if entry["task_id"] in release_task_ids]


def release_impact_entries_for(governance_dir, requires_impact_evidence):
    """Read the current release's impact from a standalone project's fact files."""
    from governance_archive_data import expand_task_ids
    from plan_status import _status_clean_cell, _status_is_writer_committed_cell
    from plan_task_selection import (_current_release_task_ids, _hot_status_completion_state,
                                     _plan_hot_tracker_task_statuses, _split_governance_table_row)

    plan_path = governance_dir / "plan-tracker.md"

    def release_tasks():
        return _current_release_task_ids(plan_path=plan_path, expand_task_ids=expand_task_ids)

    def hot_status(value):
        return _hot_status_completion_state(value, status_clean_cell=_status_clean_cell,
                                            status_is_writer_committed_cell=_status_is_writer_committed_cell)

    def impact_entries():
        return parse_impact_analysis_entries_with_exemptions(
            evidence_path=governance_dir / "evidence-log.md", current_release_task_ids=release_tasks,
            hot_status_completion_state=hot_status, plan_hot_tracker_task_statuses=lambda: _plan_hot_tracker_task_statuses(
                plan_path=plan_path), split_governance_table_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids, requires_impact_evidence=requires_impact_evidence)

    return _current_release_impact_entries(current_release_task_ids=release_tasks,
                                          parse_impact_analysis_entries_with_exemptions=impact_entries)
