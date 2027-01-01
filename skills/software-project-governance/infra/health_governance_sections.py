"""Full governance report sections for governance records, references, and host health."""

from governance_check_cli import emit_health_issue
import release_scope


def _count_preconditions(check_id):
    """Count an unreadable release task set as an explicit no-conclusion ERROR."""
    findings = release_scope.preconditions()
    for finding in findings:
        emit_health_issue(check_id, "ERROR", finding)
    return len(findings)


def section_1_evidence_completeness(emit_evidence_completeness, check_evidence_completeness):
    issue_count = 0
    # N-1: the scoped run discloses where its task set came from (task table
    # vs active-version fallback) and the set sizes before any section runs.
    _scope_line = release_scope.summary_line()
    if _scope_line:
        print(f"[INFO] {_scope_line}")
    print("\n┌─ Check 1: Evidence Completeness ─────────────────────┐")
    issue_count += _count_preconditions("1")
    issue_count += emit_evidence_completeness(
        release_scope.narrow("1", check_evidence_completeness()))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("1", issue_count)


def section_2_risk_staleness(emit_risk_staleness, check_risk_staleness):
    issue_count = 0
    print("\n┌─ Check 2: Risk Staleness (>7 days) ──────────────────┐")
    issue_count += emit_risk_staleness(check_risk_staleness())
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("2", issue_count)


def section_2b_decision_premises(check_decision_premise):
    issue_count = 0
    # Same WARN semantics as risk staleness above: a declared premise whose
    # observable count has crossed its threshold and has not been
    # re-reviewed (a review resets the counter baseline) is collapsed —
    # the decision's ranking-suppression authority is stripped (TPA
    # surfaces it as active-defect) until the user re-reviews. Read-only.
    print("\n┌─ Check 2b: Decision Premise (FIX-463) ──────────────┐")
    try:
        _premise_verdict = check_decision_premise()
        _premise_decls = _premise_verdict["declarations"]
        _collapsed = _premise_verdict["collapsed"]
        _premise_detail = _premise_verdict["detail"]
        if _collapsed:
            issue_count += len(_collapsed)
            emit_health_issue("2b", "WARN", f"{len(_collapsed)} collapsed premise(s):")
            for _dec_id in _collapsed:
                _detail = _premise_detail[_dec_id]
                print(f"│    - {_dec_id}: premise collapsed — re-review "
                      f"required ({_detail['observable']} "
                      f"{_detail['total']} ≥ threshold "
                      f"{_detail['threshold']}); the decision no longer "
                      f"suppresses ranking (premise review to restore)")
        elif _premise_decls:
            print(f"│  [PASS] {len(_premise_decls)} declared premise(s) "
                  f"standing.")
        else:
            print("│  [PASS] No declared premises (FIX-463 face idle).")
    except (OSError, ValueError) as _premise_exc:
        issue_count += 1
        emit_health_issue("2b", "WARN", f"premise face unreadable: {_premise_exc}")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("2b", issue_count)


def section_3_gate_consistency(check_gate_consistency):
    issue_count = 0
    print("\n┌─ Check 3: Gate Consistency ──────────────────────────┐")
    issue_count += _count_preconditions("3")
    gate_issues = release_scope.narrow("3", check_gate_consistency())
    if gate_issues:
        for issue in gate_issues:
            if issue["type"] == "loop_receipt":
                issue_count += 1
                if issue.get("no_conclusion"):
                    # Design 3 row 3 / N-15; wording aligned in review R5
                    # N-4 and widened in G2N N-5: the machine marker is
                    # ``no_conclusion`` and the text names the possible
                    # causes instead of hard-coding one (a future receipt
                    # shape would make "运行台账读不了" misleading).
                    emit_health_issue(
                        "3", "ERROR",
                        "no_conclusion — 回执条目无法归属到发布单元"
                        "（运行台账读不了，或条目形态未识别）："
                        "重跑，或先修运行台账后再运行发布门："
                        f"{issue['detail']}")
                else:
                    emit_health_issue("3", "FAIL", f"{issue['detail']}")
            elif issue["type"] == "completed_tasks_missing_evidence":
                tasks_list = issue["detail"]
                issue_count += release_scope.fail_only("3", "WARN", len(tasks_list))
                emit_health_issue("3", "WARN", f"Completed tasks without evidence:")
                for tid in tasks_list:
                    print(f"│    - {tid}")
            elif issue["type"] == "orphan_evidence":
                ev_list = issue["detail"]
                print(f"│  [INFO] Evidence entries for non-existent tasks:")
                for eid in ev_list:
                    print(f"│    - {eid}")
            elif issue["type"] == "historical_completed_tasks_missing_evidence":
                tasks_list = issue["detail"]
                print(f"│  [INFO] Archived completed tasks without evidence "
                      f"(historical residue): {tasks_list[:10]}")
                if len(tasks_list) > 10:
                    print(f"│    ... and {len(tasks_list) - 10} more")
    else:
        print("│  [PASS] Gate status and evidence are consistent.")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("3", issue_count)


