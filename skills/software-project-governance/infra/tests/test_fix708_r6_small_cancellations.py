"""FIX-708 R6 — small cancellations and the review follow-ups.

Basis: redo-rules.r0.md §7 and §2 items 17/21/22/24/33-35; DEC-638, DEC-639,
DEC-640 and P11. R4 notes 1-7 and RN N-2..N-8 are included as text and
coverage follow-ups. K-chain limit/escalation/path-switch wording is untouched.
"""

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
SPG = ROOT / "skills/software-project-governance"
PROTOCOL = SPG / "references/behavior-protocol.md"
SKILL = SPG / "SKILL.md"
E2E_SKILL = ROOT / "project/e2e-test-project/skills/software-project-governance/SKILL.md"
DETAILS = SPG / "references/behavior-contract-details.md"
BOUNDARY = SPG / "references/interaction-boundary.md"
COMMUNICATION = SPG / "references/agent-communication-protocol.md"
MAPPING = SPG / "references/loop-role-mapping.md"
DECISION_LOG_TEMPLATE = SPG / "core/templates/decision-log.md"
SCENARIO_C = ROOT / "commands/governance/scenario-c.md"
E2E_SCENARIO_C = ROOT / "project/e2e-test-project/commands/governance/scenario-c.md"
UPDATE = ROOT / "commands/governance-update.md"
CLEANUP = ROOT / "commands/governance-cleanup.md"
REVIEW = ROOT / "commands/governance-review.md"
STAGE_TESTING = ROOT / "skills/stage-testing/SKILL.md"
CODE_REVIEW = ROOT / "skills/code-review/SKILL.md"
TEST_REVIEW = ROOT / "skills/test-review/SKILL.md"
RELEASE_REVIEW = ROOT / "skills/release-review/SKILL.md"
TECH_REVIEW = ROOT / "skills/tech-review/SKILL.md"
QUESTION_BATCH = SPG / "infra/question_batch.py"
R4_TEST = SPG / "infra/tests/test_fix708_r4_review_verdicts.py"


def read(path):
    return path.read_text(encoding="utf-8")


class SmallCancellationTests(unittest.TestCase):
    def test_b2_repairs_or_reworks_without_asking(self):
        skill = read(SKILL)
        self.assertIn(
            "任一检查失败 → 列出差距 → 程序性缺口立即修；实质性缺口按验收契约返工；"
            "只有接受风险、绕过 Gate、改范围才按 B3 问。",
            skill,
        )
        self.assertNotIn("征求用户是否立即修复", skill)
        self.assertEqual(skill, read(E2E_SKILL))

    def test_review_type_is_inferred_without_asking(self):
        text = read(REVIEW)
        self.assertIn("触发独立审查（类型按单元阶段与改动路径推定，可显式指定）", text)
        self.assertIn("审查类型已按单元阶段与改动路径推定", text)
        self.assertNotIn("交互式选择审查类型", text)
        self.assertNotIn("用户指定或交互选择", text)

    def test_defect_severity_is_a_technical_judgment(self):
        text = read(STAGE_TESTING)
        self.assertIn(
            "严重级别是技术判断，由负责角色按验收契约定并记录；"
            "接受已知风险或绕过 Gate 仍由用户裁决。",
            text,
        )
        self.assertNotIn("阻塞或关键缺陷须由用户确认严重级别", text)

    def test_dri_decides_within_scope_without_asking(self):
        self.assertIn(
            "先按 SKILL.md B3 三关判定：执行方式、技术方案、已确认方向内的排序由 DRI 自己定并记录；"
            "只有改范围、另行授权、不可逆操作、风险接受才请示。",
            read(BOUNDARY),
        )

    def test_hold_does_not_wait_for_authorization(self):
        # FIX-708 R6R N-3: the HOLD boundary note keeps its closing period.
        # FIX-690 K6 / RM-N4 (DEC-592(1), DEC-640, P11): the sentence is now
        # checked against the code — a HOLD result carries no candidates for
        # that goal, the default line discloses only, and only the resume path
        # (path switch) produces candidates again.
        text = read(DETAILS)
        for rule in (
            "`HOLD` 只披露预算停止状态并保存 checkpoint，不等待授权；",
            "默认线只披露并排期补审、不拦无关新工作；",
            "处于 `HOLD` 的结果不带该目标的候选",
            "恢复运行之后才出候选",
            "对阻断写的是仅用户经裁决授权后可恢复",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)
        self.assertIn("（HOLD 状态机本身由 K 链的目标桥核对）。", text)
        self.assertNotIn("提示收尾、保存 checkpoint 或等待授权", text)
        self.assertNotIn("默认线不禁止补选该目标的新工作", text)

    def test_agent_loss_continues_without_a_user_menu(self):
        # FIX-708 R6R N-2: the escalation lead-in states that agent loss
        # does not go through AskUserQuestion.
        text = read(COMMUNICATION)
        self.assertIn(
            "工作流换通道或换做法继续并披露——重试一次、换 general-purpose、"
            "按 C8 记降级证据；不让用户选自己做不到的办法。",
            text,
        )
        self.assertIn("Agent 丢失不走 AskUserQuestion", text)
        self.assertNotIn("(1) 修复宿主能力 (2) 接受永久降级 (3) 放弃任务 (4) 重试一次", text)

    def test_subagent_clarification_checks_materials_first(self):
        self.assertIn(
            "Coordinator 先查材料、按技术判断回答，只有缺的确实是 B3 场景集里的东西才向用户问",
            read(COMMUNICATION),
        )


