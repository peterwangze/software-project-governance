"""Per-occurrence deferral decisions in evidence and plan rows."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from checks import loop_gate_processor as gate


class DeferredContextTests(unittest.TestCase):
    def assert_hits(self, row, expected):
        hits = gate.scan_deferred_hits(row)
        self.assertEqual([(hit["word"], not hit["negative_context_hit"]) for hit in hits],
                         expected)
        for hit in hits:
            self.assertEqual(row[hit["start"]:hit["end"]], hit["word"])

    def test_archived_evidence_phrases(self):
        # Source excerpts retain the grammar of the three observed rows.
        self.assert_hits("过时残留当场勘正非登记待办）。用户影响: 获得=自动生效",
                         [("登记待", False)])
        self.assert_hits("全部 committed 退出候选池；无就绪候选",
                         [("候选池", False)])
        self.assert_hits("无 --no-verify）= P2 遗留待安排（需宿主插件安装面更新）。",
                         [("留待", True)])

    def test_archived_future_handoffs_and_work_limit_deferrals(self):
        cases = (
            ("两条对设计稿的小触点留到 R3 之后一并提给 Architect", "留到"),
            ("Coordinator 不改它的署名稿，留到 R3 之后的下一次 Architect 写入", "留到"),
            ("单元的 G6 应用因 WIP 预算已满而延后", "延后"),
            ("复验留到下轮收口，登记仍可继续", "留到"),
            ("合入因检查队列占用而延后", "延后"),
            ("切换留到验收通过后", "留到"),
            ("集成留到 v0.105.0", "留到"),
            ("复盘延后至 2027-01-09", "延后"),
            ("继续延后段落复查", "延后"),
        )
        for phrase, word in cases:
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [(word, True)])

    def test_postponement_notes_only_exempt_the_bound_action(self):
        cases = (
            ("按 DEC-914 批准的排期留到 R4 处理；另一项因预算而延后",
             [("留到", False), ("延后", True)]),
            ("按 DEC-120 已确认的交付计划延后至 2027-01-09，复验留到下周",
             [("延后", False), ("留到", True)]),
            ("引用 EVD-54 的「留到 R4 后」原文 | 另一项留到 R5 后",
             [("留到", False), ("留到", True)]),
            ("原先延后的校验已完成；当前复核尚未延后；另一项延后",
             [("延后", False), ("延后", False), ("延后", True)]),
            ("不得延后本次复核 | 不必留到下版", [("延后", False), ("留到", False)]),
            ("按 DEC-914 批准的排期 | 留到 R4", [("留到", True)]),
            ("并非按 DEC-914 批准的排期留到 R4", [("留到", True)]),
            ("未经 DEC-914 批准的排期延后至 R4；另一项未获批准却延后",
             [("延后", True), ("延后", True)]),
            ("拟按 DEC-914 排期留到 R4", [("留到", True)]),
            ("参见 EVD-54，原问题仍按决定留到 R4", [("留到", True)]),
            ("引用 EVD-54「延后」原文但复核还是延后", [("延后", False), ("延后", True)]),
            ("延后的校验尚未完成；延后的复核已完成规划", [("延后", True), ("延后", True)]),
        )
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, expected)

    def test_postponement_lexical_distinctions(self):
        self.assert_hits("名称保留到 S26；停留到验收通过后；发布全检覆盖延后段", [])
        self.assert_hits("剩余缺陷延后处理；不得延后处理热修",
                         [("延后处理", True), ("延后处理", False)])

    def test_external_release_fact_does_not_exempt_a_project_action(self):
        self.assert_hits("获悉上游 SDK 的版本发布时间延后；所以本次复核也延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("第三方供应商版本发布日期延后。现有验证继续", [("延后", False)])
        self.assert_hits("本项目版本发布时间延后；本组决定将上游版本发布时间延后",
                         [("延后", True), ("延后", True)])

    def test_approval_of_original_schedule_does_not_cover_unapproved_deferral(self):
        phrase = "经 DEC-914 批准的排期延后至 R4 未获许可但已自行执行"
        self.assert_hits(phrase, [("延后", True)])
        self.assert_hits("按 DEC-22 审定的排期留到下轮交付但这次改期尚未获批",
                         [("留到", True)])
        self.assert_hits("经 DEC-43 批准的排期延后至 S4 的决定并未得到同意",
                         [("延后", True)])
        self.assert_hits("按 DEC-22 审定的排期延后至下轮但另一项未经批准",
                         [("延后", False)])
        self.assert_hits("按 DEC-914 批准的排期延后至 R4，另一项未经批准仍延后",
                         [("延后", False), ("延后", True)])

    def test_compelled_actions_are_not_negated(self):
        self.assert_hits("原有事项无法不延后", [("延后", True)])
        self.assert_hits("由于测试环境无法继续使用本次修复无法不留到下轮",
                         [("留到", True)])
        self.assert_hits("现在没法不留到下轮；仍不能不延后；本次不得不延后",
                         [("留到", True), ("延后", True), ("延后", True)])
        self.assert_hits("引用 DEC-914「无法不延后」原文；不能延后本次复核",
                         [("延后", False), ("延后", False)])
        self.assert_hits("不能、并明确不延后；尚未将其延后",
                         [("延后", False), ("延后", False)])

    def test_completion_claim_covers_only_the_completed_past_action(self):
        self.assert_hits("原先延后的校验已完成而另有复核延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("原先延后的校验已经完成且结果已经核验", [("延后", False)])
        self.assert_hits("原本延后的复核已经完成并且已核验；新的审查因队列延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("原先留到下轮复核的校验已完成而复查留到下周",
                         [("留到", False), ("留到", True)])
        self.assert_hits("原先延后的校验已完成并行计划；延后的验收尚未完成",
                         [("延后", True), ("延后", True)])

    def test_approval_attaches_to_the_current_schedule_action(self):
        cases = (
            ("经 DEC-914 批准的排期延后至 R4 的申请未获许可但已自行执行", True),
            ("经 DEC-914 批准的排期延后至 R4 的提议没有获准却已执行", True),
            ("按 DEC-914 批准的排期延后至 R4 的请求尚未复议而已经执行", True),
            ("经 DEC-914 批准的排期延后至 R4", True),
            ("按 DEC-914 批准的排期延后至 R3", False),
            ("按 DEC-914 批准的排期延后至 R3 处理但另一项未经批准", False),
            ("复验延后至 R3 经 DEC-914 批准", False),
            ("复验延后至 R3 待 DEC-914 批准", True),
        )
        for phrase, active in cases:
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("延后", active)])

    def test_universal_double_negation_describes_actual_postponement(self):
        self.assert_hits("本轮校验无一不延后", [("延后", True)])
        self.assert_hits("本轮没有一个子项不留到下轮", [("留到", True)])
        self.assert_hits("没有任何独立回归交付子项目不延后", [("延后", True)])
        self.assert_hits("这批无一项复验不延后；其余无不留到下周",
                         [("延后", True), ("留到", True)])
        self.assert_hits("一项当前没有延后；没有一个事项延期但仍不得延后",
                         [("延后", False), ("延后", False)])
        self.assert_hits("引用 DEC-914「没有一个子项不留到下轮」原文但复核延后",
                         [("留到", False), ("延后", True)])
        self.assert_hits("这项复核刻不容缓不能延后", [("延后", False)])

    def test_causal_clause_does_not_govern_a_later_negated_action(self):
        cases = (
            ("没有任何阻塞项因此不延后本次发布", [("延后", False)]),
            ("本轮没有任一失败所以不留到下轮", [("留到", False)]),
            ("本轮没有一个阻塞项所以不延后发布", [("延后", False)]),
            ("没有任何阻塞项因而仍不能延后本次发布", [("延后", False)]),
            ("没有任一失败却不留到下轮，另一个任务仍延期后续处理",
             [("留到", False), ("后续处理", True)]),
            ("没有任何阻塞项因此不得不延后本次发布", [("延后", True)]),
            ("没有失败所以本轮校验无一不延后", [("延后", True)]),
            ("没有一个延期原因不留到下轮解释", [("留到", True)]),
        )
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, expected)

    def test_approved_action_can_end_before_a_different_subject(self):
        cases = (
            ("按 DEC-914 批准的排期延后至 R3 但另外一项仍延后",
             [("延后", False), ("延后", True)]),
            ("按 DEC-914 批准的排期留到 R3 而另外两个子项留到下轮",
             [("留到", False), ("留到", True)]),
            ("复验延后至 R3 已由 DEC-914 批准但是其余任务延后",
             [("延后", False), ("延后", True)]),
            ("按 DEC-914 批准的排期留到 R4 但另外还要审批",
             [("留到", True)]),
            ("按 DEC-914 批准的排期延后至 R4 的申请未获许可但另有事项延后",
             [("延后", True), ("延后", True)]),
        )
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, expected)

    def test_approved_action_ends_before_another_named_subject(self):
        self.assert_hits("按 DEC-914 批准的排期延后至 R3 但另一部门仍延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("按 DEC-914 批准的排期留到 R3 而另一团队仍留到下轮",
                         [("留到", False), ("留到", True)])
        self.assert_hits("按 DEC-914 批准的排期延后至 R3 但另一部门已按期发布",
                         [("延后", False)])

    def test_explicit_subject_shift_keeps_earlier_and_extended_forms(self):
        for joiner in ("而", "但", "且", "同时", "并", "并且", "但是"):
            for subject in ("另一流程", "另一组", "另有复核", "其余任务",
                            "另外一项", "另外两组", "其他团队"):
                with self.subTest(joiner=joiner, subject=subject):
                    self.assert_hits(f"按 DEC-914 批准的排期延后至 R3 {joiner}{subject}仍延后",
                                     [("延后", False), ("延后", True)])

    def test_completed_acceptance_and_subsequent_action_keep_separate_observations(self):
        self.assert_hits("原先延后的复核已完成并通过验收", [("延后", False)])
        self.assert_hits("原先延后的复核已完成并通过验收而另一个任务延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("原先留到下轮的复核已完成并已核验而另一个任务留到下周",
                         [("留到", False), ("留到", True)])
        self.assert_hits("延后的复核已完成并经 QA 验收但另一项复验延后",
                         [("延后", False), ("延后", True)])
        self.assert_hits("延后的复核已完成并行验证；延后的另项已完成并发测试",
                         [("延后", True), ("延后", True)])

    def test_quotes_and_assignments_in_the_same_row(self):
        row = "规则写明「登记待以后」=违规；状态=登记待以后；另项「留待复核」视为违规"
        self.assert_hits(row, [("登记待", False), ("待以后", False), ("登记待", True),
                               ("待以后", True), ("留待", False)])
        self.assert_hits("优先级＝P2 待以后；后续处理违规事项",
                         [("待以后", True), ("后续处理", True)])

    def test_cited_records_and_numbered_items(self):
        for phrase in ("勘正口径=引候选池行为准（闭环链一键化已由其他票承载）",
                       "详见候选池记录所示", "批 2 首票（候选池 #1 P1 优先——聚焦集）",
                       "批 2 收官（候选池 #3 清账——第七票闭环）", "据候选池 #28）",
                       "来源（候选池 ＃26 P2）", "候选池 #12 已办结"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", False)])
        for phrase in ("引入候选池", "引用候选池行为规范", "放入候选池 #1",
                       "首票（候选池 #1 放入待开发项）", "来源（候选池 #2 P1 转入下版）",
                       "候选池 #3 待清账", "尚未收官（候选池 #3 清账）"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", True)])

    def test_citations_and_actual_deferrals_produce_distinct_observation_entries(self):
        text = "勘正口径=引候选池行为准；接着转入候选池 #7 | 收官（候选池 #2 清账）"
        result = gate.judge_deferred_row("evidence-log.md", "EVD-99", text)
        entries = [gate.build_ledger_entry("2026-11-24", "evidence-log.md", result["family"],
                                           result["row_key"], 4, hit["word"], hit["negative_context_hit"])
                   for hit in result["hits"]]
        self.assertEqual([entry["fired"] for entry in entries], [False, True, False])
        self.assertEqual(gate.deferred_events_from_entries(entries, "2026-11-24"),
                         [{"id": "EVD-99", "kind": "deferred_registration"}])
        self.assertEqual(gate.deferred_events_from_entries([entries[0], entries[2]], "2026-11-24"), [])

    def test_source_notes_display_and_planning_outcomes(self):
        for phrase in ("来源项；候选池 #3（FEAT-056 缺口）", "登记义务 + 上会话候选池「卫生登记类」",
                       "体验变化=0.99 候选池经完成必推荐机出呈现", "使候选池规划获得确定锚点",
                       "摘要展示候选池", "补账，防「登记待以后」", "候选池 12 项盘点去重",
                       "快照 0.96 候选池线索", "候选池为空"):
            with self.subTest(phrase=phrase):
                result = gate.scan_deferred_hits(phrase)
                self.assertTrue(result)
                self.assertTrue(all(hit["negative_context_hit"] for hit in result))
        for phrase in ("入 0.99 候选池；旧版曾展示", "存入上会话候选池「旧名单」",
                       "候选池经评审转入列表展示", "登记 0.100.0 候选池规划获得锚点",
                       "需求来源是候选池 #3 转入排期", "项目存入候选池 #3（REQ-44）",
                       "防止重新登记，但后续处理"):
            with self.subTest(phrase=phrase):
                self.assertTrue(any(not hit["negative_context_hit"] for hit in gate.scan_deferred_hits(phrase)))
        self.assert_hits("登记来源；候选池 #25（TASK-16）| 缺陷转入候选池，留待下轮",
                         [("候选池", False), ("候选池", True), ("留待", True)])

    def test_pool_members_and_visible_results_have_no_deferred_action(self):
        self.assert_hits("候选池=FEAT-093~098 六任务全部 unblocked；候选池与推荐排序一次可见",
                         [("候选池", False), ("候选池", False)])
        self.assert_hits("候选池＝REQ-12~15 四项均就绪；记录转入候选池，下轮复评",
                         [("候选池", False), ("候选池", True)])
        self.assert_hits("规划（候选池 BUG-12/13 + 版本清单）；候选池全部在账可查",
                         [("候选池", False), ("候选池", False)])
        self.assert_hits("快照候选池叙述；session-snapshot carry-over 候选池；原缺口留待下轮",
                         [("候选池", False), ("候选池", False), ("留待", True)])
        for phrase in ("候选池=BUG-12 等待移交", "候选池=FIX-12/13 均拟下轮处理",
                       "将当前问题转入候选池与清单同时可见", "规划（候选池 BUG-12/13 转入下版）",
                       "实际转入 session-snapshot carry-over 候选池"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", True)])

    def test_a_settled_numbered_note_preserves_a_second_pending_action(self):
        self.assert_hits("目标已收口（先例；候选池 #8 清账）——运行正常；登记待开发席写回",
                         [("候选池", False), ("登记待", True)])
        for phrase in ("候选池 #8 待清账）", "计划（候选池 #8 清账）", "候选池 #13 清账后转入下轮",
                       "候选池 #8 清账", "须转入候选池 #8 清账）"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", True)])

    def test_repaired_rule_gap_and_actual_task_action(self):
        self.assert_hits("制度『登记待以后』登记缺口已修复；真实事项仍后续处理",
                         [("登记待", False), ("待以后", False), ("后续处理", True)])
        self.assert_hits("ADR-007(2)「留待」制度缺口已补齐", [("留待", False)])
        for phrase in ("规则「登记待以后」缺口仍待修复", "规则「登记待以后」缺口修复计划",
                       "规则「登记待以后」作为下一步",
                       "记录「登记待以后」为本次处理决定", "规则「登记待以后」| 缺口已修复"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("登记待", True), ("待以后", True)])

    def test_a_judgement_on_another_quotation_does_not_exempt_the_hit(self):
        self.assert_hits("「原项」后续处理「其它」=违规", [("后续处理", True)])
        self.assert_hits("'原项'后续处理'其它'=违规", [("后续处理", True)])
        self.assert_hits("取消禁止后续处理", [("后续处理", True)])

    def test_pool_exit_and_pending_exit(self):
        for phrase in ("已移出候选池", "从候选池中移除", "候选池已清空", "候选池内任务均已完成"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", False)])
        for phrase in ("计划退出候选池", "尚未将其移出候选池", "不能从候选池中移除",
                       "仍在候选池", "加入候选池已完成"):
            with self.subTest(phrase=phrase):
                self.assert_hits(phrase, [("候选池", True)])
        self.assert_hits("已退出 0.95 池，改入 0.96池",
                         [("0.95 池", False), ("0.96池", True)])

    def test_scope_stops_at_another_action_clause_or_cell(self):
        for boundary in ("；", "，", "。", "|", "\n"):
            with self.subTest(boundary=boundary):
                self.assert_hits("不得留待" + boundary + "下版处理",
                                 [("留待", False), ("下版处理", True)])
                self.assert_hits("留待" + boundary + "=违规", [("留待", True)])
        self.assert_hits("禁止修改配置但下版处理；不能后续处理",
                         [("下版处理", True), ("后续处理", False)])

    def test_families_and_observation_posture(self):
        text = "非登记待办 | 已退出候选池 | = P2 遗留待安排"
        for surface, key, family in (("evidence-log.md", "EVD-99", "evidence"),
                                     ("plan-tracker.md", "FIX-99", "task_status")):
            result = gate.judge_deferred_row(surface, key, text)
            self.assertEqual(result["family"], family)
            self.assertEqual(result["fired_words"], ["留待"])
        self.assertIsNone(gate.judge_deferred_row("decision-log.md", "DEC-99", text))
        self.assertEqual(gate.DEFERRED_REGISTRATION_POSTURE, "warn")
