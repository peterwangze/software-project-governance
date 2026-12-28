"""Operator contracts for unanswered governance decisions (REL-108 S13b, N22–N45)."""

import re
import tempfile
import unittest
from pathlib import Path

from tests import test_rel108_s13a_escalation_lists as escalation


class UnansweredProtocolTests(unittest.TestCase):
    def test_disposition_and_parking_in_the_m5_section(self):
        lines = escalation._read(escalation._BEHAVIOR)
        headings = [(title, level) for title, level, _ in escalation._sections(lines)]
        m5, m6 = [next(i for i, (title, level) in enumerate(headings)
                       if level == 2 and title.startswith(prefix)) for prefix in ("M5.", "M6.")]
        self.assertIn(("M5.6 无应答处置", 3), headings[m5 + 1:m6])
        body = escalation._find_section(lines, "M5.6 ", 3)
        intro = "AskUserQuestion 未取得回答时，MUST 按下列规则处置；无应答既不是拒绝，也不是授权："
        self.assertEqual(escalation._first_paragraph(body), [intro])
        items = escalation._numbered_block(body, intro)
        actions = escalation._numbered_block(body, "**停放怎么落**")
        self.assertEqual([line.partition(".")[0] for line in items], list("123456"))
        self.assertEqual([line.partition(".")[0] for line in actions], list("1234567"))
        for index, phrases in enumerate((
            ("不得冒充",), ("暂行处理",), ("保持待决",),
            # 措辞随 K6 条文同步改动（e1c1e874）：审查到限后的线由目标桥
            # 换路径处理、不再产生升级单，所以「熔断」一词删去；依据
            # DEC-638、DEC-640、原则 P11。规则本身含义（停放只用于等待
            # 用户裁决、不得用来规避复审必达）没有变。
            ("超过约定时长（plan-tracker `## 项目配置` 的「无人值守等待时限」，缺省 30 分钟）",
             "停放只用于等待用户裁决，MUST NOT 用来规避复审必达"),
            ("同一问题累计两次无应答后不再主动重复",
             "loop resume --unit <ID> --evidence <resolution 文件的项目相对路径> --actor <具名操作者>"),
            ("**已答复不重复问**", "用户可用一句话变更", "操作权限模式"),
        )):
            with self.subTest(rule=index + 1):
                for phrase in phrases:
                    self.assertIn(phrase, items[index])
        for index in (1, 3):
            with self.subTest(parking_command=index + 1):
                task = "<单元所属任务>" if index == 3 else "<任务>"
                self.assertIn(f"`review-record --task {task} --round <该任务当前的轮次号> ", actions[index])
                command = re.search(r"`(review-record [^`]+)`", actions[index]).group(1).split()
                self.assertIn("--awaiting-user", command)
                self.assertEqual("--record-only" in command, index == 3)
                if index == 3:
                    self.assertNotIn("--gate", command)
        for index, phrases in (
            (1, ("登记成功即接线，单元转 blocked", "只用 ASCII 字母、数字与连字符",
                 "未清的复审义务原样留着，由审查者的下一条登记来清")),
            (2, (".governance/agent-locks.json", "file_locks", "locks-release --task <派工锁编号>", "重新取锁")),
            (3, ("不能带 `--gate`", "不用 `loop resume`")),
            (4, ("取新的一轮次号（已有回执里 R{n} 的最大值加 1）并带 `--unit <ID>`", "不与停放回执同一轮次")),
            (5, ("直接读 plan-tracker `## 项目配置` 的那一行", "C9「热路径单源」的明示例外")),
            (6, ("同样算未取得回答，但不等时限",)),
        ):
            with self.subTest(parking_rule=index + 1):
                for phrase in phrases:
                    self.assertIn(phrase, actions[index])

    def test_delivery_review_links_to_the_two_decision_rules(self):
        # FIX-708 R2 (design §3.3; DEC-638/P11): step 4 now has one product
        # trigger and defers on no answer; the governance-critical list moved
        # to a definition note used by step 3/D1, not by user delivery review.
        body = escalation._find_section(escalation._read(escalation._BEHAVIOR), "M7.4 任务完成协议", 3)
        step = escalation._unique_line(body, "4. **交付物审查")
        self.assertEqual(step, escalation.M74_STEP4_EXPECTED)
        for phrase in ("无应答按 M5.6 暂行", "按 M5.6 第 6 条沿用，不再问",
                       "原因只写事实"):
            self.assertIn(phrase, step)
        note = escalation._unique_line(body, "> 治理关键文件清单")
        for phrase in ("主技能目录（skills/software-project-governance/）下 references/、core/ 与 infra/hooks/ 的全部文件",
                       "adapters/ 下各适配器的 adapter-manifest.json、host-contract.json、*.template 与 skill-shims/"):
            self.assertIn(phrase, note)
        self.assertNotIn("hooks/pre-commit", note)

    def test_config_and_execution_packet(self):
        import yaml
        from delivery_check_bindings import _interruption_policy
        from interruption_contracts import _validate_packet_interruption_policy

        config = escalation._find_section(escalation._read(escalation._POLICY_TEMPLATE.with_name("plan-tracker.md")),
                                          "项目配置", 2)
        rows = [line for line in config if line.startswith("- **")]
        self.assertIn("- **无人值守等待时限**: 30 分钟", rows)
        for key in ("项目目标", "工作流模型", "Profile", "触发模式", "操作权限模式", "工作流版本"):
            self.assertTrue(any(row.startswith(f"- **{key}**:") for row in rows), key)
        template = escalation._POLICY_TEMPLATE.read_text(encoding="utf-8")
        block, = re.findall(r"^```yaml\n(.*?)\n```$", template, flags=re.MULTILINE | re.DOTALL)
        packet = yaml.safe_load(block)
        budget = packet["interruption_policy"]["interruption_budget"]
        # FIX-708 R1 rework (addendum-1 item 47; DEC-639/P11): the machine
        # field is orchestration guidance only; the B3 gates decide when to ask.
        self.assertIn("Orchestration guidance only", budget)
        self.assertIn("re-asking unanswered questions when the user returns does not count", budget)
        self.assertIn("B3 three gates", budget)
        self.assertIn("When to ask is governed by the main skill's B3 three gates", template)
        self.assertNotIn('unless a new critical trigger appears."', template)
        self.assertEqual(_validate_packet_interruption_policy(packet, "DOC-010", _interruption_policy()), [])

    def test_interruption_budget_and_automatic_push(self):
        lines = escalation._read(escalation._BOUNDARY)
        budget = escalation._find_section(lines, "interruption_budget", 3)
        # FIX-708 R1 (design §2 item 9; DEC-639/P11): the per-unit "最多打断
        # 一次" limit is no longer a condition for asking; the three-question
        # cap is guidance only and must not defer an authorized chain.
        text = "\n".join(budget)
        self.assertIn("一次合计不超过三问只作编排指引，不作推迟发问的理由", text)
        self.assertIn("不得用「要不要继续」打断已授权执行链", text)
        self.assertIn("按 M5.6 第 5 条在用户回来后重问未决问题，不计入这次数", text)
        batch = escalation._find_section(lines, "批量交互原则", 2)
        instruction = escalation._unique_line(batch, "1. **收集后批量呈现**")
        self.assertIn("最多 3 个问题", instruction)
        self.assertNotIn("最多 4 个问题", instruction)
        for title in ("Auto Execute Defaults", "maximum-autonomy", "default-confirm"):
            scope = escalation._find_section(lines, title, 3)
            if title == "Auto Execute Defaults":
                automatic = [line for line in scope if line.startswith("- ")]
                self.assertNotIn("普通 push、", "\n".join(automatic))
            else:
                automatic = escalation._bullet_block(scope, "**自动执行范围**")
            pushes = [line for line in automatic if "push" in line]
            self.assertTrue(pushes, title)
            for line in pushes:
                self.assertIn("M7.4 第 4 步暂行提交、用户尚未答复的成品除外", line)

    def test_completion_chain_in_both_installed_commands(self):
        for source, mirror in ((escalation._GOVERNANCE_ROUTER, escalation._GOVERNANCE_ROUTER_MIRROR),
                               (escalation._OVERVIEW, escalation._OVERVIEW_MIRROR)):
            with self.subTest(command=source.name):
                self.assertEqual(source.read_bytes(), mirror.read_bytes())
                line = escalation._unique_line(escalation._read(source), "- **M7.4 任务完成协议**")
                self.assertIn("交付物审查（触发时，在 commit 之前）→ commit → 再开新任务", line)