def section_4_evidence_quality(emit_evidence_quality, check_evidence_quality):
    issue_count = 0
    print("\n┌─ Check 4: Evidence Quality ─────────────────────────┐")
    issue_count += emit_evidence_quality(
        release_scope.narrow("4", check_evidence_quality()))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("4", issue_count)


def section_5_protocol_compliance(check_protocol_compliance):
    issue_count = 0
    print("\n┌─ Check 5: Protocol Compliance (M8 External) ─────────┐")
    pc_issues = release_scope.narrow("5", check_protocol_compliance())
    pc_count = 0

    if not pc_issues.get("dri_applicable", True):
        # REL-108 S25 §5: a face that could not read its column discloses
        # instead of printing an unqualified PASS.
        print(f"│  [INFO] {pc_issues['dri_reason']}")
    elif pc_issues["dri_violations"]:
        pc_count += release_scope.fail_only(
            "5", "WARN", len(pc_issues["dri_violations"]))
        emit_health_issue("5", "WARN", f"{len(pc_issues['dri_violations'])} active task(s) with DRI violations:")
        for v in pc_issues["dri_violations"]:
            print(f"│    - {v['task_id']} ({v['status']}): {', '.join(v['violations'])}")
        if pc_issues.get("dri_reason"):
            print(f"│  {pc_issues['dri_reason']}")
    else:
        # R2 Q9(b) / CR1-07(b): render the data face's reason (the unread
        # count lives there); the fixed sentence is only the no-reason fallback.
        print(f"│  [PASS] {pc_issues['dri_reason'] or 'All active tasks have unique DRI.'}")



    unattributed = pc_issues.get("unattributed") or []
    if pc_issues["evidence_format"]:
        pc_count += release_scope.fail_only(
            "5", "WARN", len(pc_issues["evidence_format"]))
        emit_health_issue("5", "WARN", f"{len(pc_issues['evidence_format'])} evidence entry(ies) with missing required fields:")
        for v in pc_issues["evidence_format"][:10]:  # Limit output
            print(f"│    - {v}")
        if len(pc_issues["evidence_format"]) > 10:
            print(f"│    ... and {len(pc_issues['evidence_format']) - 10} more")
    elif not unattributed:
        # N-2 (review R5): when every remaining finding is unattributable,
        # "All evidence entries have required fields" would contradict the
        # INFO lines below — the PASS sentence is printed only when nothing
        # remains to disclose.
        print(f"│  [PASS] All evidence entries have required fields.")
    # N-4: unattributable evidence-format rows are disclosed, never silently
    # dropped (they are not counted under a scope).
    for entry in unattributed[:10]:
        print(f"│  [INFO] unattributed evidence-format entry (not counted): {entry}")
    if len(unattributed) > 10:
        print(f"│    ... and {len(unattributed) - 10} more unattributed")

    issue_count += pc_count
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("5", issue_count)


def section_6_tier_audits(check_tier_audit_completeness):
    issue_count = 0
    print("\n┌─ Check 6: Tier Audit Completeness ───────────────────┐")
    tier_result = check_tier_audit_completeness()
    if not tier_result.get("applicable", True):
        # REL-108 S25 §5 / CR0-01: render the data face's reason — an
        # unreadable or undefined face is 不适用, never a clean PASS.
        print(f"│  [INFO] {tier_result['reason']}")
    else:
        tiers_defined = len(tier_result["all_details"])
        print(f"│  Tiers defined: {tiers_defined}")
        if tier_result.get("reason"):
            print(f"│  {tier_result['reason']}")
        ta_issues = 0

        # Completed tiers WITH audit
        for detail in tier_result["completed_with_audit"]:
            print(f"│  [PASS] Tier {detail['tier_id']}: {detail['completed_count']}/{detail['task_count']} tasks completed, audit {detail['audit_evidence_id']} found.")

        # Completed tiers WITHOUT audit
        for detail in tier_result["completed_without_audit"]:
            ta_issues += 1
            issue_count += 1
            emit_health_issue("6", "WARN", f"Tier {detail['tier_id']}: {detail['completed_count']}/{detail['task_count']} tasks completed but NO audit evidence ({detail['audit_evidence_id']}).")
            for tid, status in detail["task_statuses"].items():
                print(f"│    - {tid}: {status}")

        # Incomplete tiers (informational) — the pending list comes from the
        # data face (CR0-05: no literal completion comparison on this face).
        for detail in tier_result["incomplete_tiers"]:
            pending = detail["task_count"] - detail["completed_count"]
            print(f"│  [INFO] Tier {detail['tier_id']}: {detail['completed_count']}/{detail['task_count']} completed, {pending} pending — audit not yet due.")
            for tid, status in detail["pending_tasks"].items():
                print(f"│    - {tid}: {status}")

        if ta_issues == 0 and tier_result["completed_without_audit"] == []:
            completed_tiers = len(tier_result["completed_with_audit"])
            if completed_tiers > 0:
                print(f"│  [PASS] All {completed_tiers} completed Tier(s) have audit evidence.")
            else:
                print(f"│  [PASS] No completed Tiers without audit evidence.")

    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("6", issue_count)