class ArchiveUpdateCleanupTests(unittest.TestCase):
    def test_scenario_c_archives_automatically_and_keeps_irreversible_asks(self):
        text = read(SCENARIO_C)
        self.assertIn("AskUserQuestion 呈现升级摘要，征询确认", text)
        self.assertIn(
            "可逆归档（移动＋完整性校验、留副本）自动执行并留存 dry-run 报告，完成后并列清单通知",
            text,
        )
        self.assertIn("不可恢复删除、清空仍先确认", text)
        self.assertNotIn("呈现 dry-run 报告并通过 AskUserQuestion 确认", text)
        self.assertNotIn("用户确认后才执行迁移", text)
        self.assertEqual(text, read(E2E_SCENARIO_C))

    def test_governance_update_is_automatic_after_dry_run(self):
        # FIX-708 R6R N-1: the template bracket keeps the confirm-before-run
        # wording (FEAT-035); the dry-run bracket is not the template text.
        text = read(UPDATE)
        self.assertIn("升级前一次确认", text)
        self.assertIn("先 dry-run 展示写入清单与回滚方式", text)
        self.assertIn("可逆的受管段更新展示后自动执行并通知", text)
        self.assertIn("不发起 AskUserQuestion", text)
        self.assertIn("不可恢复删除仍先确认", text)
        self.assertIn("bootstrap 升级（提示 + 确认后执行——FEAT-035）", text)
        self.assertNotIn("bootstrap 升级（dry-run 后自动执行并通知）", text)
        self.assertNotIn("用户确认前不执行任何写操作", text)

    def test_governance_update_decision_row_has_eleven_columns(self):
        # FIX-708 R6R N-5: the row must match the decision-log template and
        # name the actual drafter (M9's coordinator form).
        # FIX-708 RN2 N-4 (REVIEW-FIX-708-R10): the column count is read from
        # the template header, so a header that changes its column count
        # turns this red instead of passing on a stale constant.
        text = read(UPDATE)
        line, = [row for row in text.splitlines()
                 if row.startswith("- 新增一条决策记录：")]
        row = line.split("`", 2)[1]
        cells = [cell.strip() for cell in row.split("|")]
        header, = [row for row in read(DECISION_LOG_TEMPLATE).splitlines()
                   if row.startswith("| 编号 |")]
        columns = [cell.strip() for cell in header.strip("|").split("|")]
        self.assertEqual(len(cells), len(columns))
        self.assertEqual(cells[8], "协调者")

    def test_entry_skill_archives_without_a_second_confirmation(self):
        # FIX-708 R6R M-1 (design §2 item 33; DEC-638/DEC-639/P11): the
        # resident entry must not keep Scenario C's cancelled archive ask.
        text = read(SKILL)
        self.assertIn(
            "取得实际归档清单；有候选就直接去掉 `--dry-run` 执行，"
            "dry-run 报告留存并随升级摘要并列清单通知",
            text,
        )
        self.assertNotIn(
            "仅在有候选且用户确认该清单后执行同一命令去掉 `--dry-run`",
            text,
        )
        self.assertEqual(text, read(E2E_SKILL))

    def test_governance_cleanup_still_confirms_irreversible_deletion(self):
        text = read(CLEANUP)
        self.assertIn("Step 3: 用户确认（删除/清空仍确认）", text)
        self.assertIn("本命令只做不可恢复的删除与清空，仍须确认", text)
        self.assertIn("删除/清空仍须用户确认后才执行", text)


