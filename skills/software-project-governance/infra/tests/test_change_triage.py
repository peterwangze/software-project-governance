"""Unit tests for infra/change_triage.py + Check 32 — FIX-237.4 / ADR-017 §4.4.

Covers the mandatory change-control triage for product-code task intake:

  - Four-step analysis: dependency (task-priority-analysis snapshot with
    unknown-dep fail-closed + cycle detection), priority determination
    (P0/P1/P2 with in-flight + version-chain context), conflict check
    (same-file overlap with in-flight tasks), version adaptation
    (target version vs current / planned-next).
  - Fifth step (FIX-271 / AUDIT-146 §7.2 R2): execution side-effect
    declaration — outside-repo side-effect signals in files / rationale /
    acceptance MUST be declared (``--side-effects``); user-real-environment
    signals auto-attach the R1 (one-of-three) review condition; undeclared
    detectable side effects record a WARN issue (advisory, never silent).
  - Machine triage record (`.governance/change-triage/{TASK_ID}.json`
    containing the tool-output snapshot) + evidence-log row.
  - Fail-closed intake: unknown task-family dep / invalid priority / empty
    files / stale version / invalid task id produce NO record.
  - Check 32 (checks.triage_domain.check_change_triage): CLI wiring, record
    validity, and post-normalization product-code tasks without a triage
    record are FAIL; historical and quick-lane (.governance/-only) tasks are
    exempt.
  - CLI subprocess: `change-triage` runs the four steps and writes the
    record; fail-closed inputs exit 2.
  - FEAT-013 (RISK-046 root cause): dispatch-lock write API
    (acquire_dispatch_locks + agent-locks-acquire CLI) — pre-write path
    existence validation, expected_new pre-created-file exemption,
    same-day change-triage files cross-check (WARN-disclosed mismatch),
    Check 26 optional-boolean expected_new schema sync + FEAT-011 write
    guard consumption.
  - FEAT-111 (DEC-377④): prior-art intake gate — design/research task
    families (FEAT/DESIGN/RESEARCH/AUDIT, derived from the repo's
    task-family vocabulary) MUST carry an external-input face
    (precedent/competitor/external evidence) at triage; missing or
    placeholder values are rejected fail-closed (exit 2, zero writes);
    execution families are exempt with ``prior_art_required=false``
    disclosure. Check 32 record validity enforces the same face for
    post-boundary design/research records.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_change_triage.py -v
"""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import change_triage as ct  # noqa: E402
from checks import triage_domain as td  # noqa: E402


# ─── Fixtures ────────────────────────────────────────────────────────────────
#
# Compact plan-tracker with a version roadmap (0.73.0/0.74.0 released,
# 0.75.0 planned) and a 7-col priority table:
#   FIX-100 : ✅ completed, no deps                        → completed
#   FIX-101 : ⏳ pending, no deps                          → unblocked
#   FIX-102 : ⏳ pending, dep on FIX-100 (✅)               → in-flight product task
_FIXTURE_TRACKER = """\
# Plan Tracker

## 版本规划

### 版本路线图

| 版本 | 状态 | 预计日期 | 核心范围 |
|------|------|---------|---------|
| **0.73.0** | **已发布** | 2026-08-02 | baseline |
| **0.74.0** | **已发布** | 2026-08+ | FIX-237/238 |
| **0.75.0** | **规划** | 2026-08+ | FIX-253/254 |

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-100 | done task | — | 0.72.0 | closed | ✅ 完成 |
| **P2** | FIX-101 | pending no deps | — | 0.73.0 | open | ⏳ 待执行 |
| **P1** | FIX-102 | in-flight product task | FIX-100✅ | 0.73.0 | open | ⏳ 待执行 |
"""


# Fixture (FIX-251): the headerless ``### 最近完成（本会话提交窗口）`` window —
# a 7-col task table with NO header row, exactly like the live plan-tracker.
# A triage dependency that resolves to one of these window tasks must NOT be
# rejected as unknown-dep (fail-closed) once the parser sees the window.
_FIXTURE_TRACKER_WITH_WINDOW = _FIXTURE_TRACKER + """\
### 最近完成（本会话提交窗口）

| **P2** | FIX-244 | archive --project-root fail-closed 校验 | FIX-242, FIX-243 | 未规划版本 | product code | ✅ 完成 (2026-08-06) |
| **P2** | FIX-247 | 观察项债务包——FIX-237/238 遗留处置 | FIX-237✅, FIX-238✅ | 未规划版本 | product code | ✅ 完成 (2026-08-16) |
> 历史提交窗口已归档。
"""


# Fixture (FIX-250 P3-1 / FIX-248 R0): a roadmap table followed by several
# non-roadmap tables (优先级一览 / 检查项 / 里程碑 / 需求ID). The parser must
# STOP at the first non-version row after the roadmap table — these trailing
# tables must never leak into version_chain.
_FIXTURE_ROADMAP_WITH_TRAILING_TABLES = """\
# Plan Tracker

## 版本规划

### 版本路线图

| 版本 | 状态 | 预计日期 | 核心范围 |
|------|------|---------|---------|
| **0.66.1** | **已发布** | 2026-06-01 | baseline |
| **0.66.2** | **规划** | 2026-06+ | fix |
| **0.73.0** | **已发布** | 2026-08-02 | baseline |
| **0.74.0** | **已发布** | 2026-08+ | FIX-237/238 |
| **0.75.0** | **规划** | 2026-08+ | FIX-253/254 |

### 优先级一览

| 优先级 | ID | 事项 | 依赖 |
|--------|----|------|------|
| P1 | FIX-100 | done | — |
| P2 | FIX-101 | pending | — |

### 检查项

| 检查项 | 结果 |
|--------|------|
| lint | ✅ |
| coverage | ✅ |

### 里程碑

| 里程碑 | 日期 |
|--------|------|
| M1 | 2026-08 |

### 需求ID

| 需求ID | 状态 |
|--------|------|
| REQ-001 | 完成 |
| REQ-002 | 规划 |
"""


def _record(task_id="FIX-102", files=None, priority="P1"):
    return {
        "schema_version": 1,
        "task_id": task_id,
        "priority": priority,
        "target_version": "0.73.0",
        "depends_on": ["FIX-100"],
        "files": files or ["skills/software-project-governance/infra/x.py"],
        "analysis": {
            "dependency": {"unknown_deps": [], "blocked_by": []},
            "priority_context": {"proposed": priority},
            "conflicts": [],
            "version": {"ok": True, "issues": []},
        },
        "snapshot": {
            "tool": "task-priority-analysis",
            "module_version": "0.71.0",
            "report_json": {"total": 3, "cycle_warning": False},
            "report_text": "# Task Priority Analysis\\n",
        },
    }


def _governance_dir(tmpdir):
    gov = Path(tmpdir) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text(
        "# Evidence Log\n\n", encoding="utf-8")
    return gov


class DependencyAnalysisTests(unittest.TestCase):
    """Step a — task-priority-analysis snapshot + fail-closed dependency rules."""

    def test_split_dep_ids_drops_cross_entity_refs(self):
        self.assertEqual(
            ct.split_dep_ids("RISK-039, DEC-090; FIX-100, REVIEW-FIX-100"),
            ["FIX-100"],
        )

    def test_unknown_task_family_dep_fails_closed(self):
        analysis = ct.run_dependency_analysis(_FIXTURE_TRACKER, ["FIX-999"])
        self.assertEqual(analysis["unknown_deps"], ["FIX-999"])

    def test_dep_on_recent_window_task_is_not_unknown(self):
        """FIX-251: a dependency that resolves to a task inside the headerless
        「最近完成」 window sub-section must NOT be reported as unknown (it was
        before — the window table was invisible to the parser) and, being a
        completed task, must not block the new triage either."""
        analysis = ct.run_dependency_analysis(
            _FIXTURE_TRACKER_WITH_WINDOW, ["FIX-247"])
        self.assertEqual(analysis["unknown_deps"], [])
        self.assertNotIn("FIX-247", analysis["blocked_by"])
        # The window task is now part of the same DAG as the priority table.
        self.assertIn("FIX-247", analysis["snapshot"]["report_json"]["completed"])

    def test_blocked_by_incomplete_dep(self):
        analysis = ct.run_dependency_analysis(_FIXTURE_TRACKER, ["FIX-102"])
        self.assertIn("FIX-102", analysis["blocked_by"])
        self.assertEqual(analysis["unknown_deps"], [])

    def test_snapshot_carries_tool_output_json_and_text(self):
        analysis = ct.run_dependency_analysis(_FIXTURE_TRACKER, [])
        snap = analysis["snapshot"]
        self.assertEqual(snap["tool"], "task-priority-analysis")
        self.assertIn("cycle_warning", snap["report_json"])
        self.assertIn("Unblocked", snap["report_text"])

    def test_existing_cycle_surfaces_as_warning(self):
        tracker = _FIXTURE_TRACKER.replace(
            "| **P1** | FIX-102 | in-flight product task | FIX-100✅ |",
            "| **P1** | FIX-102 | in-flight product task | FIX-101 |",
        )
        tracker = tracker.replace(
            "| **P2** | FIX-101 | pending no deps | — |",
            "| **P2** | FIX-101 | pending no deps | FIX-102 |",
        )
        analysis = ct.run_dependency_analysis(tracker, [])
        self.assertTrue(analysis["cycle_warning"])
        self.assertTrue(analysis["cycles"])

    def test_new_task_that_would_create_cycle_is_detected(self):
        # FIX-102 depends on FIX-100; triaging FIX-100 with dep FIX-102
        # would close the loop FIX-100 -> FIX-102 -> FIX-100.
        analysis = ct.run_dependency_analysis(
            _FIXTURE_TRACKER, ["FIX-102"], task_id="FIX-100")
        self.assertTrue(analysis["new_task_cycle"])


class ArchiveResolvedDepTests(unittest.TestCase):
    """FIX-341 — hot-miss dependency IDs resolve via the archive index.

    The archived-completed ID set is INJECTED (pure analysis, no I/O here);
    :func:`ct.run_triage` owns the index read. Fail-closed baseline: without
    the set (or on an index miss) the dep stays unknown.
    """

    def test_archived_completed_dep_resolves_not_unknown(self):
        analysis = ct.run_dependency_analysis(
            _FIXTURE_TRACKER, ["REL-076"],
            archive_completed_ids=frozenset({"REL-076"}))
        self.assertEqual(analysis["unknown_deps"], [])
        self.assertEqual(analysis["blocked_by"], [])
        self.assertEqual(analysis["archive_resolved_deps"], ["REL-076"])

    def test_index_miss_still_unknown_fail_closed(self):
        analysis = ct.run_dependency_analysis(
            _FIXTURE_TRACKER, ["FIX-171"],
            archive_completed_ids=frozenset({"REL-076"}))
        self.assertEqual(analysis["unknown_deps"], ["FIX-171"])
        self.assertEqual(analysis["archive_resolved_deps"], [])

    def test_no_archive_arg_keeps_baseline(self):
        analysis = ct.run_dependency_analysis(_FIXTURE_TRACKER, ["FIX-999"])
        self.assertEqual(analysis["unknown_deps"], ["FIX-999"])
        self.assertEqual(analysis["archive_resolved_deps"], [])

    def test_hot_incomplete_dep_still_blocks_even_if_archived_set_has_it(self):
        # A hot non-✅ row is authoritative: the archive set only resolves
        # IDs with NO hot row.
        analysis = ct.run_dependency_analysis(
            _FIXTURE_TRACKER, ["FIX-102"],
            archive_completed_ids=frozenset({"FIX-102"}))
        self.assertIn("FIX-102", analysis["blocked_by"])
        self.assertEqual(analysis["archive_resolved_deps"], [])


class PriorityAndVersionTests(unittest.TestCase):
    """Steps b + d — priority determination and version adaptation."""

    def test_priority_context_counts_in_flight_and_parses_chain(self):
        ctx = ct.analyze_priority_context(_FIXTURE_TRACKER, "P2")
        self.assertEqual(ctx["proposed"], "P2")
        self.assertEqual(ctx["in_flight"]["P1"], 1)  # FIX-102
        self.assertEqual(ctx["in_flight"]["P2"], 1)  # FIX-101
        self.assertEqual(ctx["version_chain"][1]["version"], "0.74.0")

    def test_priority_context_rejects_invalid_priority(self):
        with self.assertRaises(ValueError):
            ct.analyze_priority_context(_FIXTURE_TRACKER, "P4")

    def test_parse_version_chain_strips_markdown(self):
        chain = ct.parse_version_chain(_FIXTURE_TRACKER)
        self.assertEqual(chain[0]["version"], "0.73.0")
        self.assertIn("已发布", chain[0]["status"])
        self.assertEqual(chain[2]["version"], "0.75.0")
        self.assertEqual(chain[2]["status"].strip(), "规划")

    def test_parse_version_chain_stops_at_trailing_non_version_tables(self):
        """FIX-250 (FIX-248 R0 P3-1): the roadmap table ends at the first
        non-version row — trailing tables (优先级一览/检查项/里程碑/需求ID)
        must not leak into version_chain."""
        chain = ct.parse_version_chain(_FIXTURE_ROADMAP_WITH_TRAILING_TABLES)
        versions = [row["version"] for row in chain]
        self.assertEqual(
            versions, ["0.66.1", "0.66.2", "0.73.0", "0.74.0", "0.75.0"])
        for row in chain:
            self.assertRegex(row["version"], r"^\d+\.\d+")

    def test_version_older_than_current_is_error(self):
        result = ct.validate_version(
            "0.73.0", current_version="0.74.0",
            version_chain=[{"version": "0.74.0", "status": "规划"}])
        self.assertFalse(result["ok"])
        self.assertTrue(any("低于当前版本" in i for i in result["issues"]))

    def test_version_matching_planned_next_ok(self):
        result = ct.validate_version(
            "0.73.0", current_version="0.72.0",
            version_chain=[{"version": "0.73.0", "status": "规划"}])
        self.assertTrue(result["ok"])
        self.assertEqual(result["planned_next"], "0.73.0")

    def test_invalid_version_format_is_error(self):
        result = ct.validate_version(
            "not-a-version", current_version="0.72.0", version_chain=[])
        self.assertFalse(result["ok"])

    def test_unversioned_is_allowed(self):
        result = ct.validate_version(
            "未规划版本", current_version="0.72.0", version_chain=[])
        self.assertTrue(result["ok"])


class ConflictCheckTests(unittest.TestCase):
    """Step c — same-file conflict with in-flight tasks."""

    def test_overlap_with_in_flight_record_is_conflict(self):
        conflicts = ct.check_conflicts(
            ["skills/software-project-governance/infra/x.py"],
            [_record(files=["skills/software-project-governance/infra/x.py"])],
            completed_ids={"FIX-100"},
        )
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["task_id"], "FIX-102")

    def test_completed_task_record_is_not_conflict(self):
        conflicts = ct.check_conflicts(
            ["skills/software-project-governance/infra/x.py"],
            [_record(task_id="FIX-100",
                     files=["skills/software-project-governance/infra/x.py"])],
            completed_ids={"FIX-100"},
        )
        self.assertEqual(conflicts, [])

    def test_no_overlap_no_conflict(self):
        conflicts = ct.check_conflicts(
            ["skills/software-project-governance/infra/other.py"],
            [_record()],
            completed_ids=set(),
        )
        self.assertEqual(conflicts, [])