def section_8_risk_escalation(emit_risk_escalation, check_risk_escalation):
    issue_count = 0
    print("\n┌─ Check 8: Risk Escalation Deadline ──────────────────┐")
    issue_count += emit_risk_escalation(check_risk_escalation())
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("8", issue_count)


def section_9_task_deadlines(check_task_deadline):
    issue_count = 0
    print("\n┌─ Check 9: Task Deadline Enforcement ─────────────────┐")
    td_result = check_task_deadline()
    overdue_tasks = td_result["overdue"]
    if not td_result.get("applicable", True):
        # REL-108 S25 §5: no 计划完成 column on the current template — say so
        # instead of printing an unqualified PASS.
        print(f"│  [INFO] {td_result['reason']}")
    elif overdue_tasks:
        issue_count += len(overdue_tasks)
        reason = td_result.get("reason") or f"{len(overdue_tasks)} active task(s) with plan-complete date passed:"
        emit_health_issue("9", "WARN", f"{reason}")
        for t in overdue_tasks:
            print(f"│    - {t['task_id']} ({t['priority']}, {t['status']}): due {t['plan_complete']} ({t['days_overdue']}d overdue)")
    else:
        print(f"│  [PASS] {td_result.get('reason') or 'No active tasks with passed plan-complete dates.'}")
    print(f"│  Total active tasks checked: {td_result['total_active']}")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("9", issue_count)


def section_12_cross_references(
    product_gate_active, check_cross_references, check_exploration_sample_advisories,
    _print_product_gate_skipped,
):
    issue_count = 0
    if product_gate_active():
        print("\n┌─ Check 12: Cross-Reference Checking ────────────────┐")
        xr_result = check_cross_references()
        print(f"│  Files scanned: {xr_result['total_files_scanned']}")
        print(f"│  References extracted: {xr_result['total_refs']}")
        xr_issues = 0
        if xr_result["dangling"]:
            xr_issues += len(xr_result["dangling"])
            issue_count += len(xr_result["dangling"])
            emit_health_issue("12", "FAIL", f"{len(xr_result['dangling'])} dangling reference(s):")
            for d in xr_result["dangling"][:10]:
                print(f"│    - {d['source']}:{d['line']} -> {d['target']}")
            if len(xr_result["dangling"]) > 10:
                print(f"│    ... and {len(xr_result['dangling']) - 10} more")
        else:
            print(f"│  [PASS] No dangling references found.")
        if xr_result["deprecated"]:
            xr_issues += len(xr_result["deprecated"])
            issue_count += len(xr_result["deprecated"])
            emit_health_issue("12", "FAIL", f"{len(xr_result['deprecated'])} deprecated path(s):")
            for d in xr_result["deprecated"][:10]:
                print(f"│    - {d['source']}:{d['line']}: {d['target']} ({d['deprecated_pattern']})")
            if len(xr_result["deprecated"]) > 10:
                print(f"│    ... and {len(xr_result['deprecated']) - 10} more")
        else:
            print(f"│  [PASS] No deprecated path patterns found.")
        if xr_result["cycles"]:
            xr_issues += len(xr_result["cycles"])
            issue_count += len(xr_result["cycles"])
            emit_health_issue("12", "FAIL", f"{len(xr_result['cycles'])} circular reference(s):")
            for cycle in xr_result["cycles"]:
                print(f"│    - {' -> '.join(cycle)}")
        else:
            print(f"│  [PASS] No circular references found.")
        # FIX-432 (F-4/F-A2) / FIX-436 F-8 wording: citation/note quote-sync
        # guard; the current check_cross_references() always emits the key —
        # .get only tolerates pre-FIX-432/partial dict shapes that lack it.
        xr_quote = xr_result.get("quote_sync", [])
        if xr_quote:
            xr_issues += len(xr_quote)
            issue_count += len(xr_quote)
            emit_health_issue("12", "FAIL", f"{len(xr_quote)} quote-sync issue(s):")
            for issue in xr_quote[:10]:
                print(f"│    - {issue}")
            if len(xr_quote) > 10:
                print(f"│    ... and {len(xr_quote) - 10} more")
        else:
            print(f"│  [PASS] Citation/note quote sync clean (FIX-432 F-4/F-A2).")
        # FEAT-088 (F-A3): exploration-channel evidence-form guard sub-face.
        # Issues count toward the gate; advisories (staleness WARNs) are
        # disclosed but deliberately NOT counted — age is not breakage, and
        # counting heuristics here would be the false-alarm class the ticket
        # forbids (探活失败→降级建议输出不误报).
        xr_channels = xr_result.get("exploration_channels", {}) or {}
        xr_channel_issues = xr_channels.get("issues", [])
        if xr_channel_issues:
            xr_issues += len(xr_channel_issues)
            issue_count += len(xr_channel_issues)
            emit_health_issue("12", "WARN", f"{len(xr_channel_issues)} exploration-channel "
                  f"evidence-form issue(s) (FEAT-088 F-A3):")
            for issue in xr_channel_issues[:10]:
                print(f"│    - {issue}")
            if len(xr_channel_issues) > 10:
                print(f"│    ... and {len(xr_channel_issues) - 10} more")
        else:
            print(f"│  [PASS] Exploration-channel evidence forms clean "
                  f"(FEAT-088 F-A3; native declarations of enrolled adapters "
                  f"carry dated anchors — host-tool liveness itself is NOT "
                  f"probed, see check-exploration-channels).")
        for advisory in (xr_channels.get("advisories") or [])[:5]:
            emit_health_issue("12", "ADVISORY", f"{advisory}")
        # FIX-436 (F-B3 / DEC-317): M10.2 sample-report exploration-block
        # presence advisory — WARN-class, disclosed but deliberately NOT
        # counted (same non-blocking discipline as the advisories above).
        for advisory in check_exploration_sample_advisories():
            emit_health_issue("12", "ADVISORY", f"{advisory}")
        if xr_issues == 0:
            print(f"│  [PASS] Cross-reference graph is clean.")
    else:
        _print_product_gate_skipped("Check 12")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("12", issue_count)