class ReviewFollowUpTests(unittest.TestCase):
    def test_test_review_qualifier_and_coverage_gap(self):
        text = read(TEST_REVIEW)
        self.assertIn(
            "不改变结果正确性的完整性、一致性、措辞类发现记备注，覆盖缺口按阻塞处理",
            text,
        )
        self.assertIn("结论标准按 M7.4 C4：必改限错误/不安全/违反裁决", text)

    def test_code_review_matches_c4_and_names_the_reverify_return(self):
        # FIX-708 R6R N-6: say what is missing and give no conclusion before
        # the BLOCKED endpoint.
        # FIX-708 RN2 N-3 (REVIEW-FIX-708-R10): the middle of the chain is
        # pinned too — the workflow supplies the permission, the
        # reverification or another reviewer, then dispatches the review again.
        text = read(CODE_REVIEW)
        self.assertIn("先向协调者说明缺什么、不出结论", text)
        self.assertIn("由工作流补权限、补验或换审查者，补验后重新派审", text)
        self.assertLess(
            text.index("先向协调者说明缺什么、不出结论"),
            text.index("仍无法判定才返回 `BLOCKED`"),
        )
        self.assertIn(
            "不改变结果正确性的完整性、一致性、措辞类发现记备注，随下一版处理",
            text,
        )

    def test_release_review_excludes_authorization_from_non_convergence(self):
        self.assertIn("发布与回滚授权不属「不收敛」", read(RELEASE_REVIEW))

    def test_tech_review_has_the_c4_pointer(self):
        # FIX-708 R6R N-7: the reverification wording matches code-review and
        # loop-role-mapping.
        text = read(TECH_REVIEW)
        self.assertIn("结论标准按 M7.4 C4：必改限错误/不安全/违反裁决", text)
        self.assertIn(
            "需要补验时，先向协调者说明缺什么、不出结论，补验后重新派审",
            text,
        )

    def test_loop_role_mapping_requires_reverification_before_block(self):
        self.assertIn(
            "需要补验的，先向协调者说明缺什么、不出结论，补验后重新派审；"
            "仍无法判定才保留阻断",
            read(MAPPING),
        )

    def test_r4_test_pins_the_must_fix_half_and_has_no_unused_path_insert(self):
        text = read(R4_TEST)
        self.assertIn('self.assertIn("必改限错误/不安全/违反裁决", text)', text)
        self.assertNotIn("sys.path.insert", text)

    def test_revise_error_names_the_state(self):
        text = read(QUESTION_BATCH)
        self.assertIn("只有状态为已登记的事项可改写", text)
        self.assertNotIn("已登记且尚未问出的事项可改写", text)


class ProtocolFollowUpTests(unittest.TestCase):
    def test_r020_infers_the_dri_without_asking(self):
        text = read(PROTOCOL)
        self.assertIn(
            "活跃任务缺少 DRI 时，按任务来源与单元执行角色推定 DRI 并记录；"
            "推不出时协调者指派；不问用户。",
            text,
        )
        self.assertNotIn("先确认责任人，再派发本轮工作", text)

    def test_r080_uses_the_research_result_without_stopping(self):
        text = read(PROTOCOL)
        self.assertIn(
            "预算耗尽后按已有调研结论定并披露；不因此停下或请求调整；"
            "继续执行链不是违规；超预算继续探测才是。",
            text,
        )
        self.assertNotIn("耗尽即停或经 AskUserQuestion 请求调整", text)

    def test_decision_maker_rows_use_the_m9_forms(self):
        text = read(PROTOCOL)
        full = "用户经提问单选选项，正文由协调者起草"
        self.assertIn(f"用户答复后的决定行：决策人写「{full}」", text)
        self.assertIn(f"披露只凭用户决定行关闭：决策人写「{full}」", text)
        self.assertIn("决策人写「用户（原话）」", text)
        self.assertNotIn("决策人写用户", text)
        self.assertNotIn("决策人写明用户", text)

    def test_m76a_points_at_the_takeover_section(self):
        self.assertIn(
            "等待超时按 TTL 计（默认 300 秒）；过期后的接管见 M7.6「锁 TTL 过期处理」",
            read(PROTOCOL),
        )

    def test_m58_exit_session_is_the_closeout_recommendation(self):
        self.assertIn("「换次会话继续」（即建议收工）", read(PROTOCOL))


if __name__ == "__main__":
    unittest.main()
