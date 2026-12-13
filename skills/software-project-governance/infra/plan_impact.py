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

    for line in content.split("\n"):
        line = line.strip()
        if not line.startswith("| EVD-"):
            continue
        parts = [p.strip() for p in split_governance_table_row(line)]
        if len(parts) < 8:
            continue
        evd_id = parts[1]
        task_id = parts[2]
        # FIX-368: LIVE evidence-log column layout is
        # parts[3]=type, parts[4]=description, parts[5]=fact basis,
        # parts[6]=file location (10 data cells -> 12 split parts incl. the
        # leading/trailing empties). The pre-fix parts[4]/parts[5] read was a
        # +1 offset that matched 目标对齐/用户影响 against the fact-basis
        # column — the EVD-1118 false-FAIL root cause in Check 16/17.
        evd_type = parts[3] if len(parts) > 3 else ""
        description = parts[4] if len(parts) > 4 else ""
        file_location = parts[6] if len(parts) > 6 else ""

        covered_ids = expand_task_ids(task_id) if task_id and re.search(r"[A-Z]+-\d+", task_id) else set()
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
                entries.append({
                    "evd_id": evd_id,
                    "task_id": covered_task_id,
                    "description": description,
                    # FIX-390: the DEC-168 machine row-family contract lands
                    # the fact basis in the independent basis column
                    # (parts[5], governance_store._build_evidence_row
                    # --basis channel). Surfaced so the Check 18/18b strict
                    # judgment reads the structured column instead of only
                    # the description narrative.
                    "fact_basis": parts[5] if len(parts) > 5 else "",
                    "file_location": file_location,
                    "raw_line": line,
                })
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
        if not has_goal:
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

        result["entries"].append({
            "task_id": entry["task_id"],
            "evd_id": entry["evd_id"],
            "has_goal": has_goal,
            "goal_text": goal_text[:80] + ("..." if goal_len > 80 else ""),
            "goal_len": goal_len,
            "status": status,
        })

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


def judge_user_impact_row(description, file_location, product_root):
    """Judge ONE row against Check 17 rules 1–6 (intrinsic verdict).

    Extracted (FIX-665) so the writer's ``--corrects`` self-check and target
    check consume the READ side's decision by identity: a correction row the
    writer accepts must pass this exact function. "Intrinsic" means no
    latest-wins filtering — the caller owns the judged-entry selection.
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

    status = "PASS"
    issues = []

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

        # Breaking change: 体验变化=是 + 迁移指南=不需要
        if exp_change == "是" and migration == "不需要":
            status = "BLOCKING"
            issues.append("体验变化=是（Breaking Change）但 迁移指南=不需要")

        # Breaking change: migration guide path validity
        if exp_change == "是" and migration and migration not in ("不需要", ""):
            # migration could be a relative file path from repo root
            migration_path = product_root / migration.lstrip("/")
            if not migration_path.is_file():
                status = "BLOCKING"
                issues.append(
                    f"体验变化=是（Breaking Change）但迁移指南路径不存在: {migration}"
                )

    return {
        "has_field": has_field,
        "obtain": obtain,
        "perceive": perceive,
        "exp_change": exp_change,
        "migration": migration,
        "status": status,
        "issues": issues,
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


def resolve_evidence_corrections(entries, product_root):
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
            entry["description"], entry["file_location"], product_root)
        if verdict["status"] not in ("PASS", "WARN"):
            issues.append(_correction_issue(
                corrector_id, target_id, f"corrector-{verdict['status']}"))
            continue
        valid.setdefault((target_id, entry["task_id"]), []).append(
            corrector_id)
    return valid, issues


def check_user_impact(*, product_root, parse_impact_analysis_entries_with_exemptions):
    """SYSGAP-024: Check that all impact analysis entries have user impact analysis.

    Checks:
    1. Each 影响分析 entry has 用户影响: field (FAIL if missing)
    2. Required sub-fields parsed: 获得= / 感知= / 体验变化= / 迁移指南=
    3. Value validity for 获得= (WARN if unrecognized)
    4. Contradiction: 体验变化=否 but diff involves user-visible files (WARN)
    5. Breaking change: 体验变化=是 but 迁移指南=不需要 (BLOCKING)
    6. Breaking change: migration guide path does not exist (BLOCKING — if path provided)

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

    Returns dict with 'entries', 'blocking', 'pass' and 'historical_exempted'
    (FIX-371 ledger: terminal-complete hot-tracker rows exempted from the
    entry set — ✅ prefix, and writer-committed cells since FIX-390;
    disclosed, never silent).
    """
    result = {
        "entries": [],
        "blocking": [],
        "historical_exempted": [],
        "pass": True,
    }

    # FIX-371/DEC-227 路线 b: historical ✅-terminal rows exempted with an
    # explicit ledger — disclosed, never silent.
    entries, historical_exempted = parse_impact_analysis_entries_with_exemptions()
    result["historical_exempted"] = historical_exempted
    if not entries:
        return result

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
    _judged_entries = []
    _superseded = 0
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
        entries, product_root)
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
            entry["description"], entry["file_location"], product_root)
        status = verdict["status"]
        issues = verdict["issues"]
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