def section_13_sequential_ids(check_sequential_ids, _print_sequential_id_check):
    issue_count = 0
    print("\n┌─ Check 13: Sequential ID Checking ───────────────────┐")
    si_result = release_scope.narrow("13", check_sequential_ids())
    printed = _print_sequential_id_check(si_result)
    # FIX-709 (design 3 row 13 / addendum G-3): the gap arm and the evidence
    # arm are WARN-level B findings; a scoped release gate counts neither
    # (fail_only), while the display stays WARN.  The split rides on the
    # printer's int-compatible return value (review R5 N-5: no input
    # mutation).  Any other printed count (a new arm) keeps counting.
    warn_arm = (getattr(printed, "gap_issues", 0)
                + getattr(printed, "evidence_issues", 0))
    issue_count += (int(printed) - warn_arm
                    + release_scope.fail_only("13", "WARN", warn_arm))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("13", issue_count)


def section_14_structural_validity(check_structural_validity, blocking_structural_issues):
    issue_count = 0
    print("\n┌─ Check 14: Structural Validity ──────────────────────┐")
    sv_issues = release_scope.narrow("14", check_structural_validity())
    if sv_issues:
        blocking_sv = blocking_structural_issues(sv_issues)
        issue_count += len(blocking_sv)
        warn_sv = [
            i for i in sv_issues
            if str(i.get("severity", "")).upper() in {"WARN", "WARNING"}
        ]
        label = "WARN" if warn_sv else "INFO"
        if blocking_sv:
            label = "FAIL"
        print(f"│  [{label}] {len(sv_issues)} structural issue(s) "
              f"({len(blocking_sv)} blocking):")
        for v in sv_issues[:10]:
            detail = v.get("detail", "")
            ftype = v.get("type", "unknown")
            ffile = v.get("file", "?")
            line_info = f":{v['line']}" if v.get("line") else ""
            print(f"│    - [{ftype}] {ffile}{line_info}: {detail}")
        if len(sv_issues) > 10:
            print(f"│    ... and {len(sv_issues) - 10} more")
        if not blocking_sv:
            print("│  [PASS] No actionable structural issues in current hot schema.")
    else:
        print(f"│  [PASS] All governance files have valid structure.")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("14", issue_count)


def section_25_untracked_files(check_untracked_files):
    issue_count = 0
    print("\n┌─ Check 25: Untracked Files ──────────────────────────┐")
    uf_result = release_scope.narrow("25", check_untracked_files())
    if uf_result["pass"] is None:
        print(f"│  [INFO] Skipped: could not run git ls-files.")
    elif uf_result["pass"] is True:
        print(f"│  [PASS] No untracked files found.")
    else:
        count = uf_result["untracked_count"]
        actionable_entry_files = uf_result.get("actionable_entry_files", [])
        issue_count += len(actionable_entry_files)
        if actionable_entry_files:
            # FIX-709 (design 4.2): the entry-surface face is the one guard
            # against "entry file on disk but never committed" — a release
            # content fact, so it counts as FAIL.  Ordinary scratch files
            # stay a non-counted WARN in the branch below.
            emit_health_issue("25", "FAIL", f"{count} untracked file(s) detected "
                  f"({len(actionable_entry_files)} actionable entry surface file(s)):")
        else:
            emit_health_issue("25", "WARN", f"{count} untracked file(s) detected (ordinary scratch/non-blocking):")
        # Group by directory
        by_dir = {}
        for f in uf_result["untracked_files"]:
            d = f.rsplit("/", 1)[0] if "/" in f else "(repo root)"
            by_dir.setdefault(d, []).append(f)
        for d in sorted(by_dir.keys()):
            print(f"│    {d}/")
            for fname in sorted(by_dir[d]):
                basename = fname.rsplit("/", 1)[-1] if "/" in fname else fname
                print(f"│      - {basename}")
        # Category suggestions
        if uf_result["suggest_archive"]:
            print(f"│  ── 应归档到仓库（git add）── {len(uf_result['suggest_archive'])} file(s):")
            for f in uf_result["suggest_archive"]:
                print(f"│    - {f}")
        if actionable_entry_files:
            print(f"│  ── 平台原生入口文件（actionable）── {len(actionable_entry_files)} file(s):")
            for f in actionable_entry_files:
                print(f"│    - {f}")
        if uf_result["suggest_temp_script"]:
            print(f"│  ── 可能是临时脚本，确认后归档或添加到 .gitignore ── {len(uf_result['suggest_temp_script'])} file(s):")
            for f in uf_result["suggest_temp_script"]:
                print(f"│    - {f}")
        if uf_result["suggest_manual"]:
            print(f"│  ── 需人工判断 ── {len(uf_result['suggest_manual'])} file(s):")
            for f in uf_result["suggest_manual"]:
                print(f"│    - {f}")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("25", issue_count)