class ParkingReceiptTests(unittest.TestCase):
    """Exercise the operator instructions against a real unit, ledger and review readers."""

    def setUp(self):
        import verify_workflow as workflow
        from tests.test_verify_workflow import AwaitingUserReviewCliTests

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workflow = workflow
        self.addCleanup(workflow._apply_project_root_override, str(workflow.HOST_PROJECT_ROOT))
        workflow._apply_project_root_override(str(self.root))
        self.driver = AwaitingUserReviewCliTests()
        self.task = self.driver.TASK
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "plan-tracker.md").write_text(
            "| 优先级 | 编号 | 事项 | 类型 | 阶段 | 出处 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            f"| P1 | {self.task} | Reviewed work | FEAT | 1 | test | 进行中 |\n"
            "| P2 | DOC-804 | Completed reference | DOC | 1 | test | 已完成 |\n", encoding="utf-8")
        self.driver.start(self.root)

    def record(self, round_n, result, reviewer, *flags):
        if result == "BLOCKED":
            # Keep the report path and text identical on both sides of the role-marker control.
            report = self.root / "parking.md"
            report.write_text("**审查结论**: **BLOCKED**\n\n待用户裁决：选择交付范围。\n", encoding="utf-8")
            args = ("review-record", "--task", self.task, "--unit", self.task, "--round", str(round_n),
                    "--result", result, "--reviewer", reviewer, "--report", report.name, *flags)
        else:
            args = self.driver.review_args(self.root, round_n, result, reviewer, *flags)
        return self.driver.cli(self.root, *args)

    def checks(self):
        checks = (
            (self.workflow.check_agent_team_review, "review_gap_tasks"),
            (self.workflow.check_agent_activation, "bypassed_tasks"),
            (self.workflow.check_review_debt, "review_debt_tasks"),
            (self.workflow.check_review_coverage, "unreviewed_tasks"),
        )
        results = []
        for check, field in checks:
            result = check()
            results.append((result["pass"], result[field]))
        return results

    def closure(self):
        return [row for row in self.workflow.check_review_closure()["violations"]
                if row["task_id"] == self.task and row["rule"] == "V1"]

    def assert_coverage(self, receipt, *, counted):
        from checks.review_domain import _parse_review_coverage_details

        covered, ignored = _parse_review_coverage_details(self.gov / "evidence-log.md", self.gov)
        self.assertEqual(receipt in covered.get(self.task, []), counted)
        self.assertEqual(receipt in {entry["source"] for entry in ignored}, not counted)

    def test_parking_is_not_review_and_next_round_settles_the_debt(self):
        from authority_ledger import LedgerWriter, obligation_key

        original = self.record(0, "NEEDS_CHANGE", "code-reviewer")
        obligation = original["obligations"][0]["id"]
        self.assertFalse(self.closure())
        checks = self.checks()
        parked = self.record(0, "BLOCKED", "coordinator", "--awaiting-user")
        self.assertEqual(parked["obligations"], [{"id": obligation, "state": "kept_open", "by": parked["review_id"]}])
        ledger = LedgerWriter(self.gov)
        self.assertEqual([event["kind"] for event in ledger.events
                          if event["transaction_id"] == parked["ledger"]["transaction_id"]], ["review_recorded"])
        self.assertEqual([obligation_key(entry) for entry in ledger.state["open_recheck_obligations"]], [obligation])
        status = self.driver.cli(self.root, "loop", "status", "--unit", self.task, "--json")
        self.assertEqual(status["runtime_status"], "blocked")
        self.assertEqual(self.checks(), checks)
        self.assert_coverage(parked["review_id"], counted=False)
        # FIX-690 K2: the --awaiting-user BLOCKED waits for the user and is
        # not a V1 violation by itself (the arm is deleted; the at-limit
        # exit is V7a, design redo-k2.r5 §3.9).  The receipt still pays no
        # review coverage and the obligation stays open — checked above.
        self.assertFalse(self.closure())
        (self.root / "decision.md").write_text("用户确认原交付范围。\n", encoding="utf-8")
        self.driver.cli(self.root, "loop", "resume", "--unit", self.task, "--evidence", "decision.md",
                        "--actor", "coordinator")
        ledger = LedgerWriter(self.gov)
        self.assertEqual([obligation_key(entry) for entry in ledger.state["open_recheck_obligations"]], [obligation])
        approved = self.record(1, "APPROVED", "code-reviewer")
        self.assertEqual(approved["obligations"], [{"id": obligation, "state": "cleared", "by": approved["review_id"]}])
        ledger = LedgerWriter(self.gov)
        cleared, = [event for event in ledger.events if event["kind"] == "recheck_obligation_cleared"]
        self.assertEqual(cleared["payload"]["cleared_by"], approved["review_id"])
        self.assertFalse(ledger.state["open_recheck_obligations"])
        self.assertFalse(self.closure())

    def test_reviewer_named_parking_entry_is_counted_as_review(self):
        parked = self.record(0, "BLOCKED", "Coordinator-Reviewer", "--awaiting-user")
        self.assert_coverage(parked["review_id"], counted=True)

    def test_same_round_parking_after_an_approval_has_no_v1(self):
        self.record(0, "APPROVED", "code-reviewer", "--record-only")
        self.assertFalse(self.closure())
        parked = self.record(0, "BLOCKED", "coordinator", "--awaiting-user")
        self.assertTrue(parked["wiring"]["wired"])
        self.assertFalse(self.closure())