class SideEffectAnalysisTests(unittest.TestCase):
    """Step e (FIX-271 / AUDIT-146 §7.2 R2) — pure analysis of execution
    side-effect signals in triage inputs (files / rationale / acceptance)."""

    def test_repo_files_and_clean_text_detect_nothing(self):
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            reason="TDD fixture", acceptance="单元测试通过")
        self.assertFalse(result["detected"])
        self.assertFalse(result["touches_real_env"])
        self.assertFalse(result["requires_r1"])
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["review_conditions"], [])

    def test_real_env_acceptance_wording_touches_real_env(self):
        """R5-banned unqualified wording（真实安装/真实环境）in acceptance
        MUST be classified as a user-real-environment side effect."""
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="测试 profile 真实安装冒烟通过")
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(result["requires_r1"])
        self.assertTrue(any("R1" in c for c in result["review_conditions"]))

    def test_paired_heading_references_do_not_claim_real_environment_work(self):
        for text in (
                "按模板中的「真实环境任务」标题检查文档",
                "核对“真实环境任务”一节",
                "核对「真实环境任务」一节的标题",
                '核对 "真实环境任务" 小节',
                "核对 `## 真实环境任务`",
                "「用户真实环境操作防护」"):
            with self.subTest(text=text):
                result = ct.analyze_side_effects(files=["docs/notes.md"], acceptance=text)
                self.assertFalse(result["detected"])
                self.assertFalse(result["requires_r1"])
                self.assertEqual(result["issues"], [])

    def test_heading_filter_preserves_operation_and_path_signals(self):
        for text in (
                "执行「真实环境任务」",
                "执行「真实环境任务」一节中的步骤",
                "按约定执行模板中的「真实环境任务」一节",
                "卸载 `## 真实环境任务`",
                "运行安装器，核对「真实环境任务」一节",
                "按「真实环境任务」一节执行卸载",
                "参见「真实环境任务」一节，随后执行卸载",
                "按 `## 真实环境任务` 执行卸载",
                "通过「真实环境任务」小节交叉核对，并在真实环境运行",
                "复验「在真实环境运行安装器」",
                "目标为 `$DSH_HOME/profile`",
                "输入含未配对标题「真实环境任务"):
            with self.subTest(text=text):
                result = ct.analyze_side_effects(
                    files=["docs/notes.md"], acceptance=text,
                    declared="说明操作面及影响范围")
                self.assertTrue(result["detected"])
                self.assertTrue(result["requires_r1"])
                self.assertEqual(result["issues"], [])

    def test_isolated_smoke_wording_is_outside_repo_but_not_real_env(self):
        """R5 standard wording（隔离环境安装冒烟+临时目录重定向）is compliant:
        installer execution IS an outside-repo side effect (declaration
        required) but is NOT a user-real-environment touch (no R1)."""
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="隔离环境安装冒烟（环境变量重定向至临时目录）通过")
        self.assertTrue(result["detected"])
        self.assertFalse(result["touches_real_env"])
        self.assertFalse(result["requires_r1"])

    def test_outside_repo_file_targets_detected(self):
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py",
                   "~/.dsh/config.json"],
            reason="r")
        self.assertTrue(result["detected"])
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(any("仓库外" in b or "真实环境" in b
                            for b in result["blast_radius"]))

    def test_absolute_path_outside_repo_detected(self):
        result = ct.analyze_side_effects(
            files=["C:\\Users\\peter\\.dsh\\settings.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertTrue(result["touches_real_env"])

    def test_network_publish_wording_detected(self):
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            reason="完成后 npm publish 发布到 registry")
        self.assertTrue(result["detected"])

    def test_undeclared_detection_records_warn_issue(self):
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="真实环境安装验证")
        self.assertTrue(any(i.startswith("WARN") for i in result["issues"]))

    def test_declared_side_effect_removes_undeclared_warn(self):
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="真实环境安装验证",
            declared="安装器写入 $DSH_HOME 下 profile；爆炸半径=用户 DSH 配置目录")
        self.assertFalse(any("声明缺失" in i for i in result["issues"]))
        # Declaration satisfies the declaration duty — but a real-env touch
        # still auto-attaches the R1 review condition (R2 second clause).
        self.assertTrue(result["requires_r1"])

    # ─── FIX-273 (FIX-271 CODE R0 P2-1/P2-2/P3-2/P3-3) boundary cases ──────

    def test_dotdot_escape_file_target_detected(self):
        r"""P3-3: a `../` parent-escape file target (the `\.\.` regex branch)
        is an outside-repo side effect — NOT a user real-environment touch."""
        result = ct.analyze_side_effects(
            files=["../outside/config.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertFalse(result["touches_real_env"])
        self.assertFalse(result["requires_r1"])
        self.assertTrue(any("仓库外" in b for b in result["blast_radius"]))

    def test_single_backslash_root_path_detected(self):
        r"""P2-1: a single-backslash root path (`\server\share\x.json`,
        drive-relative root form) is an outside-repo file target. Both the
        raw form (the new `\\` branch) and the normalized form (`/server/...`,
        `/` branch) participate in the outside-repo judgement."""
        result = ct.analyze_side_effects(
            files=["\\server\\share\\config.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertFalse(result["touches_real_env"])
        self.assertTrue(any("仓库外" in b for b in result["blast_radius"]))

    def test_unc_path_detected_but_not_real_env(self):
        r"""P2-1: a UNC path (`\\server\share\x.json`) is an outside-repo
        target — but it is a network share, NOT the user's home tree, so
        the R1 review condition MUST NOT be attached."""
        result = ct.analyze_side_effects(
            files=["\\\\server\\share\\config.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertFalse(result["touches_real_env"])
        self.assertFalse(result["requires_r1"])
        self.assertEqual(result["review_conditions"], [])
        self.assertTrue(any("仓库外" in b for b in result["blast_radius"]))

    def test_percent_userprofile_file_target_detected(self):
        """P3-3: a `%USERPROFILE%` env-var FILE target is an outside-repo
        side effect AND a user real-environment touch (R1 condition)."""
        result = ct.analyze_side_effects(
            files=["%USERPROFILE%\\config.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(result["requires_r1"])
        self.assertTrue(any("真实环境" in b for b in result["blast_radius"]))

    def test_normalized_backslash_root_participates_in_judgement(self):
        r"""P2-1: the normalized path participates in the outside-repo
        judgement (the old code matched ONLY the raw string). `\Users\...`
        raw matches the new `\\` branch AND its normalized `/Users/...` hits
        the `/` branch — a dual check mirroring the existing real-env dual
        search, so no form of the same path escapes classification."""
        result = ct.analyze_side_effects(
            files=["\\Users\\peter\\config.json"], reason="r")
        self.assertTrue(result["detected"])
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(any("真实环境" in b for b in result["blast_radius"]))

    def test_backslash_separated_repo_file_not_flagged(self):
        r"""P2-1 negative guard: a repo-internal file written with Windows
        separators (`skills\...\x.py`) normalizes to a repo-relative path and
        MUST NOT be classified as an outside-repo side effect."""
        result = ct.analyze_side_effects(
            files=["skills\\software-project-governance\\infra\\x.py"],
            reason="TDD fixture")
        self.assertFalse(result["detected"])
        self.assertFalse(result["touches_real_env"])

    def test_real_env_text_re_ignores_case(self):
        """P3-2: `_REAL_ENV_TEXT_RE` carries IGNORECASE (matching the
        file-side `_REAL_ENV_FILE_RE`) — lowercase env-var variants
        (`%userprofile%` / `$home`) still trigger; Windows env vars are
        case-insensitive."""
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="校验 %userprofile% 重定向目标")
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(result["requires_r1"])

    def test_negation_context_still_triggers_real_env(self):
        """FIX-273 P2-2: negation does not cancel a real-env path signal."""
        result = ct.analyze_side_effects(
            files=["skills/software-project-governance/infra/x.py"],
            acceptance="禁止修改 %USERPROFILE% 下的任意文件")
        self.assertTrue(result["touches_real_env"])
        self.assertTrue(any(i.startswith("WARN") for i in result["issues"]))


class TriageRecordTests(unittest.TestCase):
    """Machine triage record + evidence row + fail-closed intake."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ct_")
        self.gov = _governance_dir(self.tmpdir)

    def _run(self, **overrides):
        kwargs = {
            "task_id": "FIX-103",
            "title": "new product task",
            "priority": "P2",
            "target_version": "0.73.0",
            "depends_on": ["FIX-100"],
            "files": ["skills/software-project-governance/infra/x.py"],
            "reason": "TDD fixture",
            "plan_tracker_text": _FIXTURE_TRACKER,
            "current_version": "0.72.0",
            "governance_dir": self.gov,
        }
        kwargs.update(overrides)
        return ct.run_triage(**kwargs)

    def test_happy_path_writes_record_with_snapshot_and_evidence_row(self):
        summary = self._run()
        self.assertFalse(summary.get("error"), summary)
        record_path = self.gov / "change-triage" / "FIX-103.json"
        self.assertTrue(record_path.is_file())
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["schema_version"], ct.TRIAGE_SCHEMA_VERSION)
        self.assertEqual(record["task_id"], "FIX-103")
        self.assertEqual(record["snapshot"]["tool"], "task-priority-analysis")
        self.assertIn("report_json", record["snapshot"])
        self.assertIn("report_text", record["snapshot"])
        self.assertEqual(record["analysis"]["dependency"]["unknown_deps"], [])
        self.assertEqual(record["analysis"]["priority_context"]["proposed"], "P2")
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("TRIAGE-FIX-103", evidence)
        self.assertIn("| FIX-103 |", evidence)
        self.assertIn("TRIAGED", evidence)

    def test_unknown_dep_fails_closed_no_record_no_evidence(self):
        summary = self._run(depends_on=["FIX-999"])
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("TRIAGE-FIX-103", evidence)

    def test_archived_task_without_index_requires_equivalent_open_registration(self):
        volume = self.gov / "archive" / "tasks" / "legacy-v0.1.0.md"
        volume.parent.mkdir(parents=True)
        volume.write_text("| **P2** | **FIX-103** | archived | — | 0.1.0 | old | ✅ 完成 |\n",
                          encoding="utf-8")
        original = (self.gov / "evidence-log.md").read_bytes()
        plan = (_FIXTURE_TRACKER.replace("闭环路径", "验收要求") +
                "| P2 | FIX-103 | new product task | — | 0.75.0 | proves original | ⏳ 待执行 |\n")
        for tracker, title, acceptance in [
                (_FIXTURE_TRACKER, "new product task", "proves original"),
                (plan, "unrelated goal", "proves original"),
                (plan, "new product task", "different acceptance"),
                (plan.replace("⏳ 待执行", "✅ 完成"), "new product task", "proves original")]:
            with self.subTest(title=title, acceptance=acceptance, tracker=tracker):
                result = self._run(plan_tracker_text=tracker, title=title, acceptance=acceptance)
                self.assertIn("archive/tasks/legacy-v0.1.0.md", result["error"])
                self.assertFalse((self.gov / "change-triage").exists())
                self.assertEqual((self.gov / "evidence-log.md").read_bytes(), original)
        self.assertNotIn("error", self._run(plan_tracker_text=plan, acceptance="proves original"))

    def test_unreadable_archive_structure_fails_closed(self):
        archive = self.gov / "archive"
        archive.mkdir()
        (archive / "evidence").write_text("unexpected file", encoding="utf-8")
        result = self._run()
        self.assertIn("cannot verify archived ownership", result["error"])
        self.assertFalse((self.gov / "change-triage").exists())

    def test_archived_dep_resolves_via_governance_archive_index(self):
        """FIX-341 end-to-end: a dep with NO hot row but proven archived-
        completed by ``.governance/archive/index.md`` passes the intake
        (pre-fix it failed closed as an unknown dependency)."""
        arch = self.gov / "archive"
        arch.mkdir(parents=True, exist_ok=True)
        (arch / "index.md").write_text(
            "# 归档索引\n\n## Task 索引\n\n"
            "| Task ID | 状态 | 版本 | 归档文件 |\n"
            "|---------|------|------|---------|\n"
            "| REL-076 | 已完成 (2026-09-12) | 0.80.0 | archive/tasks/v.md |\n",
            encoding="utf-8")
        summary = self._run(depends_on=["REL-076"])
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["analysis"]["dependency"]["unknown_deps"], [])
        self.assertEqual(
            record["analysis"]["dependency"]["archive_resolved_deps"],
            ["REL-076"])

    def test_invalid_priority_fails_closed(self):
        summary = self._run(priority="P4")
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())

    def test_empty_files_fails_closed(self):
        summary = self._run(files=[])
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())

    def test_stale_version_fails_closed(self):
        summary = self._run(target_version="0.71.0")
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())

    def test_invalid_task_id_fails_closed(self):
        summary = self._run(task_id="not-an-id")
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "not-an-id.json").exists())

    def test_new_task_cycle_fails_closed(self):
        summary = self._run(task_id="FIX-100", depends_on=["FIX-102"])
        self.assertIn("error", summary)
        self.assertFalse((self.gov / "change-triage" / "FIX-100.json").exists())

    def test_conflict_does_not_block_record_but_is_reported(self):
        record = _record(files=["skills/software-project-governance/infra/x.py"])
        record["task_id"] = "FIX-102"
        (self.gov / "change-triage").mkdir(exist_ok=True)
        (self.gov / "change-triage" / "FIX-102.json").write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8")
        summary = self._run(files=["skills/software-project-governance/infra/x.py"])
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["analysis"]["conflicts"][0]["task_id"], "FIX-102")

    def test_evidence_append_failure_rolls_back_record(self):
        """P2-2 (FIX-247): if the evidence-row append fails after the record
        write, the just-written record is rolled back — no half-written
        triage (record without evidence row) is left behind."""
        bad_evidence = self.gov / "no-such-dir" / "evidence-log.md"
        summary = self._run(evidence_path=bad_evidence)
        self.assertIn("error", summary)
        self.assertIn("cannot append evidence row", summary["error"])
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())

    def test_re_triage_same_task_id_rejected(self):
        """P3-1 (FIX-247): re-triaging an already-recorded task id is
        rejected (fail-closed) — no record overwrite, no duplicate
        evidence row."""
        first = self._run()
        self.assertFalse(first.get("error"), first)
        second = self._run()
        self.assertIn("error", second)
        self.assertIn("already has a triage record", second["error"])
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertEqual(evidence.count("TRIAGE-FIX-103"), 1)

    def test_re_triage_beats_unknown_dependency(self):
        """P3-3 (FIX-249): the re-triage guard runs BEFORE the pure
        dependency/priority/version analysis, so a duplicate task id that
        also carries an unknown dependency is rejected as a re-triage (not
        as an unknown dependency) — correct error priority, fail-closed."""
        first = self._run()
        self.assertFalse(first.get("error"), first)
        second = self._run(depends_on=["FIX-999"])
        self.assertIn("error", second)
        self.assertIn("already has a triage record", second["error"])
        self.assertNotIn("unknown", second["error"].lower())

    def test_re_triage_malformed_record_rejected_not_overwritten(self):
        """P3-4 (FIX-249): the re-triage guard checks the record file's
        existence directly, so an unparseable (malformed) record file is
        still rejected — it is never silently overwritten by a re-triage."""
        rec_dir = self.gov / "change-triage"
        rec_dir.mkdir(parents=True, exist_ok=True)
        malformed = "this is not valid json {"
        (rec_dir / "FIX-999.json").write_text(malformed, encoding="utf-8")
        summary = self._run(task_id="FIX-999")
        self.assertIn("error", summary)
        self.assertIn("already has a triage record", summary["error"])
        self.assertEqual(
            (rec_dir / "FIX-999.json").read_text(encoding="utf-8"), malformed)


class SideEffectStepTests(unittest.TestCase):
    """Step e integration (FIX-271 / AUDIT-146 §7.2 R2) — run_triage
    machine record carries ``analysis.side_effect`` as a purely additive
    field; the four existing steps keep byte-identical shapes (backward
    compatibility hard constraint)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctse_")
        self.gov = _governance_dir(self.tmpdir)

    def _run(self, **overrides):
        kwargs = {
            "task_id": "FIX-103",
            "title": "new product task",
            "priority": "P2",
            "target_version": "0.73.0",
            "depends_on": ["FIX-100"],
            "files": ["skills/software-project-governance/infra/x.py"],
            "reason": "TDD fixture",
            "plan_tracker_text": _FIXTURE_TRACKER,
            "current_version": "0.72.0",
            "governance_dir": self.gov,
        }
        kwargs.update(overrides)
        return ct.run_triage(**kwargs)

    def test_pure_repo_task_gets_clean_side_effect_step(self):
        summary = self._run()
        self.assertFalse(summary.get("error"), summary)
        se = summary["analysis"]["side_effect"]
        self.assertFalse(se["detected"])
        self.assertFalse(se["touches_real_env"])
        self.assertFalse(se["requires_r1"])
        self.assertEqual(se["issues"], [])
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["analysis"]["side_effect"], se)

    def test_real_env_acceptance_in_record_with_r1_condition(self):
        summary = self._run(acceptance="测试 profile 真实安装冒烟通过")
        self.assertFalse(summary.get("error"), summary)
        se = summary["analysis"]["side_effect"]
        self.assertTrue(se["touches_real_env"])
        self.assertTrue(se["requires_r1"])
        self.assertTrue(any("R1" in c for c in se["review_conditions"]))
        # Undeclared detectable side effect → WARN issue (never silent).
        self.assertTrue(any(i.startswith("WARN") for i in se["issues"]))

    def test_four_step_fields_unchanged_by_fifth_step(self):
        """Backward compatibility hard constraint: the four existing
        analysis steps keep their exact keys/shapes; side_effect is
        appended LAST so the serialized four-step prefix is unchanged."""
        summary = self._run()
        analysis = summary["analysis"]
        self.assertEqual(
            list(analysis.keys()),
            ["dependency", "priority_context", "conflicts", "version",
             "side_effect"])
        self.assertEqual(analysis["dependency"]["unknown_deps"], [])
        self.assertEqual(analysis["priority_context"]["proposed"], "P2")
        self.assertEqual(analysis["conflicts"], [])
        self.assertEqual(analysis["version"]["target"], "0.73.0")
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["schema_version"], 1)


class ChangeTriageCheckTests(unittest.TestCase):
    """Check 32 — checks/triage_domain.check_change_triage."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ct32_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        (self.gov / "plan-tracker.md").write_text(
            _FIXTURE_TRACKER, encoding="utf-8")

    def test_preloaded_registry_triage_reads_current_ledger_and_product_root(self):
        import registry
        import verify_workflow as workflow

        change = registry.load_check("check-32")
        completion = registry.load_check("check-39")
        bad = self.gov / "change-triage"
        bad.mkdir(exist_ok=True)
        (bad / "FIX-535.json").write_text("{", encoding="utf-8")
        with patch.object(workflow, "ROOT", self.root):
            for ledger in (self.gov, self.root / "missing", self.gov):
                with patch.object(workflow, "GOVERNANCE_DIR", ledger):
                    self.assertEqual(change(), td.check_change_triage(self.root, ledger))
                    self.assertEqual(completion(), td.check_r1_completion_gate(self.root, ledger))

    def _evidence(self, task_id, date_str, artifacts):
        return ("| EVD-{n} | {task} | 实现 | execution | 事实依据 | {art} | "
                "Developer | {date} | G11 | ✅ |\n").format(
                    n=task_id.split("-")[-1], task=task_id,
                    art=artifacts, date=date_str)

    def _check(self):
        return td.check_change_triage(
            root=self.root, governance_dir=self.gov,
            verify_path=_INFRA_DIR / "verify_workflow.py")

    def test_wiring_registered_in_verify_workflow(self):
        result = self._check()
        self.assertTrue(result["wiring"]["registered"])

    def test_no_records_and_historical_tasks_passes(self):
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + self._evidence("FIX-102", "2026-07-01",
                                                  "skills/software-project-governance/infra/x.py"),
            encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "PASS", result["issues"])

    def test_post_normalization_product_task_without_record_fails(self):
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + self._evidence("FIX-102", "2026-08-05",
                                                  "skills/software-project-governance/infra/x.py"),
            encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIn("FIX-102", result["tasks_without_record"])

    def test_description_embedded_early_date_does_not_bypass_enforcement(self):
        """R0 P1-1 regression: ONLY the date column (cells[7]) is the
        earliest-evidence authority; a date embedded in the description
        (e.g. "自 2026-07-14（FIX-201）起") must NOT exempt the task."""
        row = self._evidence("FIX-102", "2026-08-05",
                             "skills/software-project-governance/infra/x.py")
        row = row.replace("| 实现 | execution |",
                          "| 实现 | 自 2026-07-14（FIX-201）起 execution |")
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + row, encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIn("FIX-102", result["tasks_without_record"])

    def test_quick_lane_governance_only_task_exempt(self):
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + self._evidence("FIX-102", "2026-08-05",
                                                  ".governance/plan-tracker.md"),
            encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "PASS", result["issues"])

    def test_completed_task_exempt_from_no_record(self):
        """P2-1 (FIX-247): a completed task is exempt from the no-record
        enforcement even with post-normalization product-code evidence —
        retroactive triage is impossible for already-closed tasks."""
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + self._evidence("FIX-100", "2026-08-05",
                                                  "skills/software-project-governance/infra/x.py"),
            encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "PASS", result["issues"])
        self.assertNotIn("FIX-100", result["tasks_without_record"])

    def test_product_task_with_valid_record_passes(self):
        (self.gov / "change-triage").mkdir(exist_ok=True)
        (self.gov / "change-triage" / "FIX-102.json").write_text(
            json.dumps(_record(), ensure_ascii=False), encoding="utf-8")
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n" + self._evidence("FIX-102", "2026-08-05",
                                                  "skills/software-project-governance/infra/x.py"),
            encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "PASS", result["issues"])

    def test_malformed_record_fails(self):
        (self.gov / "change-triage").mkdir(exist_ok=True)
        (self.gov / "change-triage" / "FIX-102.json").write_text(
            json.dumps({"task_id": "FIX-102"}), encoding="utf-8")
        result = self._check()
        self.assertEqual(result["verdict"], "FAIL")
        self.assertTrue(any("FIX-102.json" in i for i in result["issues"]))


class ChangeTriageCliTests(unittest.TestCase):
    """CLI subprocess — four steps executable + fail-closed exits.

    FIX-256 (FIX-255 F-1): the CLI subprocess derives the planned-next
    fixture row from the REAL plugin SKILL.md frontmatter so no hardcoded
    version literal re-reds this suite on every release (the FIX-248/FIX-255
    recurrence). FIX-288 ⑨: the CLI's ``current_version`` fact source is the
    HOST plan-tracker roadmap's highest released row (project current
    version — two-layer semantics), never the plugin SKILL.md frontmatter;
    the fixture's released rows therefore pin the version base and the
    SKILL-derived ``--version`` target stays above it (valid) and equals the
    planned row (no mismatch WARN) at any future version with zero edits.
    """

    def test_direct_registration_winning_after_preview_prevents_any_losing_intake_write(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import loop_event_log
        from write_guard_records import _triage_write_structure_guard

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gov = root / ".governance"
            task = "FIX-982"
            args = SimpleNamespace(task=task, title="Beta", acceptance="Prove beta", priority="P1",
                                   version="未规划版本", files="item.py", demand_source="active-defect",
                                   depends_on="", reason="", demand_basis="", prior_art=None)
            lock = loop_event_log._cross_process_lock
            messages = []
            won = False

            def other_writer(path, **kwargs):
                nonlocal won
                if Path(path) == gov / "flow-unit-runtime.json" and not won:
                    result = subprocess.run([sys.executable, "-X", "utf8", str(Path(ct.__file__).with_name("verify_workflow.py")),
                                             "--project-root", td, "loop", "start", "--unit", task, "--tier", "inner",
                                             "--goal", "Alpha", "--acceptance", "Prove alpha"],
                                            cwd=td, capture_output=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    won = True
                return lock(path, **kwargs)

            with patch.object(loop_event_log, "_cross_process_lock", side_effect=other_writer):
                with self.assertRaises(SystemExit) as stopped:
                    ct.cmd_change_triage(args, host_root=root, governance_dir=gov,
                                         plan_path=gov / "plan-tracker.md", read_task_rows=lambda text: [],
                                         check_write=_triage_write_structure_guard, output_json=messages.append)
            self.assertEqual(stopped.exception.code, 2)
            self.assertTrue(won)
            self.assertIn("different contract", messages[-1]["error"])
            self.assertFalse((gov / "change-triage/FIX-982.json").exists())
            self.assertFalse((gov / "evidence-log.md").exists())
            units = json.loads((gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
            self.assertEqual([(u["goal"], u["loop_state"]["cas_version"]) for u in units], [("Alpha", 0)])

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctcli_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        from checks.version import extract_skill_version

        self.planned = extract_skill_version(_INFRA_DIR.parent / "SKILL.md")
        self.assertTrue(self.planned, "SKILL.md frontmatter version is missing")
        tracker = _FIXTURE_TRACKER.replace(
            "| **0.75.0** | **规划** |",
            f"| **{self.planned}** | **规划** |")
        (self.gov / "plan-tracker.md").write_text(tracker, encoding="utf-8")

        from loop_workflow import start
        start(self.root, unit_id="FIX-100", tier="inner", goal="Establish input",
              acceptance="The input specified by FIX-100 is available")

    def _run_cli(self, *extra):
        # FEAT-080 (B3, DEC-290(5)): --demand-source is required at the
        # argparse layer (intake window closed) — the helper injects the
        # conservative machine-signal default so each test keeps judging
        # its OWN step; the missing-flag negative lives right below.
        argv = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                "change-triage", "--project-root", str(self.root)]
        if "--demand-source" not in extra:
            argv += ["--demand-source", "machine-signal"]
        if "--acceptance" not in extra:
            argv.extend(["--acceptance", "Observe the requested behavior in the scoped file"])
        return subprocess.run(
            argv + list(extra),
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )

    def test_cli_replay_preserves_dependency_entry_hints_only_when_present(self):
        for task, references, has_hint in (
                ("NEW-910", "FIX-100, typo.unit", True), ("NEW-911", "FIX-100", False)):
            with self.subTest(references=references):
                args = ("--task", task, "--title", "Check dependency advice", "--priority", "P2",
                        "--files", "src/a.py", "--depends-on", references)
                first = self._run_cli(*args)
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                initial = json.loads(first.stdout)
                before = {p.relative_to(self.gov): p.read_bytes()
                          for p in self.gov.rglob("*") if p.is_file()}
                replay = self._run_cli(*args)
                self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
                repeated = json.loads(replay.stdout)
                self.assertTrue(repeated["replayed"])
                if has_hint:
                    hints = initial["analysis"]["dependency"]["dependency_entry_hints"]
                    self.assertEqual([h["entry"] for h in hints], ["typo.unit"])
                    self.assertEqual(repeated["analysis"]["dependency"]["dependency_entry_hints"], hints)
                else:
                    self.assertNotIn("analysis", repeated)
                self.assertEqual(repeated["task_row_missing"], initial["task_row_missing"])
                self.assertEqual({p.relative_to(self.gov): p.read_bytes()
                                  for p in self.gov.rglob("*") if p.is_file()}, before)

    def test_archived_evidence_ownership_rejects_without_writes_and_preserves_replay(self):
        volume = self.gov / "archive" / "evidence" / "evidence-v0.1.0-0.2.0.md"
        volume.parent.mkdir(parents=True)
        volume.write_text(
            "| 证据 ID | 关联任务 | 证据类型 | 描述 | 工件 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| EVD-665 | DOC-001, FIX-103~105 | 核对 | mentions DOC-002 | old | PASS |\n"
            "| EVD-666 | DOC-0020 | 核对 | another task | old | PASS |\n"
            "| REVIEW-FIX-203-R0 | FIX-204 | APPROVED | mentions DOC-002 |\n"
            "| TRIAGE-FIX-205 | FIX-205 | intake | mentions DOC-002 |\n"
            "| RECO-FIX-206 | FIX-206 | context | mentions DOC-002 |\n", encoding="utf-8")
        args = ("--title", "Scoped task", "--priority", "P2", "--version", self.planned,
                "--files", "src/example.py", "--reason", "verify archived ownership")
        def snapshot():
            return {p.relative_to(self.gov): p.read_bytes() for p in self.gov.rglob("*") if p.is_file()}

        before = snapshot()
        for task_id in ("DOC-001", "FIX-104", "FIX-203", "FIX-204", "FIX-205", "FIX-206"):
            with self.subTest(task_id=task_id):
                done = self._run_cli("--task", task_id, *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("archive/evidence/" + volume.name, json.loads(done.stdout)["error"])
                self.assertEqual(before, snapshot())

        # A mention in another task's prose and a longer numbered owner both leave DOC-002 free.
        done = self._run_cli("--task", "DOC-002", *args)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with volume.open("a", encoding="utf-8") as stream:
            stream.write("| EVD-667 | DOC-002 | 核对 | accepted task | result.md | PASS |\n")
        original = snapshot()
        replay = self._run_cli("--task", "DOC-002", *args)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        self.assertTrue(json.loads(replay.stdout)["replayed"])
        self.assertEqual(original, snapshot())

    def _interrupt_before_native_intake(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import loop_paro_engine
        from write_guard_records import _triage_write_structure_guard

        task = "FIX-981"
        goal, acceptance = "Verify installation", "真实环境安装验证"
        declaration = "仅在临时目录验证"
        args = SimpleNamespace(task=task, title=goal, acceptance=acceptance, priority="P1", version=self.planned,
                               files="item.py", demand_source="active-defect", depends_on="", reason="",
                               demand_basis="", prior_art=None, side_effects=declaration)
        messages = []
        with patch.object(loop_paro_engine, "_atomic_replace_bytes", side_effect=OSError("runtime unavailable")):
            with self.assertRaises(SystemExit) as failed:
                ct.cmd_change_triage(args, host_root=self.root, governance_dir=self.gov,
                                     plan_path=self.gov / "plan-tracker.md", read_task_rows=lambda text: [],
                                     check_write=_triage_write_structure_guard, output_json=messages.append)
        self.assertEqual(failed.exception.code, 2)
        self.assertTrue(messages[-1]["evidence_row_written"])

        argv = ("--task", task, "--title", goal, "--acceptance", acceptance, "--priority", "P1",
                "--version", self.planned, "--files", "item.py", "--demand-source", "active-defect")
        return args, argv

    def _intake_files(self):
        return {p.relative_to(self.gov): p.read_bytes() for p in self.gov.rglob("*") if p.is_file()}

    def test_interrupted_intake_reserves_its_case_insensitive_unit_id(self):
        from loop_workflow import start

        original, argv = self._interrupt_before_native_intake()
        task, owner = original.task, "FIX-983"
        goal, acceptance = original.title, original.acceptance
        start(self.root, unit_id="other", task=owner, tier="inner", goal=goal, acceptance=acceptance)
        before = self._intake_files()
        for unit_id in (task, task.lower()):
            with self.subTest(unit_id=unit_id):
                with self.assertRaisesRegex(ValueError, "original intake"):
                    start(self.root, unit_id=unit_id, task=owner, tier="inner", goal=goal, acceptance=acceptance)
                self.assertEqual(self._intake_files(), before)
        recovered = self._run_cli(*argv, "--side-effects", original.side_effects)
        self.assertEqual(recovered.returncode, 0, recovered.stdout)
        runtime = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())
        self.assertEqual([u["task_id"] for u in runtime["flow_units"] if u["flow_unit_id"] == task], [task])

    def test_interrupted_intake_requires_original_side_effects_only_for_recovery(self):
        original, argv = self._interrupt_before_native_intake()
        task, declaration = original.task, original.side_effects
        before = self._intake_files()
        changed = self._run_cli(*argv, "--side-effects", "写入用户目录配置")
        self.assertEqual(changed.returncode, 2, changed.stdout)
        self.assertIn("side-effects", json.loads(changed.stdout)["error"])
        self.assertEqual(self._intake_files(), before)
        recovered = self._run_cli(*argv, "--side-effects", "  " + declaration + " ")
        self.assertEqual(recovered.returncode, 0, recovered.stdout)
        self.assertTrue(json.loads(recovered.stdout)["replayed"])
        runtime = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())
        self.assertEqual([u["task_id"] for u in runtime["flow_units"] if u["flow_unit_id"] == task], [task])
        registered = self._intake_files()
        self.assertEqual(self._run_cli(*argv, "--side-effects", "写入用户目录配置").returncode, 0)
        self.assertEqual(self._intake_files(), registered)

    def test_cli_missing_demand_source_exits_two(self):
        # FEAT-080 (B3): the window is CLOSED — no flag, no intake
        # (argparse-level exit 2, zero writes; the library-level
        # machine-signal default is unreachable from the CLI face).
        done = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
             "change-triage", "--project-root", str(self.root),
             "--task", "FIX-108", "--title", "t", "--priority", "P2",
             "--version", self.planned, "--depends-on", "FIX-100",
             "--files", "skills/software-project-governance/infra/x.py",
             "--reason", "r"],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertFalse((self.gov / "change-triage" / "FIX-108.json").exists())

    def test_cli_runs_four_steps_and_writes_record(self):
        done = self._run_cli(
            "--task", "FIX-103", "--title", "t", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        payload = json.loads(done.stdout)
        self.assertTrue((self.gov / "change-triage" / "FIX-103.json").is_file())
        self.assertEqual(payload["analysis"]["dependency"]["unknown_deps"], [])
        self.assertEqual(payload["snapshot"]["tool"], "task-priority-analysis")

    def test_cli_fails_closed_on_unknown_dep(self):
        done = self._run_cli(
            "--task", "FIX-103", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-999",
            "--files", "skills/software-project-governance/infra/x.py",
        )
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertFalse((self.gov / "change-triage" / "FIX-103.json").exists())

    def test_cli_side_effect_step_survives_warn_without_fail_closed(self):
        """FIX-271 R2: --acceptance with real-env wording surfaces the R1
        review condition + WARN issue in the JSON output and the record,
        but WARN is advisory — the CLI still exits 0 (record written)."""
        done = self._run_cli(
            "--task", "FIX-104", "--title", "t", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
            "--acceptance", "测试 profile 真实安装冒烟通过",
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        payload = json.loads(done.stdout)
        se = payload["analysis"]["side_effect"]
        self.assertTrue(se["touches_real_env"])
        self.assertTrue(any(i.startswith("WARN") for i in se["issues"]))
        record = json.loads(
            (self.gov / "change-triage" / "FIX-104.json")
            .read_text(encoding="utf-8"))
        self.assertTrue(record["analysis"]["side_effect"]["requires_r1"])

    def test_cli_template_heading_citation_does_not_require_real_env_review(self):
        done = self._run_cli(
            "--task", "FIX-104", "--title", "工单模板", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/references/agent-dispatch-template.md",
            "--acceptance", (
                "占位符表声明这三个字段，并在「Coordinator 填写」之后、"
                "「真实环境任务」之前有 `## 工单修订` 一节（五条，顺序与设计稿相同）；"
                "`behavior-protocol.md` M2.2b 有一段指向调度模板「工单修订」一节"
            ),
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        side_effect = json.loads(done.stdout)["analysis"]["side_effect"]
        self.assertFalse(side_effect["detected"])
        self.assertFalse(side_effect["requires_r1"])
        self.assertEqual(side_effect["issues"], [])

    def test_cli_operation_with_heading_citation_still_requires_real_env_review(self):
        declared = "涉及实际安装配置，影响范围为现有插件用户目录"
        after_heading = "按「真实环境任务」一节运行安装器，迁移已有配置"
        before_heading = "运行安装器，按约定执行模板中的「真实环境任务」一节"
        for task, acceptance, declaration in (
                ("FIX-104", after_heading, ""),
                ("FIX-105", after_heading, declared),
                ("FIX-106", before_heading, declared)):
            with self.subTest(acceptance=acceptance, declared=bool(declaration)):
                args = ("--side-effects", declaration) if declaration else ()
                done = self._run_cli(
                    "--task", task, "--title", "按步骤处理配置", "--priority", "P2",
                    "--version", self.planned, "--depends-on", "FIX-100",
                    "--files", "skills/software-project-governance/infra/x.py",
                    "--acceptance", acceptance,
                    *args,
                )
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                side_effect = json.loads(done.stdout)["analysis"]["side_effect"]
                self.assertTrue(side_effect["touches_real_env"])
                self.assertTrue(side_effect["requires_r1"])
                self.assertTrue(side_effect["review_conditions"])
                self.assertEqual(side_effect["declared"], declaration)
                self.assertIs(bool(side_effect["issues"]), not declaration)

    def test_cli_side_effects_declaration_end_to_end(self):
        """P3-3 (FIX-273): `--side-effects` is passed end to end through the
        CLI — the declared string lands in ``side_effect.declared`` (both the
        JSON output and the machine record), the undeclared-WARN is
        suppressed, but a real-env touch still carries the R1 review
        condition (declaration duty ≠ R1 execution gate — FIX-271)."""
        declared = "安装器写入 $DSH_HOME 下 profile；爆炸半径=用户 DSH 配置目录"
        done = self._run_cli(
            "--task", "FIX-105", "--title", "t", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
            "--acceptance", "真实环境安装验证",
            "--side-effects", declared,
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        payload = json.loads(done.stdout)
        se = payload["analysis"]["side_effect"]
        self.assertEqual(se["declared"], declared)
        self.assertFalse(any("声明缺失" in i for i in se["issues"]))
        self.assertTrue(se["touches_real_env"])
        self.assertTrue(se["requires_r1"])
        record = json.loads(
            (self.gov / "change-triage" / "FIX-105.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["analysis"]["side_effect"]["declared"], declared)


# ─── FIX-288 ⑨ — version-adaptation fact source + planned-next selector ─────
#
# Two-layer version semantics (FIX-288): the WORKFLOW version (the plugin's
# own SKILL.md frontmatter) is NOT the PROJECT current version. The
# version-adaptation step must validate against the host plan-tracker
# roadmap's highest 「已发布」 row; the planned-next pick must be the lowest
# planned row ABOVE that current version (the pre-fix first-match selector
# recorded planned_next="0.66.2" — a stale 「补偿发布规划中」 row that precedes
# the released block in row order — on the live roadmap, with a false
# mismatch WARN). Router live recurrence: REL-002 intake rejected because a
# host target below the WORKFLOW version was fail-closed refused (EVO-004/
# EV-038 precedents).
_HOST_TRACKER_LIVE_SHAPE = """\
# Plan Tracker

## 版本规划

### 版本路线图

| 版本 | 状态 | 预计日期 | 核心范围 |
|------|------|---------|---------|
| **0.54.3** | **已撤回/失效** | — | withdrawn |
| **0.66.1** | **发布事故 / 不可信发布** | — | untrusted |
| **0.66.2** | **补偿发布规划中** | — | stale planned row (first-match bait) |
| **0.73.0** | **已发布** | 2026-08-02 | baseline |
| **0.74.0** | **已发布** | 2026-08+ | prev |
| **0.78.0** | **已发布** | 2026-08-26 | current release |
| **0.78.1** | **规划中** | 2026-08+ | next patch |

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-100 | done task | — | 0.73.0 | closed | ✅ 完成 |
| **P2** | FIX-101 | pending no deps | — | 0.78.1 | open | ⏳ 待执行 |
"""

# A host project far behind the workflow version — the REL-002 shape.
_OLD_HOST_TRACKER = """\
# Plan Tracker

## 版本规划

### 版本路线图

| 版本 | 状态 | 预计日期 | 核心范围 |
|------|------|---------|---------|
| **0.9.0** | **已发布** | 2026-01-01 | baseline |
| **0.10.0** | **已发布** | 2026-02-01 | current release |
| **0.11.0** | **规划** | 2026-03+ | next |

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-100 | done task | — | 0.9.0 | closed | ✅ 完成 |
| **P2** | FIX-101 | pending no deps | — | 0.10.0 | open | ⏳ 待执行 |
"""

# 无版本规划行宿主 — no roadmap at all.
_NO_ROADMAP_TRACKER = """\
# Plan Tracker

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P2** | FIX-101 | pending no deps | — | 未规划版本 | open | ⏳ 待执行 |
"""


class ProjectCurrentVersionTests(unittest.TestCase):
    """FIX-288 ⑨ — derive_project_current_version + planned-next selector."""

    def test_current_version_is_highest_released_roadmap_row(self):
        # Withdrawn (已撤回/失效) and untrusted (发布事故/不可信发布) rows are
        # NOT released fact — 0.54.3/0.66.1 must never become the base; the
        # stale planned 0.66.2 neither.
        self.assertEqual(
            ct.derive_project_current_version(_HOST_TRACKER_LIVE_SHAPE),
            "0.78.0")

    def test_old_host_derives_project_current_not_workflow_version(self):
        # The REL-002 recurrence shape: a host far behind the workflow
        # version derives ITS OWN current version (0.10.0), never the
        # plugin SKILL.md frontmatter version (0.78.0+).
        current = ct.derive_project_current_version(_OLD_HOST_TRACKER)
        self.assertEqual(current, "0.10.0")
        self.assertNotEqual(current, "0.78.0")

    def test_no_roadmap_host_derives_empty_current(self):
        # 无版本规划行宿主: no released row → "" → validate_version skips
        # the lower-bound comparison (triage proceeds normally).
        self.assertEqual(
            ct.derive_project_current_version(_NO_ROADMAP_TRACKER), "")

    def test_planned_next_is_lowest_above_current_not_first_match(self):
        # Pre-fix first-match bug: on the live-shaped roadmap the stale
        # 「0.66.2 补偿发布规划中」 row precedes the released block, so the
        # pre-fix code recorded planned_next="0.66.2" and emitted a false
        # mismatch WARN for the true next version 0.78.1.
        result = ct.validate_version(
            "0.78.1", current_version="0.78.0",
            version_chain=ct.parse_version_chain(_HOST_TRACKER_LIVE_SHAPE))
        self.assertTrue(result["ok"], result["issues"])
        self.assertEqual(result["planned_next"], "0.78.1")
        self.assertEqual(result["issues"], [])

    def test_planned_next_none_when_all_planned_below_current(self):
        # Every planned row at-or-below the current version → there is no
        # next planned version to mismatch → no advisory WARN.
        result = ct.validate_version(
            "0.79.0", current_version="0.78.0",
            version_chain=[{"version": "0.66.2", "status": "补偿发布规划中"}])
        self.assertTrue(result["ok"], result["issues"])
        self.assertIsNone(result["planned_next"])
        self.assertEqual(result["issues"], [])

    def test_unversioned_target_reports_true_planned_next(self):
        result = ct.validate_version(
            "未规划版本", current_version="0.78.0",
            version_chain=ct.parse_version_chain(_HOST_TRACKER_LIVE_SHAPE))
        self.assertTrue(result["ok"], result["issues"])
        self.assertEqual(result["planned_next"], "0.78.1")

    def test_run_triage_with_derived_current_accepts_target_above(self):
        # 入账路径 seam (exactly what the wired CLI does): derive the project
        # current version from the host tracker and triage the planned-next
        # target — pre-FIX-288 this shape was rejected with 「目标版本 …
        # 低于当前版本 <workflow-version>」.
        tmpdir = tempfile.mkdtemp(prefix="ctpcv_")
        gov = _governance_dir(tmpdir)
        summary = ct.run_triage(
            task_id="FIX-106", title="host next patch", priority="P2",
            target_version="0.11.0", depends_on=["FIX-100"],
            files=["skills/software-project-governance/infra/x.py"],
            reason="router REL-002 reproduction",
            plan_tracker_text=_OLD_HOST_TRACKER,
            current_version=ct.derive_project_current_version(
                _OLD_HOST_TRACKER),
            governance_dir=gov,
        )
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (gov / "change-triage" / "FIX-106.json").read_text(
                encoding="utf-8"))
        self.assertEqual(record["analysis"]["version"]["current"], "0.10.0")
        self.assertEqual(
            record["analysis"]["version"]["planned_next"], "0.11.0")

    def test_planned_next_cur_unknown_takes_lowest_not_first_match(self):
        # LP-1 (REVIEW-FIX-288-R0 P2-1): direct coverage of the cur=None
        # branch — no project current version derivable → the LOWEST planned
        # row wins regardless of roadmap row order (first-match regression
        # lock: 0.78.1 leads this fixture's row order and must NOT be picked).
        # NOTE (Coordinator V-A ruling 2026-08-28): expected value locks
        # CURRENT min-overall semantics; the residual mis-WARN for
        # released-less hosts is registered as backlog candidate (see
        # EVD-914) — if semantics change to max, this assertion must flip.
        result = ct.validate_version(
            "0.78.1", current_version="",
            version_chain=[{"version": "0.78.1", "status": "规划中"},
                           {"version": "0.66.2", "status": "补偿发布规划中"}])
        self.assertTrue(result["ok"], result["issues"])
        self.assertEqual(result["planned_next"], "0.66.2")


class ChangeTriageProjectVersionCliTests(unittest.TestCase):
    """FIX-288 ⑨ end to end — the CLI derives the PROJECT current version
    from the host plan-tracker roadmap (never the plugin SKILL.md
    frontmatter), so an old host can triage a target above ITS OWN current
    version. Pre-fix this exited 2 with 「目标版本 0.11.0 低于当前版本
    <workflow-version>」 and wrote NO record (router REL-002 live shape)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctclifix288_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        (self.gov / "plan-tracker.md").write_text(
            _OLD_HOST_TRACKER, encoding="utf-8")

        from loop_workflow import start
        start(self.root, unit_id="FIX-100", tier="inner", goal="Establish input",
              acceptance="The input specified by FIX-100 is available")

    def _run_cli(self, *extra):
        # FEAT-080 (B3): inject the now-required --demand-source default so
        # this FIX-288 face keeps judging its OWN version-fact-source step.
        argv = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                "change-triage", "--project-root", str(self.root)]
        if "--demand-source" not in extra:
            argv += ["--demand-source", "machine-signal"]
        if "--acceptance" not in extra:
            argv.extend(["--acceptance", "Observe the requested behavior in the scoped file"])
        return subprocess.run(
            argv + list(extra),
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )

    def test_old_host_can_triage_target_above_project_current(self):
        done = self._run_cli(
            "--task", "FIX-107", "--title", "t", "--priority", "P2",
            "--version", "0.11.0", "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "router REL-002 reproduction",
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        payload = json.loads(done.stdout)
        self.assertEqual(payload["analysis"]["version"]["current"], "0.10.0")
        self.assertEqual(
            payload["analysis"]["version"]["planned_next"], "0.11.0")
        self.assertTrue(
            (self.gov / "change-triage" / "FIX-107.json").is_file())


# ─── FEAT-013 (RISK-046 root cause) — dispatch-lock write API ───────────────
#
# RISK-046: Coordinator dispatch locks were hand-assembled with no
# write-time validation — a typo'd / placeholder / not-yet-created path
# entered file_locks directly (FIX-288 live evidence: a lock on the
# nonexistent skills/change-triage/SKILL.md), and the lock file set could
# drift from the same-day change-triage record's files declaration with
# no cross-check. FEAT-013 lands the machine write API
# (change_triage.acquire_dispatch_locks + agent-locks-acquire CLI):
#
#   Face 1  pre-write path existence validation — a lock target that is
#           not an existing file is REJECTED (path + remediation hint);
#   Face 1b pre-created-file exemption — a file the task will create is
#           declared expected_new (persisted as ``expected_new: true`` on
#           the lock entry; optional field, absent on legacy locks);
#   Face 2  same-day change-triage files cross-check — mismatch is a
#           disclosed WARN (never blocking: triage precedes the lock and
#           the lock may legitimately carry dispatch-preauthorized
#           extensions); a match stays silent.
#
# Check 26 schema sync: ``expected_new`` is optional-boolean when present
# (backward compatibility hard gate: legacy locks without the field PASS),
# and the FEAT-011 write guard face 3 consumes the same schema wholesale.

_LOCK_NOW = datetime(2026, 9, 10, 20, 50, 0)  # fixed clock → today 2026-09-10


def _triage_record_for_lock(task_id="FIX-210", files=None,
                            created_at="2026-09-10"):
    return {
        "schema_version": 1,
        "task_id": task_id,
        "files": files or ["product/existing_a.py"],
        "created_at": created_at,
    }


class DispatchLockCrossCheckTests(unittest.TestCase):
    """Face 2 — cross_check_triage_files (pure set comparison)."""

    def test_same_day_match_returns_true_and_balanced(self):
        cc = ct.cross_check_triage_files(
            "FIX-210", ["product/existing_a.py"],
            [_triage_record_for_lock()], "2026-09-10")
        self.assertIsNotNone(cc)
        self.assertTrue(cc["matches"])
        self.assertEqual(cc["lock_only"], [])
        self.assertEqual(cc["triage_only"], [])

    def test_same_day_mismatch_lists_both_sides(self):
        cc = ct.cross_check_triage_files(
            "FIX-210",
            ["product/existing_a.py", "product/extra_lock.py"],
            [_triage_record_for_lock(
                files=["product/existing_a.py", "product/triage_only.py"])],
            "2026-09-10")
        self.assertFalse(cc["matches"])
        self.assertEqual(cc["lock_only"], ["product/extra_lock.py"])
        self.assertEqual(cc["triage_only"], ["product/triage_only.py"])

    def test_missing_or_other_day_record_returns_none(self):
        # No record at all → None (silent).
        self.assertIsNone(ct.cross_check_triage_files(
            "FIX-210", ["product/existing_a.py"], [], "2026-09-10"))
        # Record exists but created another day → None (同期=当日 only).
        self.assertIsNone(ct.cross_check_triage_files(
            "FIX-210", ["product/existing_a.py"],
            [_triage_record_for_lock(created_at="2026-09-01")],
            "2026-09-10"))
        # Another task's same-day record → None (task_id must match).
        self.assertIsNone(ct.cross_check_triage_files(
            "FIX-210", ["product/existing_a.py"],
            [_triage_record_for_lock(task_id="FIX-999")], "2026-09-10"))


class DispatchLockAcquireTests(unittest.TestCase):
    """Faces 1 + 1b + 2 through acquire_dispatch_locks (fail-closed)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctlock_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        (self.root / "product").mkdir(exist_ok=True)
        (self.root / "product" / "existing_a.py").write_text(
            "x = 1\n", encoding="utf-8")

    def _acquire(self, **overrides):
        kwargs = {
            "task_id": "FIX-210",
            "files": ["product/existing_a.py"],
            "governance_dir": self.gov,
            "repo_root": self.root,
            "now": _LOCK_NOW,
        }
        kwargs.update(overrides)
        return ct.acquire_dispatch_locks(**kwargs)

    def _locks_path(self):
        return self.gov / "agent-locks.json"

    def test_write_permission_refusal_resolves_the_actual_governance_path(self):
        """FIX-709 (review G5 N-6, P11 basis: the write path is now the lock
        family's atomic writer, so the failure is injected there instead of on
        ``Path.write_text``; FIX-709 G7 renamed the injection point to the
        public ``atomic_write_bytes`` — same object, same contract)."""
        from cli_diagnostics import refused
        import governance_store

        # The override, rather than the original repo root, is what failed.
        root = self.root.resolve() / "separate-project"
        path = root / ".governance" / "custom-locks.json"
        path.parent.mkdir(parents=True)
        exc = PermissionError(13, "Permission denied", str(path))
        with patch.object(governance_store, "atomic_write_bytes",
                          side_effect=exc) as write:
            payload = self._acquire(locks_path=path)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[0], path)
        expected = refused(f"cannot write agent-locks.json: {exc}")
        expected["details"] = {"root": str(root), "root_source": "project_root"}
        expected["remedy"] = "从用户项目根运行，或传 --project-root <项目根>"
        self.assertEqual(payload, expected)
        # The lock scaffolding may exist; the target itself must not.
        self.assertFalse(path.exists())
        # Review G5 N-8: the atomic writer removes its temp file; only the
        # lock-scaffold directory may remain under the parent.
        self.assertEqual([item.name for item in path.parent.iterdir()],
                         [".governance-store-locks"])

    def test_write_refusal_for_custom_path_outside_the_governance_directory(self):
        """Review G5 N-8: this now exercises the wrapper's EARLY parent-directory
        refusal, not the atomic writer — the envelope must equal the text the
        old direct write produced (a real FileNotFoundError), and the missing
        parent must not be created."""
        from cli_diagnostics import refused

        path = self.root / "missing" / "override.json"
        with self.assertRaises(FileNotFoundError) as failure:
            path.write_text("unused", encoding="utf-8")
        self.assertEqual(
            self._acquire(locks_path=path),
            refused(f"cannot write agent-locks.json: {failure.exception}"),
        )
        self.assertFalse(path.parent.exists())

    def test_parent_missing_with_failed_root_hint_keeps_the_refusal(self):
        """Review G5 N-8: the early refusal must survive a broken root hint —
        the payload stays the plain refusal and no directory is created."""
        from cli_diagnostics import refused
        import governance_store

        path = self.root / "missing" / "override.json"
        exc = FileNotFoundError(2, "No such file or directory", str(path))
        with patch.object(governance_store, "_root_hint",
                          side_effect=OSError("cwd unavailable")):
            payload = self._acquire(locks_path=path)
        self.assertEqual(payload, refused(f"cannot write agent-locks.json: {exc}"))
        self.assertFalse(path.parent.exists())

    def test_target_lock_scaffold_oserror_returns_the_write_envelope(self):
        """Review G5 N-1: a failure while creating the target-lock scaffold
        (mkdir/os.open/os.write raise OSError, PermissionError included) must
        leave through the same refusal envelope as a write failure — never a
        traceback — and leave the lock file byte-identical.  FIX-709 G7 (P11
        basis): acquisition resolves the public ``governance_store.TargetLock``
        now, so the injection targets that name (the underscore name is only a
        compatibility alias and no longer what the caller reads)."""
        from cli_diagnostics import refused
        import governance_store

        root = self.root.resolve() / "separate-project"
        path = root / ".governance" / "custom-locks.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(
            {"active_tasks": {}, "file_locks": {}}), encoding="utf-8")
        before = path.read_bytes()
        exc = PermissionError(13, "Permission denied", str(path))
        with patch.object(governance_store, "TargetLock", side_effect=exc):
            payload = self._acquire(locks_path=path)
        expected = refused(f"cannot write agent-locks.json: {exc}")
        expected["details"] = {"root": str(root), "root_source": "project_root"}
        expected["remedy"] = "从用户项目根运行，或传 --project-root <项目根>"
        self.assertEqual(payload, expected)
        self.assertEqual(path.read_bytes(), before)

    def test_write_refusal_survives_root_hint_failure(self):
        """FIX-709 (P11 basis): the write failure is injected on the family's
        atomic writer; a broken root hint still leaves the plain refusal."""
        from cli_diagnostics import refused
        import governance_store

        path = self.root / "unavailable-project" / ".governance" / "agent-locks.json"
        path.parent.mkdir(parents=True)
        exc = PermissionError(13, "Permission denied", str(path))
        with patch.object(governance_store, "atomic_write_bytes",
                          side_effect=exc), \
                patch.object(governance_store, "_root_hint",
                             side_effect=OSError("cwd unavailable")):
            payload = self._acquire(locks_path=path)
        self.assertEqual(payload, refused(f"cannot write agent-locks.json: {exc}"))
        self.assertFalse(path.exists())

    def test_missing_path_rejected_no_write(self):
        """Face 1: a lock target that is not an existing file is rejected
        with the path + remediation hint; NOTHING is written."""
        summary = self._acquire(files=["product/ghost_typo.py"])
        self.assertIn("error", summary)
        self.assertIn("product/ghost_typo.py", summary["error"])
        self.assertIn("expected_new", summary["error"])
        self.assertFalse(self._locks_path().exists())

    def test_expected_new_exemption_persists_flag(self):
        """Face 1b: a declared pre-created target bypasses the existence
        check and persists ``expected_new: true``; the existing-file entry
        carries no expected_new key."""
        summary = self._acquire(
            files=["product/existing_a.py", "product/to_be_created.py"],
            expected_new=["product/to_be_created.py"])
        self.assertFalse(summary.get("error"), summary)
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        self.assertTrue(
            data["file_locks"]["product/to_be_created.py"]["expected_new"])
        self.assertNotIn(
            "expected_new", data["file_locks"]["product/existing_a.py"])

    def test_expected_new_outside_files_rejected(self):
        summary = self._acquire(expected_new=["product/not_listed.py"])
        self.assertIn("error", summary)
        self.assertIn("subset", summary["error"])
        self.assertFalse(self._locks_path().exists())

    def test_happy_path_writes_full_schema_and_merges(self):
        """Normal path: Check 26 required fields on both entry kinds, and
        an unrelated task's pre-existing lock survives the merge."""
        other = {
            "active_tasks": {
                "FIX-001": {
                    "agent_role": "Developer",
                    "spawned_at": "2026-09-10T08:00:00",
                    "coordinator_session": "sess-other",
                    "target_files": ["product/other.py"],
                    "description": "other",
                    "acquired": "2026-09-10T08:00:00",
                    "files": ["product/other.py"],
                }},
            "file_locks": {
                "product/other.py": {
                    "locked_by": "FIX-001",
                    "locked_at": "2026-09-10T08:00:00",
                    "ttl_seconds": 3600,
                    "ttl_reason": "other",
                }},
        }
        self._locks_path().write_text(
            json.dumps(other, indent=4), encoding="utf-8")
        summary = self._acquire()
        self.assertFalse(summary.get("error"), summary)
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        # Merge kept the other task's entries...
        self.assertIn("FIX-001", data["active_tasks"])
        self.assertIn("product/other.py", data["file_locks"])
        # ...and added this task's full-schema entries.
        self.assertIn("FIX-210", data["active_tasks"])
        entry = data["active_tasks"]["FIX-210"]
        for key in ("spawned_at", "coordinator_session", "target_files"):
            self.assertIn(key, entry)
        lock = data["file_locks"]["product/existing_a.py"]
        self.assertEqual(lock["locked_by"], "FIX-210")
        for key in ("locked_by", "locked_at", "ttl_seconds", "ttl_reason"):
            self.assertIn(key, lock)
        self.assertEqual(lock["locked_at"], "2026-09-10T20:50:00")

    def test_cross_check_match_no_warning(self):
        rec_dir = self.gov / "change-triage"
        rec_dir.mkdir(exist_ok=True)
        (rec_dir / "FIX-210.json").write_text(json.dumps(
            _triage_record_for_lock()), encoding="utf-8")
        summary = self._acquire()
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(summary["warnings"], [])
        self.assertTrue(summary["cross_check"]["matches"])

    def test_cross_check_mismatch_warns_but_writes(self):
        """Face 2: mismatch is WARN-disclosed and NON-blocking — the write
        still lands (triage precedes the lock; the lock may carry
        dispatch-preauthorized extensions — a human must SEE it, not be
        stopped by it). Both lock targets exist on disk (face 1 passes);
        only the declared SETS differ from the triage record."""
        (self.root / "product" / "lock_extra.py").write_text(
            "y = 2\n", encoding="utf-8")
        rec_dir = self.gov / "change-triage"
        rec_dir.mkdir(exist_ok=True)
        (rec_dir / "FIX-210.json").write_text(json.dumps(
            _triage_record_for_lock(
                files=["product/triage_says_this.py"])),
            encoding="utf-8")
        summary = self._acquire(files=[
            "product/existing_a.py", "product/lock_extra.py"])
        self.assertFalse(summary.get("error"), summary)
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("WARN", summary["warnings"][0])
        self.assertIn("product/lock_extra.py", summary["warnings"][0])
        self.assertIn("product/triage_says_this.py", summary["warnings"][0])
        self.assertTrue(self._locks_path().is_file())

    def test_duplicate_task_rejected(self):
        first = self._acquire()
        self.assertFalse(first.get("error"), first)
        second = self._acquire()
        self.assertIn("error", second)
        self.assertIn("already", second["error"])

    def test_expired_file_lock_by_other_task_reclaimed(self):
        """FIX-709 / design 7.2 (P11 basis: DEC-639/DEC-640 — an expired
        lock that both blocks acquisition and can never be replaced is the
        unreasonable restriction this change removes).  The old expectation
        "another task's expired entry blocks acquisition and stays untouched"
        is now wrong: the stale entry is taken over, the takeover is
        disclosed as ``reclaimed_expired_lock``, and the entry is rewritten."""
        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "spawned_at": "2026-09-10T08:00:00",
                "coordinator_session": "s", "target_files": [],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": "2026-09-10T08:00:00",
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        summary = self._acquire()
        self.assertFalse(summary.get("error"), summary)
        self.assertTrue(summary["written"])
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        self.assertEqual(
            data["file_locks"]["product/existing_a.py"]["locked_by"],
            "FIX-210")
        reclaimed = [warning for warning in summary["warnings"]
                     if warning.startswith("reclaimed_expired_lock:")]
        self.assertEqual(len(reclaimed), 1)
        self.assertIn("FIX-001", reclaimed[0])
        # Review G5 N-8: the trailer tells the operator the stale holder's
        # active_tasks entry is kept and how to clear it.
        self.assertIn("active_tasks entry is KEPT", reclaimed[0])
        self.assertIn("locks-release", reclaimed[0])

    def test_concurrent_takeover_has_exactly_one_winner(self):
        """Review G5 N-6: two tasks taking over the same expired lock must
        not both succeed.  The target lock serializes read/judge/write; the
        loser re-reads the winner's fresh entry and is refused."""
        import threading

        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "spawned_at": "2026-09-10T08:00:00",
                "coordinator_session": "s", "target_files": [],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": "2026-09-10T08:00:00",
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        barrier = threading.Barrier(2)
        results = []

        def worker(task_id):
            barrier.wait()
            results.append(self._acquire(task_id=task_id))

        threads = [threading.Thread(target=worker, args=(task_id,))
                   for task_id in ("FIX-210", "FIX-211")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(len(results), 2)
        winners = [result for result in results if not result.get("error")]
        self.assertEqual(len(winners), 1, results)
        losers = [result for result in results if result.get("error")]
        self.assertEqual(len(losers), 1, results)
        # Review G5 N-5: the loser re-read the winner's fresh entry and must
        # say so — the conflict names the winner, not a generic failure.
        self.assertIn("file lock conflict", losers[0]["error"])
        self.assertIn(winners[0]["task_id"], losers[0]["error"])
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        holder = data["file_locks"]["product/existing_a.py"]["locked_by"]
        self.assertEqual(holder, winners[0]["task_id"])
        # The stale holder's active_tasks entry is deliberately kept (G5
        # N-8); only the file_locks entry changed hands.
        self.assertEqual(set(data["active_tasks"]), {"FIX-001", holder})

    def test_acquire_is_serialized_under_the_target_lock(self):
        """The read/judge/write sequence runs under the SAME cross-process
        target lock the locks-extend/amend/release family uses; an outside
        holder makes acquisition refuse with ``lock_contention`` instead of
        writing through it (review G5 N-6)."""
        import os
        from governance_store import _TargetLock

        self._locks_path().write_text(json.dumps({
            "active_tasks": {},
            "file_locks": {},
        }), encoding="utf-8")
        lock_path = _TargetLock.path_for(self._locks_path())
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        try:
            with patch.object(ct, "_ACQUIRE_LOCK_TIMEOUT_SECONDS", 0.2):
                summary = self._acquire()
        finally:
            try:
                lock_path.unlink()
            except OSError:
                pass
        self.assertEqual(summary.get("code"), "lock_contention", summary)
        self.assertIn("target lock busy", summary.get("error", ""))
        # Nothing was written through the held lock.
        self.assertEqual(json.loads(self._locks_path().read_text(
            encoding="utf-8"))["active_tasks"], {})

    def test_strict_expiry_readings_keep_entries_active(self):
        """Review G5 N-3: entries the expiry judgment cannot establish as
        positive-and-past stay active — acquisition is refused and the file
        is byte-identical."""
        cases = {
            "no_ttl_field": {"locked_by": "FIX-001",
                             "locked_at": "2026-09-10T08:00:00"},
            "no_locked_at": {"locked_by": "FIX-001", "ttl_seconds": 3600},
            "broken_date": {"locked_by": "FIX-001",
                            "locked_at": "not-a-date", "ttl_seconds": 3600},
            "ttl_zero": {"locked_by": "FIX-001",
                         "locked_at": "2026-09-10T08:00:00",
                         "ttl_seconds": 0},
            "ttl_list": {"locked_by": "FIX-001",
                         "locked_at": "2026-09-10T08:00:00",
                         "ttl_seconds": [3600]},
            "ttl_dict": {"locked_by": "FIX-001",
                         "locked_at": "2026-09-10T08:00:00",
                         "ttl_seconds": {"seconds": 3600}},
            "ttl_text": {"locked_by": "FIX-001",
                         "locked_at": "2026-09-10T08:00:00",
                         "ttl_seconds": "3600s"},
            # Review G5 N-4 / R16 N-3: `astimezone()` labels the SAME instant
            # with the local offset, so the entry is unexpired in every
            # timezone.  The old `_LOCK_NOW.isoformat() + "+00:00"` only
            # looks unexpired at UTC-or-east hosts; west of UTC it is past
            # the TTL and this strict case would flip to a takeover.
            "tz_aware": {"locked_by": "FIX-001",
                         "locked_at": _LOCK_NOW.astimezone().isoformat(),
                         "ttl_seconds": 3600},
        }
        for name, entry in cases.items():
            with self.subTest(case=name):
                self._locks_path().write_text(json.dumps({
                    "active_tasks": {"FIX-001": {
                        "spawned_at": "2026-09-10T08:00:00",
                        "coordinator_session": "s", "target_files": [],
                    }},
                    "file_locks": {"product/existing_a.py": entry},
                }), encoding="utf-8")
                before = self._locks_path().read_bytes()
                summary = self._acquire()
                self.assertIn("error", summary)
                self.assertIn("file lock conflict", summary["error"])
                self.assertEqual(self._locks_path().read_bytes(), before)

    def test_expiry_judgment_never_raises_on_oserror(self):
        """Review G5 N-7 / FIX-709 G7: Windows raises OSError for some
        pre-1970 naive timestamps; the judgment must report "not expired",
        not crash.  P11 basis: the judgment now has ONE implementation
        (``governance_store.lock_entry_expired``), so the test double patches
        the enforcement point instead of ``change_triage.datetime``; the
        asserted reading and the never-raises contract are unchanged."""
        import governance_store as gs

        class _OutOfRangeDatetime(datetime):
            def timestamp(self):
                raise OSError("timestamp out of range")

        entry = {"locked_at": "1960-01-01T00:00:00", "ttl_seconds": 3600}
        with patch.object(gs, "datetime", _OutOfRangeDatetime):
            self.assertFalse(ct._lock_entry_expired(entry, _LOCK_NOW))
            self.assertFalse(gs.lock_entry_expired(entry, _LOCK_NOW))

    def test_acquire_never_raises_on_out_of_range_expiry_timestamp(self):
        """FIX-709 G7 / review G5 N-7: the acquisition entry point itself must
        not end in a traceback when the expiry read raises OSError — the
        unreadable entry is a live conflict (refused, file byte-identical)."""
        import governance_store as gs

        class _OutOfRangeDatetime(datetime):
            def timestamp(self):
                raise OSError("timestamp out of range")

        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "spawned_at": "1960-01-01T00:00:00",
                "coordinator_session": "s", "target_files": [],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": "1960-01-01T00:00:00",
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        before = self._locks_path().read_bytes()
        with patch.object(gs, "datetime", _OutOfRangeDatetime):
            summary = self._acquire()
        self.assertIn("error", summary)
        self.assertIn("file lock conflict", summary["error"])
        self.assertIn("FIX-001", summary["error"])
        self.assertEqual(self._locks_path().read_bytes(), before)

    def test_malformed_foreign_entries_never_take_over_on_acquire(self):
        """G7R / review G7-F1 (acquisition entry): a compact numeric date, a
        non-string date, a boolean TTL and a negative TTL are NOT expired —
        acquisition refuses the conflict, writes nothing and registers no
        operation.  A non-string holder field is refused fail-closed
        (review G7-N1), never treated as "no active holder"."""
        cases = {
            "compact_numeric_date": {"locked_at": 20200101, "ttl_seconds": 60},
            "date_list": {"locked_at": [2020, 1, 1], "ttl_seconds": 60},
            "boolean_ttl": {"locked_at": "2020-01-01T00:00:00",
                            "ttl_seconds": True},
            "negative_ttl": {"locked_at": "2020-01-01T00:00:00",
                             "ttl_seconds": -60},
        }
        for name, shape in cases.items():
            with self.subTest(case=name):
                entry = dict(shape, locked_by="FIX-001", ttl_reason="malformed")
                self._locks_path().write_text(json.dumps({
                    "active_tasks": {},
                    "file_locks": {"product/existing_a.py": entry},
                }), encoding="utf-8")
                before = self._locks_path().read_bytes()
                summary = self._acquire()
                self.assertIn("error", summary)
                self.assertIn("file lock conflict", summary["error"])
                self.assertIn("FIX-001", summary["error"])
                self.assertEqual(self._locks_path().read_bytes(), before)
        with self.subTest(case="malformed_holder"):
            self._locks_path().write_text(json.dumps({
                "active_tasks": {},
                "file_locks": {"product/existing_a.py": {
                    "locked_by": ["FIX-001"], "locked_at": "2020-01-01T00:00:00",
                    "ttl_seconds": 60, "ttl_reason": "malformed holder"}},
            }), encoding="utf-8")
            before = self._locks_path().read_bytes()
            summary = self._acquire()
            self.assertIn("error", summary)
            self.assertIn("locked_by", summary["error"])
            self.assertEqual(self._locks_path().read_bytes(), before)

    def test_tz_aware_entry_two_hours_old_is_taken_over(self):
        """Review G5 N-4 (positive direction): a timezone-aware timestamp two
        hours before the acquisition clock with a 3600s TTL is expired and
        takeover-able, in any local timezone."""
        from datetime import timedelta

        stale = (_LOCK_NOW.astimezone() - timedelta(hours=2)).isoformat()
        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "spawned_at": "2026-09-10T08:00:00",
                "coordinator_session": "s", "target_files": [],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": stale,
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        summary = self._acquire()
        self.assertFalse(summary.get("error"), summary)
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        self.assertEqual(
            data["file_locks"]["product/existing_a.py"]["locked_by"],
            "FIX-210")

    def test_takeover_disclosure_names_the_absent_holder_entry(self):
        """Review G5 N-6: the disclosure must describe what actually happened —
        a stale file lock whose holder has no ``active_tasks`` entry must not
        claim the entry was kept."""
        self._locks_path().write_text(json.dumps({
            "active_tasks": {},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": "2026-09-10T08:00:00",
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        summary = self._acquire()
        self.assertFalse(summary.get("error"), summary)
        reclaimed = [warning for warning in summary["warnings"]
                     if warning.startswith("reclaimed_expired_lock:")]
        self.assertEqual(len(reclaimed), 1)
        self.assertIn("no active_tasks entry", reclaimed[0])
        self.assertNotIn("entry is KEPT", reclaimed[0])
        self.assertIn("M7.6a", reclaimed[0])

    def test_active_file_lock_by_other_task_still_rejected(self):
        """The conflict refusal still protects a LIVE holder: the same
        fixture with ``locked_at`` at the acquisition clock (TTL not yet
        reached) stays rejected and untouched."""
        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "spawned_at": _LOCK_NOW.isoformat(),
                "coordinator_session": "s", "target_files": [],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": _LOCK_NOW.isoformat(),
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        summary = self._acquire()
        self.assertIn("error", summary)
        self.assertIn("file lock conflict", summary["error"])
        self.assertIn("FIX-001", summary["error"])
        # Fail-closed: the live holder's lock file is left untouched.
        data = json.loads(self._locks_path().read_text(encoding="utf-8"))
        self.assertEqual(
            data["file_locks"]["product/existing_a.py"]["locked_by"],
            "FIX-001")

    def test_cross_task_conflict_rejected_with_same_day_triage_record(self):
        """F-2 verification pin (REVIEW-FIX-370): the cross-task conflict
        guard keeps rejecting fail-closed even when a same-day
        change-triage record for THIS task exists and mismatches the lock
        set — the advisory face-2 cross-check never downgrades a conflict
        refusal into a WARN'd write, and the incumbent task's lock file
        is left byte-identical.  FIX-709: the fixture's ``locked_at`` is
        the acquisition clock (TTL not yet reached); the old 08:00 value
        was expired and would now be takeover-able (P11, DEC-639, DEC-640:
        the old fixture encoded the superseded "expired locks block
        forever" rule)."""
        rec_dir = self.gov / "change-triage"
        rec_dir.mkdir(exist_ok=True)
        (rec_dir / "FIX-210.json").write_text(json.dumps(
            _triage_record_for_lock(
                files=["product/triage_says_this.py"])), encoding="utf-8")
        self._locks_path().write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "agent_role": "Developer",
                "spawned_at": "2026-09-10T08:00:00",
                "coordinator_session": "s",
                "target_files": ["product/existing_a.py"],
                "description": "other",
                "acquired": "2026-09-10T08:00:00",
                "files": ["product/existing_a.py"],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": "2026-09-10T20:50:00",
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        before = self._locks_path().read_text(encoding="utf-8")
        summary = self._acquire()
        self.assertIn("error", summary)
        self.assertIn("file lock conflict", summary["error"])
        self.assertIn("FIX-001", summary["error"])
        # A refused acquisition carries no face-2 channel and never writes.
        self.assertNotIn("cross_check", summary)
        self.assertNotIn("warnings", summary)
        self.assertNotIn("written", summary)
        self.assertEqual(self._locks_path().read_text(encoding="utf-8"),
                         before)

    def test_malformed_locks_file_rejected_unchanged(self):
        malformed = "this is not json {"
        self._locks_path().write_text(malformed, encoding="utf-8")
        summary = self._acquire()
        self.assertIn("error", summary)
        self.assertEqual(
            self._locks_path().read_text(encoding="utf-8"), malformed)


class AgentLocksCheck26SyncTests(unittest.TestCase):
    """Check 26 schema sync + FEAT-011 write-guard consumption face.

    ``expected_new`` is optional-boolean; legacy locks without the field
    keep PASSING (backward-compatibility hard gate). The write guard face
    3 reuses check_agent_locks_format wholesale, so the synced schema is
    consumed with no second definition.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ct26_")
        self.gov = Path(self.tmpdir) / ".governance"
        self.gov.mkdir(parents=True)

    def _write_locks(self, expected_new=None):
        entry = {
            "locked_by": "FIX-210",
            "locked_at": "2026-09-10T20:50:00",
            "ttl_seconds": 14400,
            "ttl_reason": "test",
        }
        if expected_new is not None:
            entry["expected_new"] = expected_new
        (self.gov / "agent-locks.json").write_text(json.dumps({
            "active_tasks": {"FIX-210": {
                "agent_role": "Developer",
                "spawned_at": "2026-09-10T20:50:00",
                "coordinator_session": "s",
                "target_files": ["product/new_file.py"],
                "files": ["product/new_file.py"],
            }},
            "file_locks": {"product/new_file.py": entry},
        }), encoding="utf-8")

    def _format_issues(self):
        import verify_workflow as vw  # lazy: engine import stays local
        with patch.object(vw, "GOVERNANCE_DIR", self.gov):
            return vw.check_agent_locks_format()

    def test_legacy_lock_without_expected_new_still_passes(self):
        self._write_locks(expected_new=None)
        self.assertEqual(self._format_issues(), [])

    def test_expected_new_true_passes(self):
        self._write_locks(expected_new=True)
        self.assertEqual(self._format_issues(), [])

    def test_expected_new_non_bool_is_schema_violation(self):
        self._write_locks(expected_new="yes")
        issues = self._format_issues()
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["type"], "schema_violation")
        self.assertIn("expected_new", issues[0]["detail"])

    def test_write_guard_face3_consumes_synced_schema(self):
        """FEAT-011 write guard face 3 (agent_locks) reuses Check 26 — a
        valid expected_new lock passes the guard; a malformed one FAILS
        (consumption verified, not assumed)."""
        import verify_workflow as vw
        self._write_locks(expected_new=True)
        with patch.object(vw, "GOVERNANCE_DIR", self.gov):
            result = vw.check_governance_write_shapes()
        self.assertEqual(result["agent_locks"]["status"], "PASS")
        self._write_locks(expected_new="yes")
        with patch.object(vw, "GOVERNANCE_DIR", self.gov):
            result = vw.check_governance_write_shapes()
        self.assertEqual(result["agent_locks"]["status"], "FAIL")
        self.assertIn("expected_new",
                      result["agent_locks"]["issues"][0]["detail"])


class AgentLocksAcquireCliTests(unittest.TestCase):
    """CLI end to end — agent-locks-acquire (FEAT-013 thin entry)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctlockcli_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        (self.root / "product").mkdir(exist_ok=True)
        (self.root / "product" / "existing_a.py").write_text(
            "x = 1\n", encoding="utf-8")

    def _run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
             "agent-locks-acquire", "--project-root", str(self.root)]
            + list(extra),
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )

    def test_cli_write_refusal_names_explicit_or_default_root(self):
        with tempfile.TemporaryDirectory(prefix="ctlock-root-") as directory:
            base = Path(directory).resolve()
            root = base / "project"
            root.mkdir()
            original = b"keep this product file\r\n"
            (root / "target.txt").write_bytes(original)
            for cwd, explicit, source in ((base, True, "project_root"),
                                          (root, False, "cwd"),
                                          (root, True, "cwd")):
                with self.subTest(cwd=cwd, explicit=explicit):
                    argv = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                            "agent-locks-acquire", "--task", "FIX-615", "--files", "target.txt"]
                    if explicit:
                        argv.extend(("--project-root", str(root)))
                    done = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=60)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertEqual(done.stderr, b"")
                    payload = json.loads(done.stdout)
                    self.assertEqual(list(payload), ["error", "code", "disposition", "cause",
                                                     "remedy", "details"])
                    self.assertEqual(payload["code"], "command_refused")
                    self.assertEqual(payload["disposition"], "validation")
                    self.assertEqual(payload["error"], payload["cause"])
                    self.assertIn("cannot write agent-locks.json: [Errno 2]", payload["cause"])
                    self.assertIn(repr(str(root / ".governance" / "agent-locks.json")), payload["cause"])
                    self.assertEqual(payload["details"], {"root": str(root), "root_source": source})
                    self.assertEqual(payload["remedy"], "从用户项目根运行，或传 --project-root <项目根>")
                    self.assertEqual(list(root.iterdir()), [root / "target.txt"])
                    self.assertEqual((root / "target.txt").read_bytes(), original)

    def test_cli_rejects_missing_path_exit_2_no_write(self):
        """Live-shape refusal record: a nonexistent lock target exits 2
        fail-closed and writes no agent-locks.json. The refusal lands in
        the stdout JSON summary (house pattern — cmd_change_triage)."""
        done = self._run_cli(
            "--task", "FIX-210", "--files", "skills/typo/ghost.py",
            "--ttl-reason", "FEAT-013 refusal demo")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("skills/typo/ghost.py", done.stdout)
        self.assertIn("expected_new", done.stdout)
        self.assertFalse((self.gov / "agent-locks.json").exists())

    def test_cli_success_expected_new_and_warn_disclosure(self):
        rec_dir = self.gov / "change-triage"
        rec_dir.mkdir(exist_ok=True)
        # Date-bomb guard (REL-078 M-0 prep): the CLI subprocess reads the
        # REAL clock (agent_locks_acquire_cli passes no ``now``), so the
        # fixture record must carry that same clock source — today's date,
        # derived here — instead of a pinned literal. FEAT-013 pinned
        # ``created_at="2026-09-10"``; once the real clock moved past that
        # date the same-day cross-check returned None, the WARN was never
        # emitted, and this test was permanently red (Gate 10 #6 of the
        # 0.81.0 checklist: ``'WARN' not found in ''``). Deriving both
        # sides from the same clock keeps the end-to-end shape green on
        # any run date; the mismatch WARN itself comes from the file set
        # (to_be_created.py), not from the date.
        today = datetime.now().date().isoformat()
        (rec_dir / "FIX-211.json").write_text(json.dumps(
            _triage_record_for_lock(
                task_id="FIX-211", files=["product/existing_a.py"],
                created_at=today)),
            encoding="utf-8")
        done = self._run_cli(
            "--task", "FIX-211",
            "--files", "product/existing_a.py,product/to_be_created.py",
            "--expected-new", "product/to_be_created.py",
            "--role", "Developer", "--session", "sess-feat013",
            "--ttl-reason", "FEAT-013 CLI demo")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        payload = json.loads(done.stdout)
        self.assertTrue(payload["written"])
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertTrue(
            data["file_locks"]["product/to_be_created.py"]["expected_new"])
        # Same-day triage record matches on existing_a but the lock also
        # carries to_be_created → mismatch WARN disclosed on stderr.
        self.assertIn("WARN", done.stderr)
        self.assertIn("product/to_be_created.py", done.stderr)

    def test_cli_cross_task_conflict_exit_2_lock_untouched(self):
        """F-2 verification pin (REVIEW-FIX-370), cross-task rejection
        path through the CLI glue: a target already locked by another
        active task exits 2 fail-closed with the refusal JSON on stdout
        (house pattern — cmd_change_triage), and the incumbent task's
        agent-locks.json is left byte-identical (no stale read-modify-
        write clobber of a concurrent holder's entries).  FIX-709: the
        fixture lock is stamped at the real CLI clock (the subprocess
        passes no ``now``); the old 2026-09-10 fixture was long expired
        and would now be takeover-able instead of conflicting (P11,
        DEC-639, DEC-640: the old fixture encoded the superseded
        "expired locks block forever" rule)."""
        now = datetime.now().replace(microsecond=0).isoformat()
        (self.gov / "agent-locks.json").write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "agent_role": "Developer",
                "spawned_at": now,
                "coordinator_session": "sess-other",
                "target_files": ["product/existing_a.py"],
                "description": "other",
                "acquired": now,
                "files": ["product/existing_a.py"],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001",
                "locked_at": now,
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        before = (self.gov / "agent-locks.json").read_text(encoding="utf-8")
        done = self._run_cli(
            "--task", "FIX-210", "--files", "product/existing_a.py",
            "--ttl-reason", "FIX-386 conflict-path pin")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("file lock conflict", done.stdout)
        self.assertIn("FIX-001", done.stdout)
        self.assertEqual(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"),
            before)

    def test_cli_expired_lock_takeover_exits_0_with_disclosure(self):
        """Review G5 N-2: the takeover works end to end through the CLI —
        exit 0, the disclosure line on stderr, the entry rewritten, and the
        post-write Check 26 self-check passes."""
        from datetime import timedelta

        past = (datetime.now() - timedelta(hours=5)).replace(
            microsecond=0).isoformat()
        (self.gov / "agent-locks.json").write_text(json.dumps({
            "active_tasks": {"FIX-001": {
                "agent_role": "Developer", "spawned_at": past,
                "coordinator_session": "sess-other",
                "target_files": ["product/existing_a.py"],
                "description": "other", "acquired": past,
                "files": ["product/existing_a.py"],
            }},
            "file_locks": {"product/existing_a.py": {
                "locked_by": "FIX-001", "locked_at": past,
                "ttl_seconds": 3600, "ttl_reason": "held",
            }},
        }), encoding="utf-8")
        done = self._run_cli(
            "--task", "FIX-210", "--files", "product/existing_a.py",
            "--ttl-reason", "FIX-709 takeover e2e")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("reclaimed_expired_lock", done.stderr)
        self.assertIn("FIX-001", done.stderr)
        payload = json.loads(done.stdout)
        self.assertTrue(payload["written"])
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(
            data["file_locks"]["product/existing_a.py"]["locked_by"],
            "FIX-210")


# ─── FEAT-077 / ADR-021 §2.2.1 — demand_source 三值 fail-closed 门禁 ──────────
#
# M1-L2 B2 批（锁外先行半批）：provenance 三值字段进 change-triage。
#   - 显式非法值 → {"error": ...} 零写入（CLI exit 2 由既有 thin-entry 模式
#     承载；--demand-source 旗标本身属 B3 接线——verify_workflow.py 被
#     FIX-404 锁定，ADR-021 §2.2.1/§4 F10「锁释放后实施」）；
#   - user-named 必须携带 demand_basis（防 BC-4 出身洗白）；
#   - user-named 优先级强制 ≥P1（P2+user-named 拒绝——条款已被 ADR-021
#     R0 返工版正式收编 §2.2.1：P2 化是倒挂以降级形态复活的路径）；
#   - 缺失参数 → B2 窗口协议（Coordinator R0 P1-2 裁定 / ADR-021 返工版
#     §2.2.1）：缺省 demand_source="machine-signal" 保守默认（锁内 CLI
#     调用面零 TypeError + 新入账不冻结）；B3 argparse required=True 落地
#     后该缺省路径消失，缺失即 exit 2。显式非法值始终 fail-closed 零写入。
class DemandSourceStepTests(unittest.TestCase):
    """demand_source intake — run_triage 三值校验/用户点名门/记录键."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctds_")
        self.gov = _governance_dir(self.tmpdir)

    def _run(self, **overrides):
        kwargs = {
            "task_id": "FIX-108",
            "title": "demand source task",
            "priority": "P1",
            "target_version": "0.73.0",
            "depends_on": ["FIX-100"],
            "files": ["skills/software-project-governance/infra/x.py"],
            "reason": "TDD fixture",
            "plan_tracker_text": _FIXTURE_TRACKER,
            "current_version": "0.72.0",
            "governance_dir": self.gov,
            "demand_source": "machine-signal",
        }
        kwargs.update(overrides)
        return ct.run_triage(**kwargs)

    def _record_path(self, task_id="FIX-108"):
        return self.gov / "change-triage" / ("{0}.json".format(task_id))

    def test_machine_signal_record_carries_top_level_keys(self):
        summary = self._run()
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(self._record_path().read_text(encoding="utf-8"))
        self.assertEqual(record["demand_source"], "machine-signal")
        self.assertEqual(record["demand_basis"], "")
        # analysis 上下文（step b 优先级判定上下文携带 demand_source）.
        pc = record["analysis"]["priority_context"]
        self.assertEqual(pc["demand_source"], "machine-signal")
        self.assertEqual(pc["demand_basis"], "")
        # evidence 行 description 追加〔中文需求源〕标注（ADR §2.2.1 判据3）.
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("〔机器信号〕", evidence)

    def test_user_named_with_basis_records_and_annotates(self):
        summary = self._run(
            demand_source="user-named",
            demand_basis="用户原话：先把 C 级软件化做完（DEC-287(1)）")
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(self._record_path().read_text(encoding="utf-8"))
        self.assertEqual(record["demand_source"], "user-named")
        self.assertIn("DEC-287", record["demand_basis"])
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("〔用户点名〕", evidence)

    def test_invalid_demand_source_fails_closed_zero_write(self):
        for bad in ("wild-guess", "user_named", "usernamed"):
            summary = self._run(demand_source=bad, task_id="FIX-109")
            self.assertIn("error", summary, bad)
            self.assertIn("demand_source", summary["error"])
            self.assertFalse(self._record_path("FIX-109").exists())
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("TRIAGE-FIX-109", evidence)

    def test_demand_source_normalizes_case_insensitively(self):
        summary = self._run(demand_source="USER-NAMED",
                            demand_basis="用户原话（大小写归一）")
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(self._record_path().read_text(encoding="utf-8"))
        self.assertEqual(record["demand_source"], "user-named")

    def test_user_named_without_basis_fails_closed(self):
        """BC-4 出身洗白防线：user-named 判定必须可追溯（ADR §2.2.1）."""
        summary = self._run(demand_source="user-named", demand_basis="")
        self.assertIn("error", summary)
        self.assertIn("demand_basis", summary["error"])
        self.assertFalse(self._record_path().exists())
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("TRIAGE-FIX-108", evidence)

    def test_user_named_p2_rejected_floor_p1(self):
        """FEAT-077 任务规则：user-named 优先级强制 ≥P1（P2+user-named 拒绝
        ——用户点名需求被 P2 顺延即倒挂入口；拒绝而非静默升级，保持申报
        如实）。注：该拒绝条款已被 ADR-021 R0 返工版正式收编 §2.2.1."""
        summary = self._run(demand_source="user-named",
                            demand_basis="用户原话", priority="P2")
        self.assertIn("error", summary)
        self.assertIn("P1", summary["error"])
        self.assertFalse(self._record_path().exists())
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("TRIAGE-FIX-108", evidence)

    def test_user_named_p0_and_p1_accepted(self):
        for index, priority in enumerate(("P0", "P1")):
            summary = self._run(
                task_id="FIX-11{0}".format(index), demand_source="user-named",
                demand_basis="用户原话", priority=priority)
            self.assertFalse(summary.get("error"), summary)
        self.assertTrue(self._record_path("FIX-110").exists())
        self.assertTrue(self._record_path("FIX-111").exists())

    def test_missing_demand_source_defaults_machine_signal_window_protocol(self):
        """窗口协议（Coordinator R0 P1-2 裁定）：参数缺省/空 → 保守默认
        machine-signal（排序 rank 最末，绝不授予未挣得的 tie-break 优先）；
        记录照常携带顶层键 + 〔机器信号〕标注。B3 接线点 = CLI argparse 层
        --demand-source 设为 required 后该默认路径消失。"""
        for index, missing in enumerate(("", None)):
            summary = self._run(task_id="FIX-11{0}".format(index),
                                demand_source=missing)
            self.assertFalse(summary.get("error"), summary)
            self.assertNotIn("warnings", summary)
            record = json.loads(
                self._record_path("FIX-11{0}".format(index))
                .read_text(encoding="utf-8"))
            self.assertEqual(record["demand_source"], "machine-signal")
            pc = record["analysis"]["priority_context"]
            self.assertEqual(pc["demand_source"], "machine-signal")
            evidence = (self.gov / "evidence-log.md").read_text(
                encoding="utf-8")
            self.assertIn("〔机器信号〕", evidence)

    def test_active_defect_accepted_without_basis(self):
        summary = self._run(demand_source="active-defect")
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(self._record_path().read_text(encoding="utf-8"))
        self.assertEqual(record["demand_source"], "active-defect")
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("〔活性缺陷〕", evidence)

    def test_snapshot_report_json_carries_distribution(self):
        """ADR §2.2.2：_report_to_json +1 键（demand_source_distribution）."""
        analysis = ct.run_dependency_analysis(_FIXTURE_TRACKER, [])
        report_json = analysis["snapshot"]["report_json"]
        self.assertIn("demand_source_distribution", report_json)
        dist = report_json["demand_source_distribution"]
        self.assertEqual(dist["legacy"], 3)  # fixture 三行均无〔标注〕
        self.assertEqual(dist["user-named"], 0)

    def test_schema_version_stays_one_additive(self):
        """additive 先例（FIX-271）：TRIAGE_SCHEMA_VERSION 保持 1——
        demand_source 键为 additive，既有读者（Check 32 只验四步）零破坏."""
        summary = self._run()
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(self._record_path().read_text(encoding="utf-8"))
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(ct.TRIAGE_SCHEMA_VERSION, 1)


# ─── FEAT-077 增量 / ADR-021 §2.2.1 修订通道（F-P1-3，R1 处置 a）─────────────
#
# append-only 事件流：`.governance/change-triage/{TASK_ID}.demand-revisions.jsonl`
# ——triage record 本体不可变原则不破；`.jsonl` 后缀不被 load_triage_records
# 的 glob("*.json") 误读。事件 schema：
#   {"event_id", "task_id", "from", "to",
#    "basis_kind": "user-quote|dec-ref|session-record",
#    "demand_basis", "revised_by", "revised_at"}
# `from` 由写入器从当前 resolve 结果派生（调用方不传，防伪造起点）。
class DemandRevisionChannelTests(unittest.TestCase):
    """append_demand_revision / load_demand_revisions — 修订通道五例+边界."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctrev_")
        self.gov = _governance_dir(self.tmpdir)
        # 初始 record：经 run_triage 窗口协议缺省入账（machine-signal）.
        self.base = ct.run_triage(
            task_id="FIX-120", title="window task", priority="P1",
            target_version="0.73.0", depends_on=["FIX-100"],
            files=["skills/software-project-governance/infra/x.py"],
            reason="revision channel fixture",
            plan_tracker_text=_FIXTURE_TRACKER,
            current_version="0.72.0", governance_dir=self.gov)
        assert not self.base.get("error"), self.base
        self.record_path = self.gov / "change-triage" / "FIX-120.json"
        self.record_before = self.record_path.read_bytes()
        self.events_path = (self.gov / "change-triage"
                            / "FIX-120.demand-revisions.jsonl")

    def _revise(self, **overrides):
        kwargs = {
            "task_id": "FIX-120",
            "to": "user-named",
            "demand_basis": "用户原话：这条是我点名的（DEC-286(7) 演示锚）",
            "basis_kind": "user-quote",
            "revised_by": "Coordinator",
            "governance_dir": self.gov,
        }
        kwargs.update(overrides)
        return ct.append_demand_revision(**kwargs)

    def test_valid_revision_appends_derived_from_event(self):
        summary = self._revise()
        self.assertFalse(summary.get("error"), summary)
        self.assertTrue(self.events_path.is_file())
        lines = [ln for ln in
                 self.events_path.read_text(encoding="utf-8").splitlines()
                 if ln.strip()]
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["event_id"], "DSR-FIX-120-001")
        self.assertEqual(event["task_id"], "FIX-120")
        # from 由写入器从当前 resolve 派生（record=machine-signal）——调用方
        # 未传，伪造起点不可能.
        self.assertEqual(event["from"], "machine-signal")
        self.assertEqual(event["to"], "user-named")
        self.assertEqual(event["basis_kind"], "user-quote")
        self.assertIn("用户原话", event["demand_basis"])
        self.assertEqual(event["revised_by"], "Coordinator")
        self.assertRegex(event["revised_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
        # record 本体字节不变（不可变原则）.
        self.assertEqual(self.record_path.read_bytes(), self.record_before)
        # 机写 evidence 留痕（窗口期补救路径，ADR §2.2.1 L131）.
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("DSR-FIX-120-001", evidence)
        self.assertIn("〔用户点名〕", evidence)

    def test_second_revision_derives_from_previous_event(self):
        first = self._revise()
        self.assertFalse(first.get("error"), first)
        second = self._revise(to="active-defect",
                              demand_basis="活性缺陷证据锚：EVD-900",
                              basis_kind="dec-ref")
        self.assertFalse(second.get("error"), second)
        events = [json.loads(ln) for ln in
                  self.events_path.read_text(encoding="utf-8").splitlines()
                  if ln.strip()]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["event_id"], "DSR-FIX-120-002")
        # 链式派生：from = 上一事件终值（最新修订事件 > record）.
        self.assertEqual(events[1]["from"], "user-named")
        self.assertEqual(events[1]["to"], "active-defect")
        self.assertEqual(self.record_path.read_bytes(), self.record_before)

    def test_revision_without_record_fails_closed(self):
        summary = self._revise(task_id="FIX-999")
        self.assertIn("error", summary)
        self.assertIn("triage record", summary["error"])
        self.assertFalse(
            (self.gov / "change-triage" / "FIX-999.demand-revisions.jsonl")
            .exists())

    def test_revision_without_basis_fails_closed(self):
        summary = self._revise(demand_basis="  ")
        self.assertIn("error", summary)
        self.assertIn("demand_basis", summary["error"])
        self.assertFalse(self.events_path.exists())

    def test_revision_invalid_to_fails_closed(self):
        for bad in ("wild", "user_named", "USER-NAMED-SUFFIX"):
            summary = self._revise(to=bad)
            self.assertIn("error", summary, bad)
            self.assertFalse(self.events_path.exists(), bad)

    def test_revision_invalid_basis_kind_fails_closed(self):
        summary = self._revise(basis_kind="guess")
        self.assertIn("error", summary)
        self.assertIn("basis_kind", summary["error"])
        self.assertFalse(self.events_path.exists())

    def test_malformed_task_id_fails_closed(self):
        # FEAT-077 R1 P3-3: the malformed-task_id arm of the five-way
        # fail-closed validation had no dedicated test (FIX-999 above is a
        # well-formed id with no record — a DIFFERENT arm). One-line
        # negative: garbage shape → error, zero writes anywhere.
        summary = self._revise(task_id="garbage")
        self.assertIn("error", summary)
        self.assertIn("PREFIX-NNN", summary["error"])
        self.assertFalse(self.events_path.exists())
        for path in (self.gov / "change-triage").glob("*"):
            self.assertNotIn("garbage", path.name)

    def test_failed_evidence_rollback_truncates_existing_stream(self):
        # FEAT-077 R1 P3-2: the rollback TRUNCATE branch (stream already
        # exists → restore prior length after a failed evidence append) had
        # no direct test — the existing suite only covered the
        # created→unlink branch. Green-by-coverage: the branch itself was
        # already correct (R1 §2 verified by read); this test pins it.
        first = self._revise()
        self.assertFalse(first.get("error"), first)
        prior_bytes = self.events_path.read_bytes()
        prior_lines = [ln for ln in prior_bytes.decode("utf-8").splitlines()
                       if ln.strip()]
        self.assertEqual(len(prior_lines), 1)
        # Second revision with an UNWRITABLE evidence path: the event line
        # lands first, the evidence append fails, the stream must roll
        # back to its prior single-event length (no half-written state).
        second = self._revise(
            to="active-defect",
            demand_basis="活性缺陷证据锚：EVD-901",
            basis_kind="dec-ref",
            evidence_path=self.gov / "nonexistent-dir"
                          / "evidence-log.md")
        self.assertIn("error", second, second)
        after_lines = [ln for ln in
                       self.events_path.read_text(encoding="utf-8").splitlines()
                       if ln.strip()]
        self.assertEqual(len(after_lines), 1,
                         "failed revision must leave no half-written state")
        self.assertEqual(self.events_path.read_bytes(), prior_bytes)
        self.assertEqual(self.record_path.read_bytes(), self.record_before)

    def test_revision_normalizes_case_insensitively(self):
        summary = self._revise(to="USER-NAMED")
        self.assertFalse(summary.get("error"), summary)
        events = [json.loads(ln) for ln in
                  self.events_path.read_text(encoding="utf-8").splitlines()
                  if ln.strip()]
        self.assertEqual(events[0]["to"], "user-named")

    def test_jsonl_not_globbed_by_load_triage_records(self):
        self.assertFalse(self._revise().get("error"))
        records = ct.load_triage_records(self.gov)
        self.assertEqual([r["task_id"] for r in records], ["FIX-120"])
        self.assertTrue(all("_record_path" in r for r in records))

    def test_loader_returns_events_and_skips_malformed(self):
        self.assertFalse(self._revise().get("error"))
        # 手工追加一行垃圾 + 一行合法事件（模拟历史损坏行——loader 保守跳过）.
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write("this is not json {\n")
            fh.write(json.dumps({
                "event_id": "DSR-FIX-120-003", "task_id": "FIX-120",
                "from": "user-named", "to": "machine-signal",
                "basis_kind": "session-record", "demand_basis": "会话记录锚",
                "revised_by": "Coordinator", "revised_at": "2026-09-29T12:00:00",
            }) + "\n")
        events = ct.load_demand_revisions(self.gov)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["to"], "machine-signal")

    def test_evidence_failure_rolls_back_event_append(self):
        """Never-raises + best-effort all-or-nothing：evidence 追加失败时回滚
        刚追加的事件行（恢复 append 前长度），不留半写状态."""
        bad_evidence = self.gov / "no-such-dir" / "evidence-log.md"
        summary = self._revise(evidence_path=bad_evidence)
        self.assertIn("error", summary)
        self.assertIn("evidence", summary["error"])
        self.assertFalse(self.events_path.exists())

    def test_never_raises_on_missing_governance_dir(self):
        summary = self._revise(governance_dir=self.gov / "ghost" / "deep")
        self.assertIn("error", summary)  # record 不存在分支命中（目录缺失）


# ─── FEAT-111 / DEC-377④ — prior-art intake gate ────────────────────────────
#
# 设计/研究类任务族（FEAT/DESIGN/RESEARCH/AUDIT）triage 时 MUST 附外部输入面
# （先例/竞品/外部证据引用），缺失或占位串 → fail-closed 拒收（exit 2 零写入）；
# 执行/修复类（FIX/REL 等族）豁免并以 prior_art_required=false 披露。
# 分类表 = 仓库既有任务族词汇的语义子集（task_priority._TASK_FAMILY_PREFIXES
# 派生，不发明新体系——AUDIT-160 路线 C「工程效能系统活动分型」先例）。


class PriorArtIntakeTests(unittest.TestCase):
    """run_triage intake — design/research families require a prior-art
    external-input face (fail-closed); execution families exempt with
    disclosure (FEAT-111 / DEC-377④)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctpa_")
        self.gov = _governance_dir(self.tmpdir)

    def _run(self, **overrides):
        kwargs = {
            "task_id": "FEAT-201",
            "title": "new design-class task",
            "priority": "P1",
            "target_version": "0.73.0",
            "depends_on": ["FIX-100"],
            "files": ["skills/software-project-governance/infra/x.py"],
            "reason": "FEAT-111 fixture",
            "plan_tracker_text": _FIXTURE_TRACKER,
            "current_version": "0.72.0",
            "governance_dir": self.gov,
        }
        kwargs.update(overrides)
        return ct.run_triage(**kwargs)

    def test_design_family_without_prior_art_fails_closed(self):
        summary = self._run()
        self.assertIn("error", summary)
        self.assertIn("prior-art", summary["error"])
        self.assertFalse((self.gov / "change-triage" / "FEAT-201.json").exists())
        evidence = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("TRIAGE-FEAT-201", evidence)

    def test_design_family_placeholder_entries_fail_closed(self):
        for bad in ("", "  ", "TO_BE_DEFINED", "to be defined", "待定",
                    "暂无", "n/a", "N/A", "占位"):
            summary = self._run(prior_art=[bad])
            self.assertIn("error", summary, bad)
            self.assertIn("prior-art", summary["error"], bad)
            self.assertFalse(
                (self.gov / "change-triage" / "FEAT-201.json").exists(), bad)

    def test_design_family_mixed_list_with_one_placeholder_fails_closed(self):
        summary = self._run(
            prior_art=["Rust RFC 2333 prior_art 节", "待补"])
        self.assertIn("error", summary)
        self.assertIn("prior-art", summary["error"])
        self.assertFalse((self.gov / "change-triage" / "FEAT-201.json").exists())

    def test_legit_entry_containing_placeholder_word_is_not_rejected(self):
        """Placeholder judgement is FULL-match on the stripped entry — an
        honest citation that merely CONTAINS a placeholder-family word
        (e.g. 「（无直接 unknown 先例）」) must NOT be rejected."""
        entry = "Rust RFC 2333 prior_art（本设计无直接 unknown 先例，取其节结构）"
        summary = self._run(prior_art=[entry])
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (self.gov / "change-triage" / "FEAT-201.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["prior_art"], [entry])

    def test_design_family_with_prior_art_writes_record_with_field(self):
        entries = [
            "Rust RFC 2333 prior_art（提案模板常设先例节）",
            "WIPO TISC prior-art 检索指南（授权前强制检索）",
        ]
        summary = self._run(prior_art=entries)
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (self.gov / "change-triage" / "FEAT-201.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["prior_art"], entries)
        self.assertTrue(record["prior_art_required"])

    def test_execution_family_without_prior_art_exempt_with_disclosure(self):
        summary = self._run(task_id="FIX-103")
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["prior_art"], [])
        self.assertFalse(record["prior_art_required"])

    def test_execution_family_with_prior_art_records_entries(self):
        entries = ["竞品 X 的同类门禁文档（自愿引用，非强制）"]
        summary = self._run(task_id="FIX-103", prior_art=entries)
        self.assertFalse(summary.get("error"), summary)
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["prior_art"], entries)
        self.assertFalse(record["prior_art_required"])

    def test_required_families_subset_of_task_family_vocabulary(self):
        """Ratchet：分类表成员 MUST 全部来自仓库权威任务族词汇
        （task_priority._TASK_FAMILY_PREFIXES）——禁止发明新前缀。"""
        import task_priority
        self.assertLessEqual(
            ct.PRIOR_ART_REQUIRED_FAMILIES,
            set(task_priority._TASK_FAMILY_PREFIXES))
        for family in ("FEAT", "DESIGN", "RESEARCH", "AUDIT"):
            self.assertIn(family, ct.PRIOR_ART_REQUIRED_FAMILIES)


class PriorArtCheck32Tests(unittest.TestCase):
    """Check 32 record-validity face — post-boundary design/research
    records without a valid prior-art face FAIL; historical (pre-boundary
    / undated) and execution-family records stay exempt."""

    def _record(self, task_id="FEAT-201", created_at=None, prior_art=None,
                include_prior_art=True):
        record = _record(task_id=task_id)
        if created_at is not None:
            record["created_at"] = created_at
        if include_prior_art:
            record["prior_art"] = prior_art
        return record

    def test_design_record_without_prior_art_fails_validity(self):
        record = self._record(created_at="2026-10-29", include_prior_art=False)
        issues = td.validate_triage_record(record)
        self.assertTrue(any("prior-art" in i for i in issues), issues)

    def test_design_record_empty_prior_art_list_fails_validity(self):
        record = self._record(created_at="2026-10-29", prior_art=[])
        issues = td.validate_triage_record(record)
        self.assertTrue(any("prior-art" in i for i in issues), issues)

    def test_design_record_placeholder_entry_fails_validity(self):
        record = self._record(
            created_at="2026-10-29", prior_art=["Rust RFC 2333", "TO_BE_DEFINED"])
        issues = td.validate_triage_record(record)
        self.assertTrue(any("prior-art" in i for i in issues), issues)

    def test_design_record_with_valid_entries_passes_validity(self):
        record = self._record(
            created_at="2026-10-29",
            prior_art=["Rust RFC 2333 prior_art", "WIPO TISC 检索指南"])
        issues = td.validate_triage_record(record)
        self.assertFalse(
            [i for i in issues if "prior-art" in i], issues)

    def test_pre_boundary_design_record_exempt(self):
        """边界=门禁生效日 2026-10-29：此前入账的设计/研究类记录（含
        FEAT-111 自身 2026-10-28 的 triage 记录——门禁实现落地前入账，
        不可变记录无法追溯补先例面）豁免。"""
        record = self._record(created_at="2026-10-28", include_prior_art=False)
        issues = td.validate_triage_record(record)
        self.assertFalse([i for i in issues if "prior-art" in i], issues)

    def test_missing_created_at_treated_as_pre_boundary(self):
        """Conservative read: a record without ``created_at``（测试夹具/历史
        形态）is exempt from the prior-art face — the CLI fail-closed gate is
        the primary enforcement for fresh intake（与 Check-32 既有既知限制
        同口径）。"""
        record = self._record(include_prior_art=False)
        issues = td.validate_triage_record(record)
        self.assertFalse([i for i in issues if "prior-art" in i], issues)

    def test_execution_family_record_not_enforced(self):
        record = self._record(
            task_id="FIX-102", created_at="2026-10-28", include_prior_art=False)
        issues = td.validate_triage_record(record)
        self.assertFalse([i for i in issues if "prior-art" in i], issues)

    def test_check32_integration_design_record_missing_prior_art_fails(self):
        tmpdir = tempfile.mkdtemp(prefix="ct32pa_")
        gov = _governance_dir(tmpdir)
        (gov / "plan-tracker.md").write_text(_FIXTURE_TRACKER, encoding="utf-8")
        (gov / "change-triage").mkdir(exist_ok=True)
        record = self._record(created_at="2026-10-29", include_prior_art=False)
        (gov / "change-triage" / "FEAT-201.json").write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8")
        result = td.check_change_triage(
            root=Path(tmpdir), governance_dir=gov,
            verify_path=_INFRA_DIR / "verify_workflow.py")
        self.assertEqual(result["verdict"], "FAIL")
        self.assertTrue(any("prior-art" in i for i in result["issues"]),
                        result["issues"])


class PriorArtGateCliTests(unittest.TestCase):
    """CLI subprocess — the --prior-art flag wires the intake gate
    (FEAT-111): design-family intake without it exits 2; with valid
    references the record carries the entries."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctpacli_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        from checks.version import extract_skill_version

        self.planned = extract_skill_version(_INFRA_DIR.parent / "SKILL.md")
        self.assertTrue(self.planned, "SKILL.md frontmatter version is missing")
        tracker = _FIXTURE_TRACKER.replace(
            "| **0.75.0** | **规划** |",
            f"| **{self.planned}** | **规划** |")
        (self.gov / "plan-tracker.md").write_text(tracker, encoding="utf-8")

        from loop_workflow import start
        start(self.root, unit_id="FIX-100", tier="inner", goal="Establish input",
              acceptance="The input specified by FIX-100 is available")

    def _run_cli(self, *extra):
        argv = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                "change-triage", "--project-root", str(self.root),
                "--demand-source", "machine-signal"]
        if "--acceptance" not in extra:
            argv.extend(["--acceptance", "Observe the requested behavior in the scoped file"])
        return subprocess.run(
            argv + list(extra),
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )

    def test_cli_design_family_without_prior_art_exits_two(self):
        done = self._run_cli(
            "--task", "FEAT-201", "--title", "t", "--priority", "P1",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
        )
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertFalse((self.gov / "change-triage" / "FEAT-201.json").exists())

    def test_cli_design_family_with_prior_art_writes_record(self):
        done = self._run_cli(
            "--task", "FEAT-201", "--title", "t", "--priority", "P1",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
            "--prior-art", "https://agentskills.io/specification",
            "--prior-art", "https://spec.commonmark.org/0.31.2/;Rust RFC 2333,WIPO TISC",
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        record = json.loads(
            (self.gov / "change-triage" / "FEAT-201.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(
            record["prior_art"],
            ["https://agentskills.io/specification", "https://spec.commonmark.org/0.31.2/",
             "Rust RFC 2333", "WIPO TISC"])
        self.assertTrue(record["prior_art_required"])

    def test_cli_execution_family_without_prior_art_still_passes(self):
        done = self._run_cli(
            "--task", "FIX-103", "--title", "t", "--priority", "P2",
            "--version", self.planned, "--depends-on", "FIX-100",
            "--files", "skills/software-project-governance/infra/x.py",
            "--reason", "r",
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        record = json.loads(
            (self.gov / "change-triage" / "FIX-103.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["prior_art"], [])
        self.assertFalse(record["prior_art_required"])


class IntakeAuthorityTests(unittest.TestCase):
    """FIX-679: the intake declaration, the root contract and loop start agree
    on one authority field; an unspecified authority is a string, never None."""

    PHRASE = "授权人可未指定；未指定时不能改验收标准"

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ctauth_")
        self.root = Path(self.tmpdir)
        self.gov = _governance_dir(self.tmpdir)
        from checks.version import extract_skill_version

        self.planned = extract_skill_version(_INFRA_DIR.parent / "SKILL.md")
        tracker = _FIXTURE_TRACKER.replace(
            "| **0.75.0** | **规划** |",
            f"| **{self.planned}** | **规划** |")
        (self.gov / "plan-tracker.md").write_text(tracker, encoding="utf-8")
        from loop_workflow import start

        start(self.root, unit_id="FIX-100", tier="inner", goal="Establish input",
              acceptance="The input specified by FIX-100 is available")

    def _run_cli(self, *extra):
        argv = [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
                "change-triage", "--project-root", str(self.root),
                "--demand-source", "machine-signal",
                "--acceptance", "Observe the requested behavior in the scoped file"]
        return subprocess.run(argv + list(extra), capture_output=True, text=True,
                              encoding="utf-8", timeout=60)

    def _record(self, task):
        return json.loads((self.gov / "change-triage" / (task + ".json"))
                          .read_text(encoding="utf-8"))

    def _runtime(self):
        return self.gov / "flow-unit-runtime.json"

    def _status(self, unit):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.root), "loop", "status", "--unit", unit, "--json"],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_intake_records_a_designated_authority_in_declaration_and_root_contract(self):
        done = self._run_cli("--task", "NEW-930", "--title", "Record authority", "--priority", "P2",
                             "--files", "src/authority.py", "--authority", "Alice")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self._record("NEW-930")["loop_intake"]["authority"], "Alice")
        self.assertEqual(self._status("NEW-930")["root_contract"]["authority"], "Alice")

    def test_intake_without_authority_records_the_unspecified_string(self):
        done = self._run_cli("--task", "NEW-931", "--title", "No authority", "--priority", "P2",
                             "--files", "src/authority.py")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self._record("NEW-931")["loop_intake"]["authority"], "未指定")
        self.assertEqual(self._status("NEW-931")["root_contract"]["authority"], "未指定")

    def test_blank_authority_is_the_unspecified_string(self):
        done = self._run_cli("--task", "NEW-932", "--title", "Blank authority", "--priority", "P2",
                             "--files", "src/authority.py", "--authority", "   ")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self._record("NEW-932")["loop_intake"]["authority"], "未指定")

    def test_authority_with_control_characters_is_refused_without_writes(self):
        done = self._run_cli("--task", "NEW-933", "--title", "Bad authority", "--priority", "P2",
                             "--files", "src/authority.py", "--authority", "Ali\u0001ce")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["code"], "control_character")
        self.assertFalse((self.gov / "change-triage" / "NEW-933.json").exists())

    def test_padded_authority_values_are_recorded_normalized(self):
        marker = self._run_cli("--task", "NEW-935", "--title", "Padded marker", "--priority", "P2",
                               "--files", "src/authority.py", "--authority", " 未指定 ")
        self.assertEqual(marker.returncode, 0, marker.stdout + marker.stderr)
        self.assertEqual(self._record("NEW-935")["loop_intake"]["authority"], "未指定")
        self.assertEqual(self._status("NEW-935")["root_contract"]["authority"], "未指定")
        named = self._run_cli("--task", "NEW-936", "--title", "Padded name", "--priority", "P2",
                              "--files", "src/authority.py", "--authority", " Alice ")
        self.assertEqual(named.returncode, 0, named.stdout + named.stderr)
        self.assertEqual(self._record("NEW-936")["loop_intake"]["authority"], "Alice")
        self.assertEqual(self._status("NEW-936")["root_contract"]["authority"], "Alice")

    def test_replay_requires_the_same_authority_and_accepts_legacy_records(self):
        args = ("--task", "NEW-934", "--title", "Replay authority", "--priority", "P2",
                "--files", "src/replay.py", "--authority", "Alice")
        first = self._run_cli(*args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        same = self._run_cli(*args)
        self.assertEqual(same.returncode, 0, same.stdout + same.stderr)
        self.assertTrue(json.loads(same.stdout)["replayed"])
        different = self._run_cli(*[value if value != "Alice" else "Bob" for value in args])
        self.assertEqual(different.returncode, 2, different.stdout + different.stderr)
        self.assertIn("immutable intake record", json.loads(different.stdout)["error"])

        # A pre-fix record and root contract have no authority key at all; the
        # replay normalizes both sides to the unspecified string.
        record_path = self.gov / "change-triage" / "NEW-934.json"
        record = self._record("NEW-934")
        record["loop_intake"].pop("authority", None)
        record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        state = json.loads(self._runtime().read_text(encoding="utf-8"))
        unit = next(u for u in state["flow_units"] if u["flow_unit_id"] == "NEW-934")
        unit["root_contract"].pop("authority", None)
        self._runtime().write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        legacy = self._run_cli("--task", "NEW-934", "--title", "Replay authority", "--priority", "P2",
                               "--files", "src/replay.py")
        self.assertEqual(legacy.returncode, 0, legacy.stdout + legacy.stderr)
        self.assertTrue(json.loads(legacy.stdout)["replayed"])
        # Explicitly naming the unspecified value is the same legacy reading.
        explicit = self._run_cli("--task", "NEW-934", "--title", "Replay authority", "--priority", "P2",
                                 "--files", "src/replay.py", "--authority", "未指定")
        self.assertEqual(explicit.returncode, 0, explicit.stdout + explicit.stderr)
        self.assertTrue(json.loads(explicit.stdout)["replayed"])

    def test_change_triage_help_states_the_unspecified_authority_consequence(self):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py"),
             "change-triage", "--help"],
            capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(self.PHRASE, proc.stdout)
        self.assertIn("--authority", proc.stdout)