def section_26_locks(check_agent_lock_consistency, lock_issue_is_blocking):
    issue_count = 0
    print("\n┌─ Check 26: Agent Lock Consistency (FIX-056) ─────────┐")
    al_result = check_agent_lock_consistency()
    al_issue_count = len(al_result.get("issues", []))
    al_blocking = [i for i in al_result.get("issues", []) if lock_issue_is_blocking(i)]
    if al_result.get("skipped"):
        print(f"│  [INFO] Skipped: {al_result['skipped']}")
    elif al_issue_count == 0:
        print(f"│  [PASS] agent-locks.json schema valid, {al_result['active_task_count']} active task(s), "
              f"{al_result['file_lock_count']} file lock(s).")
    else:
        issue_count += len(al_blocking)
        label = "WARN" if al_blocking else "INFO"
        print(f"│  [{label}] {al_issue_count} lock consistency issue(s) "
              f"({len(al_blocking)} blocking):")
        for issue in al_result["issues"]:
            severity = "BLOCKING" if lock_issue_is_blocking(issue) else "WARN"
            print(f"│    - [{severity}:{issue['type']}] {issue['detail']}")
        if al_result["active_task_count"] > 0 or al_result["file_lock_count"] > 0:
            print(f"│  State: {al_result['active_task_count']} active task(s), "
                  f"{al_result['file_lock_count']} file lock(s).")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("26", issue_count)


def section_27_archives(check_archive_integrity):
    issue_count = 0
    print("\n┌─ Check 27: Archive Integrity (SYSGAP-030) ───────────┐")
    ai_result = check_archive_integrity()
    print(f"│  Hot tasks (plan-tracker): {ai_result['hot_tasks']}")
    print(f"│  Archived tasks: {ai_result['total_archived_tasks']}")
    print(f"│  Index entries: {ai_result['index_entries']}")
    if ai_result.get("pending_archive_tasks", 0):
        print(f"│  Pending archive tasks: {ai_result['pending_archive_tasks']}")
        print(f"│  Archive triggers: {', '.join(ai_result.get('archive_triggers', [])) or 'none'}")
    if ai_result["issues"]:
        issue_count += len(ai_result["issues"])
        emit_health_issue("27", "WARN", f"{len(ai_result['issues'])} archive integrity issue(s):")
        for issue in ai_result["issues"]:
            print(f"│    - {issue}")
    else:
        archive_detail = (
            "no archive data"
            if ai_result["total_archived_tasks"] == 0
            else f"{ai_result['total_expected']} total tasks, index consistent"
        )
        print(f"│  [PASS] Archive integrity verified — {archive_detail}")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("27", issue_count)


def section_28c_hot_facts(check_hot_fact_source_consistency, _host_plugin_roots_divergent):
    issue_count = 0
    print("\n┌─ Check 28c: Hot Fact-Source Consistency (FIX-087) ───┐")
    hfs_issues = check_hot_fact_source_consistency()
    if _host_plugin_roots_divergent():
        print("│  [INFO] host mode: plugin-project expectations (0.38.0 roadmap/"
              "REQ-070~074/RISK-033/REL-013 + ### 1.0.0 依赖链) not asserted — "
              "governed object is not the plugin project (FIX-270); generic "
              "section/snapshot consistency still checked.")
    if hfs_issues:
        issue_count += len(hfs_issues)
        emit_health_issue("28c", "FAIL", f"{len(hfs_issues)} hot fact-source issue(s):")
        for issue in hfs_issues[:10]:
            print(f"│    - {issue}")
        if len(hfs_issues) > 10:
            print(f"│    ... and {len(hfs_issues) - 10} more")
    else:
        print("│  [PASS] Project configuration, release and requirement records are aligned.")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("28c", issue_count)


def section_28g_governance_context(check_governance_context):
    issue_count = 0
    print("\n┌─ Check 28g: Governance Context Discovery (FIX-112) ──┐")
    context_issues = check_governance_context()
    if context_issues:
        issue_count += len(context_issues)
        emit_health_issue("28g", "FAIL", f"{len(context_issues)} governance context issue(s):")
        for issue in context_issues[:10]:
            print(f"│    - {issue}")
        if len(context_issues) > 10:
            print(f"│    ... and {len(context_issues) - 10} more")
    else:
        print("│  [PASS] Governance context discovery is fact-based and not-found safe.")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("28g", issue_count)


