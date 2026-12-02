"""Check review role skills and team activation against project governance records."""

from pathlib import Path
import re


LOOP_ROLE_SKILL_CONTRACTS = (
    "requirement-review", "design-review", "tech-review", "code-review",
    "test-review", "release-review", "retro-review",
)


def check_loop_role_skill_consistency(
        root, *, package_root, lifecycle_registry_gates, loop_role_skill_contracts, display_path,
        markdown_section_by_prefix, read_text_normalized,
):
    """Each reviewer consumes its named local gates and the shared decision contract."""
    root = Path(root) if root is not None else package_root
    mapping_path = root / "skills/software-project-governance/references/loop-role-mapping.md"
    issues = []
    if not mapping_path.is_file():
        return {"passed": False, "skills_checked": 0,
                "issues": [f"missing shared loop-role mapping: {display_path(mapping_path, root)}"]}
    mapping = read_text_normalized(mapping_path)
    for token in ("`APPROVED`", "`APPROVED_WITH_NOTES`", "unresolved_blockers=0", "`NEEDS_CHANGE`",
                  "`BLOCKED`", "review-record", "loop status --unit"):
        if token not in mapping:
            issues.append(f"shared review contract missing {token}")
    for name in loop_role_skill_contracts:
        rows = re.findall(rf"^\|\s*`{re.escape(name)}`\s*\|([^\n]+)", mapping, re.M)
        if len(rows) != 1:
            issues.append(f"shared review contract must map {name} exactly once")
        expected = set(re.findall(r"\bG\d+\b", rows[0])) if len(rows) == 1 else set()
        if not expected or not expected <= set(lifecycle_registry_gates):
            issues.append(f"shared review contract has missing or unknown gates for {name}")
        path = root / "skills" / name / "SKILL.md"
        if not path.is_file():
            issues.append(f"missing review SKILL: {display_path(path, root)}")
            continue
        section = markdown_section_by_prefix(read_text_normalized(path), "## 循环角色")
        refs = re.findall(r"\[[^\]]+\]\(([^)]+)\)", section)
        if not any((path.parent / ref).resolve() == mapping_path.resolve() for ref in refs):
            issues.append(f"{name}: no resolvable shared loop-role mapping reference")
        actual = set(re.findall(r"\bG\d+\b", section))
        if actual != expected:
            issues.append(f"{name}: consumes {sorted(actual)}, expected {sorted(expected)} from its review contract")
    return {
        "passed": not issues,
        "skills_checked": len(loop_role_skill_contracts),
        "issues": issues,
    }


ACTIVE_AGENT_ROLES = [
    "Analyst",
    "Architect",
    "Developer",
    "Governance Developer",
    "QA",
    "Code Reviewer",
    "Design Reviewer",
    "Requirement Reviewer",
    "Test Reviewer",
    "Release Reviewer",
    "Retro Reviewer",
    "DevOps",
    "Release",
    "Maintenance",
]


NAMED_REVIEWER_ROLES = [
    "Code Reviewer",
    "Design Reviewer",
    "Requirement Reviewer",
    "Test Reviewer",
    "Release Reviewer",
    "Retro Reviewer",
]


def _with_notes(sentence, notes):
    """Append the disclosure clauses (unread / skipped rows) to a sentence."""
    if not notes:
        return sentence
    return "{0}（{1}）".format(sentence, "，".join(notes))


def _p0_completed_rows(hot, cold, completed):
    """Prefer current declared priorities, then unambiguous archived priorities."""
    scans = [hot, *cold]
    rows = [row for scan in scans for row in scan.rows]
    if not rows:
        return set(), _with_notes(
            "不适用：没有读到任务行（表头：{0}）".format(hot.header_text()), hot.notes()), 0, []
    missing = [name for name in ("优先级", "状态") if not any(row.has(name) for row in rows)]
    if missing:
        return set(), _with_notes(
            "不适用：任务表没有{0}列".format("、".join(missing)), hot.notes()), 0, []

    def priority_values(items):
        values = {}
        for row in items:
            if row.task_id in completed and row.has("优先级") and row.has("状态"):
                priority = row.cell("优先级")
                if priority in {"P0", "P1", "P2", "P3"}:
                    values.setdefault(row.task_id, set()).add(priority)
        return values

    priorities = priority_values(row for scan in cold for row in scan.rows)
    priorities.update(priority_values(hot.rows))
    unknown = sorted(task for task, values in priorities.items() if "P0" in values and len(values) > 1)
    skipped = sum(not (row.has("优先级") and row.has("状态")) for row in rows)
    return {task for task, values in priorities.items() if values == {"P0"}}, "", skipped, unknown