class Check26ExpiredLockNotBlockingTests(unittest.TestCase):
    """FIX-709 / design 7.3: ``expired_lock`` left the blocking set — Check 26
    still reports it (WARN, with the cleanup advice) but the section adds
    nothing to the issue count; every other lock issue type still blocks."""

    def _section(self, issues):
        import io
        from contextlib import redirect_stdout

        import health_governance_sections
        from release_check_bindings import lock_issue_is_blocking

        result = {"skipped": None, "issues": issues,
                  "active_task_count": 1, "file_lock_count": 1}
        with redirect_stdout(io.StringIO()) as out:
            count = health_governance_sections.section_26_locks(
                lambda: result, lock_issue_is_blocking)
        return count, out.getvalue()

    def test_expired_lock_is_reported_but_not_counted(self):
        count, output = self._section([{
            "type": "expired_lock",
            "detail": "file_locks['x'] expired — stale lock should be "
                      "cleaned up.",
        }])
        self.assertEqual(count, 0)
        self.assertIn("expired_lock", output)
        self.assertIn("0 blocking", output)

    def test_live_conflict_types_still_block(self):
        count, output = self._section([
            {"type": "multi_lock_conflict", "detail": "x"}])
        self.assertEqual(count, 1)
        self.assertIn("1 blocking", output)


if __name__ == "__main__":
    unittest.main()