def section_28s_data_size(
    check_governance_data_size, _exception_registry_error_note, _exception_note,
):
    # Advisory: guards RISK-039 governance data bloat. Inherits
    # gate_integration.fatal_on_error=false — does NOT increment issue_count.
    print("\n┌─ Check 28s: Governance Data Size (FIX-160) ─────────┐")
    gds = check_governance_data_size()
    if gds.get("error"):
        print(f"│  [SKIP] {gds['error']}")
    elif not gds.get("enabled", False):
        print(f"│  [INFO] disabled — {gds.get('note','')}")
    else:
        s = gds["summary"]
        print(f"│  governance files: {s['errors']} ERROR, {s['warnings']} WARN")
        # FEAT-075 R0 F-2: file-level registry errors disclosed once (first
        # finding line); "" when clean — output unchanged.
        gds_err = _exception_registry_error_note()
        gds_err_shown = not gds_err
        for f in gds["findings"][:8]:
            b = f.get("bytes", 0)
            # FEAT-075: annotation-only exception suffix (原始 FAIL 与真实
            # 字节照报; no registry → line identical to pre-FEAT-075).
            gds_note = _exception_note("governance_data_size", f.get('path',''),
                                       f.get('severity'), bytes_value=b)
            if not gds_err_shown:
                gds_note += ("  " if gds_note else "") + gds_err
                gds_err_shown = True
            print(f"│    [{f['severity']}] {f.get('path','')} {b} bytes ({b/1024:.1f} KB){gds_note}".rstrip())
        if (s["errors"] or s["warnings"]):
            print("│  (advisory — fatal_on_error=false; does not block release)")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("28s", 0)


def section_35_snapshot_freshness(check_snapshot_freshness):
    issue_count = 0
    # Timeline watchdog for the AUDIT-145 "snapshot frozen while governance
    # keeps moving" blind spot (tv/router zero-update cases). S1a missing/
    # unparseable session_date → WARN (fail-safe). S1b snapshot < latest
    # .governance/ commit → WARN (gradual). S1c AND double threshold
    # (age ≥ 7d AND lag ≥ 10 commits) → FAIL. S1d no snapshot → no-verdict.
    # No .governance/ commit baseline (untracked/unversioned) → secondary
    # plan-tracker/evidence-log mtime, FAIL impossible (fail-safe WARN cap);
    # snapshot predating the .governance history (adoption edge) → WARN.
    # Orthogonal to Check 28c (vs latest published release) and Check 34
    # (recommendation closure) — independent judgement, no swallowing.
    print("\n┌─ Check 35: Snapshot Freshness (FIX-268) ─────────────┐")
    cr35 = check_snapshot_freshness()
    st35 = cr35["stats"]
    baseline = st35["commit_date"] or st35["mtime_date"] or "none"
    lag = "—" if st35["lag_commits"] is None else str(st35["lag_commits"])
    age = "—" if st35["age_days"] is None else f"{st35['age_days']}d"
    print(f"│  Snapshot: {st35['session_date'] or '—'} (age: {age}; "
          f"baseline: {baseline}; commit lag: {lag})")
    if st35.get("line_count") is not None:
        print(f"│  Lines: {st35['line_count']} / {st35.get('line_budget')} "
              f"(D7 one-screen pointer page; over by {max(0, st35['line_count'] - st35.get('line_budget', 50))})")
    print(f"│  Verdict: {cr35['verdict']}")
    if cr35["violations"]:
        issue_count += len(cr35["violations"])
        emit_health_issue("35", "FAIL", f"{len(cr35['violations'])} violation(s):")
        for v in cr35["violations"][:8]:
            print(f"│    - [{v['rule']}] {v['reason']}")
    elif cr35["warnings"]:
        emit_health_issue("35", "WARN", f"{len(cr35['warnings'])} warning(s):")
        for w in cr35["warnings"][:8]:
            print(f"│    - [{w['rule']}] {w['reason']}")
    else:
        print(f"│  [{cr35['verdict']}] {cr35['reason']}")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("35", issue_count)


def section_36_risk_mitigation(
    emit_risk_mitigation_closure, check_risk_mitigation_closure_with_archive,
):
    issue_count = 0
    print("\n┌─ Check 36: Risk Mitigation Closure (FIX-265) ───────┐")
    issue_count += emit_risk_mitigation_closure(
        release_scope.narrow("36", check_risk_mitigation_closure_with_archive()))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("36", issue_count)


def section_43_question_channel(root, args):
    print("\n┌─ Check 43: question_channel ──────────────────────────┐")
    if getattr(args, "quick", False):
        print("│  [SKIP] Check 43 仅在完整检查运行")
        print("└──────────────────────────────────────────────────────┘")
        return release_scope.finalise("43", 0)

    from checks.question_checks import check_question_channel

    failures, warnings = check_question_channel(root)
    issue_count = 0
    for finding in failures:
        emit_health_issue("43", "FAIL", f"{finding}")
        issue_count += 1
    for finding in warnings:
        emit_health_issue("43", "WARN", f"{finding}")
    if not failures and not warnings:
        print("│  [PASS] 待裁决事项及决定回指符合检查条件")
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("43", issue_count)