def _activation_reason(result, read_note):
    """The pass/fail sentence of an applicable Check 20 run (row count named)."""
    if result["total_p0_cross_layer"] == 0:
        return "No P0 cross-layer product tasks ({0} task rows read{1})".format(
            result["task_rows_read"], read_note)
    if result["analyst_bypassed"] == 0:
        return ("All {0} P0 cross-layer task(s) have Analyst involvement"
                " ({1} task rows read{2})".format(
                    result["total_p0_cross_layer"], result["task_rows_read"],
                    read_note))
    return ("{0} P0 cross-layer task(s) with impact analysis but no Analyst"
            " ({1} task rows read{2})".format(
                result["analyst_bypassed"], result["task_rows_read"],
                read_note))


def check_agent_activation(*, evidence_path, plan_path, split_governance_table_row,
                           expand_task_ids, read_task_rows, is_completed):
    """SYSGAP-036: Check 20 — Analyst/Architect activation for P0 cross-layer tasks.

    For P0 tasks involving >= 2 architecture layers of product code change,
    verify that Analyst/Architect agents were activated for impact analysis.

    Detection:
    - P0 tasks: read through the ONE cell entry point (REL-108 S25) — the
      task table's own 优先级 / 状态 columns address the cells, never a
      positional segment/slice count (the pre-S25 read required >= 11 split
      segments and read priority at segment 11/3, so the current seven-column
      template produced "P0 cross-layer product tasks: 0" without reading a
      row). A task must hold priority P0, be complete under S8c, and have
      eligible product evidence in the hot ledger.
    - Product code: evidence file locations in skills/, agents/, infra/, etc.
    - Cross-layer: >= 2 distinct top-level directories in evidence locations
    - Analyst involvement: evidence author contains "Analyst" or description
      contains "Analyst:" marker

    Disclosure (S25 §5): ``applicable`` / ``reason`` / ``task_rows_read``; no
    row read or a required column absent is 不适用 — never a PASS.

    Returns dict with total_p0_cross_layer, analyst_activated, analyst_bypassed,
    pass, applicable, reason, task_rows_read.
    """
    from checks import review_domain
    from checks.evidence_domain import _is_audit_or_review_type
    from governance_archive_data import parse_completed_task_ids

    ARCH_LAYER_MAP = {
        "skills/": "skills",
        "commands/": "commands",
        "agents/": "agents",
        "infra/": "infra",
        "adapters/": "adapters",
        "project/": "project",
        ".claude-plugin/": "claude-plugin",
        ".codex-plugin/": "codex-plugin",
        ".agents/": "agents-plugin",
    }

    result = {
        "total_p0_cross_layer": 0,
        "analyst_activated": 0,
        "analyst_bypassed": 0,
        "bypassed_tasks": [],
        "pass": True,
        "applicable": True,
        "reason": "",
        "task_rows_read": 0,
    }

    # Read the task table through the ONE cell entry point (S25).
    content = plan_path.read_text(encoding="utf-8")
    scan = read_task_rows(content)
    result["task_rows_read"] = scan.table_rows_read
    archived = [read_task_rows(path.read_text(encoding="utf-8"))
                for path in sorted((plan_path.parent / "archive" / "tasks").glob("*.md"))]
    result["archived_task_rows_read"] = sum(item.table_rows_read for item in archived)
    completed = parse_completed_task_ids(plan_path=plan_path)
    p0_tasks, disclosure, skipped, unknown = _p0_completed_rows(scan, archived, completed)
    result["ambiguous_priority_tasks"] = unknown
    if disclosure:
        result["applicable"] = False
        result["pass"] = None
        result["reason"] = disclosure
        return result
    read_notes = scan.notes(skipped)
    if result["archived_task_rows_read"]:
        read_notes.append("归档 {0} 行".format(result["archived_task_rows_read"]))
    if unknown:
        read_notes.append("归档优先级不确定：" + "、".join(unknown))
    read_note = "，" + "，".join(read_notes) if read_notes else ""
    if unknown and not p0_tasks:
        result["applicable"] = False
        result["pass"] = None
        result["reason"] = _with_notes("不适用：归档记录不能确定 P0 范围", read_notes)
        return result
    if not p0_tasks:
        result["reason"] = "No P0 completed tasks ({0} task rows read{1})".format(
            result["task_rows_read"], read_note)
        return result

    # Read evidence-log. A missing log means the cross-layer face was never
    # checked — disclose it, never claim "No P0 cross-layer product tasks"
    # (CR0-12: that sentence talks about an unverified fact).
    if not evidence_path.is_file():
        result["applicable"] = False
        result["pass"] = None
        result["reason"] = _with_notes("不适用：证据日志不存在",
                                       scan.notes(skipped))
        return result
    evidence_content = evidence_path.read_text(encoding="utf-8")

    rows = list(review_domain._scope_evidence_rows(evidence_content.split("\n"), split_governance_table_row))
    cutoff, date_error = review_domain._project_review_effective_date(plan_path, content)
    result["scope_date_error"] = date_error
    if date_error:
        result["applicable"] = False
        result["pass"] = None
        result["reason"] = date_error
        return result
    eligible, outside, stats = review_domain._product_evidence_window(
        rows, p0_tasks, cutoff, _is_audit_or_review_type)
    result.update(stats)
    result["out_of_scope_analyst_bypassed"] = 0

    # A product row uses the entire task cell to establish the date. The legacy
    # analysis/role inspection once inside the window also recognizes grouped tasks.
    task_entries = {}
    for parts, type_column in rows:
        if len(parts) < 9:
            continue
        raw_ids = parts[2]
        kind = type_column or 3
        for tid in expand_task_ids(raw_ids) if re.search(r"[A-Z]+-\d+", raw_ids) else ():
            task_entries.setdefault(tid, []).append((parts[1], parts[6], parts[7], parts[kind + 1], parts[kind]))

    for task_id in sorted(eligible | outside):
        entries = task_entries.get(task_id, [])
        # Count architecture layers
        all_locs = " ".join(file_loc for _, file_loc, _, _, _ in entries)
        layers = set()
        for prefix, layer_name in ARCH_LAYER_MAP.items():
            if prefix in all_locs:
                layers.add(layer_name)
        if len(layers) < 2:
            # Not cross-layer — skip (only single layer change)
            continue



        # Check for Analyst/Architect involvement
        # Look for impact analysis evidence entries covering this task
        has_impact_analysis = False
        has_analyst_involvement = False

        for _, _, entry_method, description, evd_type in entries:
            if evd_type == "影响分析" or "影响分析" in description:
                has_impact_analysis = True
                if "Analyst" in entry_method or "Architect" in entry_method:
                    has_analyst_involvement = True
                if "Analyst:" in description or "Architect:" in description:
                    has_analyst_involvement = True

        if task_id in outside:
            result["out_of_scope_analyst_bypassed"] += int(has_impact_analysis and not has_analyst_involvement)
            continue
        result["total_p0_cross_layer"] += 1
        if has_impact_analysis and not has_analyst_involvement:
            result["analyst_bypassed"] += 1
            result["bypassed_tasks"].append(task_id)
        elif has_impact_analysis and has_analyst_involvement:
            result["analyst_activated"] += 1
        # If no impact analysis at all, the task was completed without any
        # analysis — not counted as "bypassed" (analysis step entirely skipped)

    result["pass"] = result["analyst_bypassed"] == 0
    result["reason"] = _activation_reason(result, read_note)
    if result["pass"] and unknown:
        result["applicable"] = False
        result["pass"] = None
        result["reason"] = _with_notes("不适用：归档记录不能确定完整 P0 范围", read_notes)
    return result


def check_profile_consistency(*, plan_path):
    """Validate the declared profile and the review behind any closed work unit."""
    from governance_readers import loop_state, project_config

    result = {"profile": None, "issues": [], "pass": True}
    if not plan_path.is_file():
        result["issues"].append("plan-tracker.md not found")
    else:
        config = project_config(plan_path.read_text(encoding="utf-8"))
        declared = re.match(r"^\s*(\w+)", config.get("Profile", ""))
        result["profile"] = declared.group(1).lower() if declared else None
        if result["profile"] not in {"lightweight", "standard", "strict"}:
            result["issues"].append("Profile must be lightweight, standard or strict")
        view = loop_state(plan_path.parent.parent)
        if view["state"] == "invalid":
            result["issues"].append(view["message"])
        for unit in view["units"]:
            if unit["runtime_status"] == "completed" and not unit["last_review"]:
                result["issues"].append(f"{unit['flow_unit_id']}: completed unit has no review evidence")
    result["pass"] = not result["issues"]
    return result