def section_44_citation_origin(root, args):
    """Check 44 — FAIL posture since FEAT-152 / D6 (design §7.5).

    Violations (rows dated after the FAIL date) are counted into the engine
    counter; WARN-window findings (rows written while the posture was WARN) are
    disclosed without counting. Check 44 is class B, so an active release-gate
    scope narrows the result to this release's tasks BEFORE the stats,
    findings and issue_count are rendered and counted (FEAT-152 R0 P1-1). The
    single ``return`` at the end keeps the AST-measured
    ``ADVISORY_SEGMENTS`` judgment honest: the counter is augmented
    (``issue_count +=``) on the violation path.
    """
    print()
    print("┌─ Check 44: Citation Origin ──────────────────────────┐")
    issue_count = 0
    if getattr(args, "quick", False):
        print("│  [SKIP] Check 44 仅在完整检查运行")
        print("└──────────────────────────────────────────────────────┘")
    else:
        from checks.citation_domain import check_citation_origin
        result = release_scope.narrow("44", check_citation_origin(root))
        stats = result["stats"]
        print(f"│  posture: {result['posture']} | FAIL window (after {result['fail_date']}): "
              f"{stats['fail_rows']} row(s) | WARN window ({result['effective_date']} < date <= "
              f"{result['fail_date']}): {stats['warn_window_rows']} row(s) | references: "
              f"{stats['references']} | passed: {stats['passed']} | violations: "
              f"{stats['violations']} | WARN-window findings: {stats['warnings']} | "
              f"historical skipped: {stats['skipped_historical']} | no-date skipped: "
              f"{stats['skipped_no_date']}")
        findings = result.get("findings") or []
        violations = [f for f in findings if f.get("window", "fail") == "fail"]
        warnings = [f for f in findings if f.get("window") == "warn"]
        if violations:
            issue_count += result.get("issue_count", len(violations))
            emit_health_issue(
                "44", "FAIL",
                f"{len(violations)} citation origin violation(s) — rows after "
                f"{result['fail_date']} must cite originals by id + line fingerprint "
                f"(design §7.5; FAIL since 0.105.0 D6):")
            for finding in violations[:8]:
                fingerprint = finding.get("fingerprint") or "-"
                token = finding.get("token")
                suffix = f" token={token}" if token else ""
                task = f" task={finding['task_id']}" if finding.get("task_id") else ""
                print(f"│    - {finding['path']}:{finding['line']}{task} "
                      f"[{finding['reason']}] {finding['target']} "
                      f"sha256={fingerprint}{suffix}")
            if len(violations) > 8:
                print(f"│    ... and {len(violations) - 8} more violations")
        if warnings:
            emit_health_issue(
                "44", "WARN",
                f"{len(warnings)} citation origin finding(s) in the WARN window "
                f"(rows written up to {result['fail_date']} under the 0.104.0 WARN "
                f"posture; disclosed, not counted):")
            for finding in warnings[:8]:
                fingerprint = finding.get("fingerprint") or "-"
                token = finding.get("token")
                suffix = f" token={token}" if token else ""
                print(f"│    - {finding['path']}:{finding['line']} "
                      f"[{finding['reason']}] {finding['target']} "
                      f"sha256={fingerprint}{suffix}")
            if len(warnings) > 8:
                print(f"│    ... and {len(warnings) - 8} more")
        if not findings:
            print("│  [PASS] FAIL 窗口内新增行引用原件均符合引用文法与指纹校验")
        print(f"│  {result.get('boundary', '')}")
        print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("44", issue_count)


def section_45_external_evidence_body(root, args):
    """Check 45 — D11a external evidence body existence & fingerprint.

    FAIL-window findings (rows dated after the effective date, plus
    undated/bad-date pointer rows fail-closed) are counted; historical
    notifications and reverse-reconciliation WARNs are disclosed without
    counting.  Class B: the result is narrowed to this release's tasks
    BEFORE rendering/counting (Check 44 precedent).  Display truncation is
    applied here only; counts use the full narrowed issue_count/stats.
    """
    print()
    print("┌─ Check 45: External Evidence Body Existence & Fingerprint ──┐")
    from checks.evidence_body_domain import check_external_evidence_body
    issue_count = 0
    result = release_scope.narrow("45", check_external_evidence_body(root))
    stats = result["stats"]
    print("│  posture: {0} | effective date: {1} | pointer rows: {2} | "
          "pointers: {3} | verified: {4} | missing: {5} | "
          "fingerprint mismatch: {6} | invalid: {7} | unreferenced: {8} | "
          "historical rows: {9}".format(
              result["posture"], result["effective_date"],
              stats["pointer_rows"], stats["pointers"], stats["verified"],
              stats["missing"], stats["fingerprint_mismatch"],
              stats["invalid"], stats["unreferenced_artifacts"],
              stats["historical_rows"]))
    findings = result.get("findings") or []
    failing = [item for item in findings if item.get("window") == "fail"]
    historical = [item for item in findings if item.get("window") != "fail"]
    counted = result.get("issue_count", len(failing))
    if counted:
        issue_count += counted
        emit_health_issue(
            "45", "FAIL",
            "{0} external evidence body violation(s) — pointed body file "
            "missing or fingerprint mismatch (rows after {1} or undated):".format(
                counted, result["effective_date"]))
        shown = failing[:8]
        for finding in shown:
            print("│    - {0}:{1} {2} [{3}] {4}".format(
                finding["path"], finding["line"], finding["id"],
                finding["status"], finding["pointer"]))
        if counted > len(shown):
            print("│    ... and {0} more violations".format(counted - len(shown)))
    if historical:
        emit_health_issue(
            "45", "WARN",
            "{0} historical external-body finding(s) disclosed, not "
            "counted:".format(len(historical)))
        for finding in historical[:8]:
            print("│    - {0}:{1} {2} [{3}] {4}".format(
                finding["path"], finding["line"], finding["id"],
                finding["status"], finding["pointer"]))
        if len(historical) > 8:
            print("│    ... and {0} more historical findings".format(
                len(historical) - 8))
    unreferenced = result.get("unreferenced") or []
    if unreferenced:
        emit_health_issue(
            "45", "WARN",
            "{0} unreferenced artifact file(s) under materials/*/artifacts/ "
            "(reverse reconciliation — report only, never delete):".format(
                len(unreferenced)))
        for item in unreferenced[:8]:
            print("│    - {0}".format(item["path"]))
        if len(unreferenced) > 8:
            print("│    ... and {0} more unreferenced artifacts".format(
                len(unreferenced) - 8))
    if not findings and not unreferenced:
        print("│  [PASS] 外置正文均存在且指纹一致；无未引用正文文件")
    print("│  {0}".format(result.get("boundary", "")))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("45", issue_count)


def section_46_closeout_consistency(root, args):
    """Check 46 — D8 closeout consistency (design §10.4 / §10.1 D8).

    Blocks closeout (daily full check counts FAIL; do not start the next
    version) and does NOT block release sign-off: class C in
    ``release_gate_classes`` is zeroed by ``release_scope.finalise`` under an
    active release scope.  Applicability follows G5: a lone register or no
    closeout material yields NOT_APPLICABLE so development-time daily
    ``check-governance`` runs do not false-FAIL.
    """
    print()
    print("┌─ Check 46: Closeout Consistency ─────────────────────┐")
    issue_count = 0

    def _fallback_finding(code, detail):
        return {"code": code, "severity": "FAIL", "detail": detail}

    try:
        from checks.closeout_domain import check_closeout_consistency
        result = check_closeout_consistency(root)
    except Exception as exc:  # fail-closed: never a silent PASS
        result = {
            "applicability": "applicable",
            "reason": "check error",
            "files": {},
            "findings": [_fallback_finding(
                "check_error", "%s: %s" % (type(exc).__name__, exc))],
            "info": [],
            "stats": {},
            "hard_excluded_temp_files": [],
            "boundary": "",
        }
    if result.get("applicability") != "applicable":
        print("│  [INFO] 收尾一致性未适用：{0}".format(result.get("reason", "")))
    else:
        stats = result.get("stats") or {}
        print("│  version: {0} | register: {1} | closeout receipt: {2} | "
              "cleanup receipt: {3} | target comparison: {4}".format(
                  result.get("version"),
                  (result.get("files") or {}).get("register") or "-",
                  (result.get("files") or {}).get("closeout_receipt") or "-",
                  (result.get("files") or {}).get("cleanup_receipt") or "-",
                  (result.get("files") or {}).get("target_comparison") or "-"))
        print("│  round branches: {0} | residual branch refs: {1} | "
              "unmerged without disposition: {2} | registered temp residual: {3} | "
              "hard-excluded temp files: {4} | target readings: {5}/{6} "
              "evidence verified".format(
                  stats.get("round_branch_register_count", 0),
                  stats.get("residual_branch_refs", 0),
                  stats.get("unmerged_without_disposition", 0),
                  stats.get("registered_temp_residual", 0),
                  stats.get("hard_excluded_temp_files", 0),
                  stats.get("target_evidence_verified", 0),
                  stats.get("target_evidence", 0)))
        findings = result.get("findings") or []
        if findings:
            issue_count += len(findings)
            emit_health_issue(
                "46", "FAIL",
                "{0} closeout consistency issue(s) — blocks closeout, not "
                "release signoff:".format(len(findings)))
            for finding in findings[:8]:
                print("│    - [{0}] {1}".format(
                    finding.get("code"), finding.get("detail")))
            if len(findings) > 8:
                print("│    ... and {0} more".format(len(findings) - 8))
        else:
            print("│  [PASS] 收尾清单、回执、分支/临时残留、目标对照与"
                  "硬排除临时文件核对一致")
        for line in (result.get("info") or [])[:8]:
            print("│  [INFO] {0}".format(line))
        hard_files = result.get("hard_excluded_temp_files") or []
        if hard_files:
            print("│  [LIST-ONLY] 硬排除内本轮临时文件（只列清单、不删除；"
                  "由协调者人工清理）: {0}".format(
                      ", ".join(item.get("path", "?") for item in hard_files[:8])
                      + (" ..." if len(hard_files) > 8 else "")))
        print("│  {0}".format(result.get("boundary", "")))
    print("└──────────────────────────────────────────────────────┘")
    return release_scope.finalise("46", issue_count)
