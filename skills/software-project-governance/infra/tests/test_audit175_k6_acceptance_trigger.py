"""AUDIT-175 K6 (FIX-693): only product-level acceptance ambiguity asks the user.

Design: .governance/materials/AUDIT-175/fix-design/design-v3.md ch.3,
design-v4.md §3 and design-v4a.md §3; rulings DEC-592 (4) and DEC-599 (3).

The trigger split is a text contract: acceptance commands, expected outputs,
demo evidence and non-user-perceivable engineering thresholds are derived by
the executor and recorded, while product-level done/acceptance ambiguity still
goes to the user.  The word-table check covers only the question, the header
and the why_user consequence sentence; option labels and descriptions are not
scanned by rule 4 (DEC-599 (3)); only the internal-term table applies.
"""

import ast
import copy
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


INFRA = Path(__file__).resolve().parents[1]
ROOT = INFRA.parents[2]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import verify_workflow as vw
from interruption_contracts import (
    INTERRUPTION_POLICY_DEFAULT_EXAMPLES,
    INTERRUPTION_POLICY_PLACEHOLDER_RE,
    INTERRUPTION_POLICY_REQUIRED_ASSUMPTION_FIELDS,
    INTERRUPTION_POLICY_REQUIRED_TEMPLATE_PHRASES,
    validate_assumption_record,
)
from question_shapes import (
    FIXED_SHAPES,
    _TECH_CHOICE,
    build_sheet,
    review_registration,
)

BOUNDARY = ROOT / "skills/software-project-governance/references/interaction-boundary.md"
TEMPLATE = ROOT / "skills/software-project-governance/core/templates/user-interruption-policy.md"
MIRROR = ROOT / "project/e2e-test-project/skills/software-project-governance/infra/verify_workflow.py"

TECH_WORDS = ("验收命令", "预期输出", "质量阈值", "工程阈值", "测试阈值", "验收脚本")


def section(text, heading):
    match = re.search(r"^(#{1,6}) " + re.escape(heading) + r"[^\n]*$", text, re.M)
    if not match:
        raise AssertionError(f"Missing {heading}")
    remainder = text[match.end():]
    return re.split(r"^#{1," + str(len(match[1])) + r"} ", remainder, maxsplit=1, flags=re.M)[0]


def options(*rows):
    return [
        {"label": label, "description": f"得到：{gain}；失去：{loss}"}
        for label, gain, loss in rows
    ]


def base_sheet(*, question, header="选择", label="按建议做", consequence="选哪一种，会影响您以后能不能找回这次的处理记录。"):
    return {
        "source": "ad_hoc",
        "shape": None,
        "questions": [
            {
                "category": "what",
                "header": header,
                "question": question,
                "options": options(
                    (label, "这一版按时交给您", "其他候选这次不做"),
                    ("换个做法", "按您的想法调整", "要多花一轮时间"),
                ),
                "no_answer": "wait",
                "recommended": label,
                "recommendation_reason": "按现有事实与代价给出建议。",
                "declarations": {"reversible": True, "in_scope": False},
            }
        ],
        "refs": {"case": "k6"},
        "why_user": {"1": {"criterion": "what", "consequence": consequence}},
    }


class TriggerSplitTests(unittest.TestCase):
    """The product-level acceptance split survives the move to B3.

    FIX-708 R1 (design §1.1/§2 item 8; DEC-638/P11): interaction-boundary.md
    no longer restates critical triggers — it points at SKILL.md B3. The
    product-level acceptance rule and the technical-detail exclusion are
    therefore read from B3 and M5.3's technical-judgment paragraph instead
    of the deleted Critical Triggers bullets.
    """

    @classmethod
    def setUpClass(cls):
        cls.boundary = BOUNDARY.read_text(encoding="utf-8")
        cls.critical = section(cls.boundary, "Critical Triggers")
        cls.b3 = section((ROOT / "skills/software-project-governance/SKILL.md").read_text(encoding="utf-8"),
                         "B3 何时问用户")
        cls.technical = section(
            (ROOT / "skills/software-project-governance/references/behavior-protocol.md").read_text(encoding="utf-8"),
            "M5.3 ")
        cls.auto = section(cls.boundary, "Auto Execute Defaults")

    def test_required_phrase_and_product_level_scope_survive(self):
        self.assertIn("并入 SKILL.md B3 三关", self.critical)
        self.assertIn("做到什么程度", self.b3)
        self.assertIn("产品级完成定义或用户可察觉的质量目标有歧义才问", self.technical)

    def test_technical_acceptance_details_are_not_a_critical_trigger(self):
        self.assertNotIn("完成定义、验收命令、预期输出、demo 证据或质量阈值无法由现有事实推出", self.boundary)
        self.assertIn("技术性验收细节不因缺失进提问单", self.technical)
        self.assertIn("由该单元的负责角色依据事实和试用决定并记录依据", self.technical)
        self.assertIn("Architect 给出唯一推荐及理由", self.technical)

    def test_auto_execute_defaults_derive_and_record_acceptance_details(self):
        for phrase in (
            "验收命令、预期输出、demo 证据与非用户可察觉的工程阈值由执行者依事实推导",
            "记录假设与证据，交独立复核",
            "Architect 给唯一推荐并披露",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.auto)

    def test_quality_threshold_boundary_follows_user_visibility(self):
        for phrase in (
            "用户能观察或体验的质量目标仍是产品级",
            "性能、准确率、可用性、稳定性、成本上限",
            "测试超时、重试次数、覆盖率下限、数值容差、lint/静态检查阈值、夹具规模",
            "非用户可察觉的工程阈值由执行者推导并留证",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.auto)


class TemplateTests(unittest.TestCase):
    """The execution-packet template must not keep the wide acceptance trigger."""

    @classmethod
    def setUpClass(cls):
        cls.template = TEMPLATE.read_text(encoding="utf-8")

    def test_required_template_phrases_survive(self):
        for phrase in INTERRUPTION_POLICY_REQUIRED_TEMPLATE_PHRASES:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.template)
        self.assertIn("acceptance standard", self.template)

    def test_critical_trigger_is_product_level_only(self):
        self.assertIn(
            "Ask the user when the product-level acceptance standard or done criteria are unclear",
            self.template,
        )
        self.assertIn(
            "Do not ask for acceptance commands, expected outputs, demo evidence, or "
            "non-user-perceivable engineering thresholds; derive them and record assumptions.",
            self.template,
        )

    def test_auto_execute_derives_technical_acceptance_details(self):
        self.assertIn(
            "Derive acceptance commands, expected outputs, demo evidence, and "
            "non-user-perceivable engineering thresholds from facts; record assumptions "
            "and submit them to independent review.",
            self.template,
        )

    def test_classification_examples_are_split(self):
        self.assertIn("- product-level acceptance standard unclear -> `ask_user`", self.template)
        self.assertIn("- technical acceptance detail missing -> `record_assumption`", self.template)
        self.assertNotIn("- acceptance standard unclear -> `ask_user`", self.template)


class ExecutionPacketScaffoldTests(unittest.TestCase):
    """R0 P1-1: the generated packet scaffold must follow the product template."""

    @classmethod
    def setUpClass(cls):
        cls.template = TEMPLATE.read_text(encoding="utf-8")

    def _template_sentence(self, prefix):
        for line in self.template.splitlines():
            stripped = line.strip()
            if stripped.startswith(f'- "{prefix}'):
                return stripped[3:-1]
        self.fail(f"template sentence starting with {prefix!r} not found")

    def _template_assumption_record(self):
        record = {}
        for line in self.template.splitlines():
            stripped = line.strip()
            for field in ("assumption", "basis", "reversibility", "validation", "rollback"):
                prefix = f"{field}: "
                if stripped.startswith(prefix):
                    value = stripped[len(prefix):]
                    self.assertTrue(value.startswith('"') and value.endswith('"'), value)
                    record[field] = value[1:-1]
        self.assertEqual(5, len(record))
        return record

    def test_generated_scaffold_matches_the_template(self):
        from interruption_contracts import _validate_packet_interruption_policy

        packet = vw.build_execution_packet({"task_id": "FIX-693"}, contracts=("interruption_policy",))
        policy = packet["interruption_policy"]
        trigger = self._template_sentence("Ask the user when the product-level acceptance standard")
        derive = self._template_sentence("Derive acceptance commands")
        self.assertEqual(trigger, policy["critical_triggers"][1])
        self.assertIn(derive, policy["auto_execute"])
        rules = vw._interruption_policy()
        issues = _validate_packet_interruption_policy(packet, "FIX-693", rules)
        # The scaffold keeps TO_BE_DEFINED assumption placeholders until the
        # executor records an assumption; the placeholder rule is pinned by
        # test_verify_workflow.InterruptionPolicyTests.test_packet_rejects_placeholder_assumption_record.
        self.assertTrue(issues)
        self.assertTrue(all("assumption_record" in issue for issue in issues), issues)
        packet["interruption_policy"]["assumption_record"] = self._template_assumption_record()
        self.assertEqual([], _validate_packet_interruption_policy(packet, "FIX-693", rules))


class ExecutionPacketMirrorTests(unittest.TestCase):
    """R1 P3-b: the e2e mirror keeps the fields FIX-693 synced with the main tree."""

    @staticmethod
    def _mirror_policy():
        tree = ast.parse(MIRROR.read_text(encoding="utf-8"))
        functions = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "build_execution_packet"
        ]
        if len(functions) != 1:
            raise AssertionError("mirror must define build_execution_packet once")
        for node in ast.walk(functions[0]):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "interruption_policy":
                    return ast.literal_eval(value)
        raise AssertionError("mirror build_execution_packet must inline interruption_policy")

    def test_mirror_interruption_policy_synced_fields(self):
        mirror_policy = self._mirror_policy()
        main_policy = vw.build_execution_packet(
            {"task_id": "FIX-693"}, contracts=("interruption_policy",)
        )["interruption_policy"]
        self.assertEqual(main_policy["critical_triggers"], mirror_policy["critical_triggers"])
        self.assertTrue(mirror_policy["auto_execute"][1].startswith("Derive acceptance commands"))
        self.assertEqual(main_policy["auto_execute"][1], mirror_policy["auto_execute"][1])
        # The mirror's third auto_execute entry has pre-existing drift
        # ("Commit and push ..." vs the main tree's "Commit or publish ...");
        # R0 says leave it untouched, so this pin covers only FIX-693's synced fields.


class CheckInterruptionPolicyTests(unittest.TestCase):
    """18i stays live: positive on the real documents, negative on each contract."""

    def test_real_documents_pass(self):
        # R0 P2-1: keep the real template, boundary and example table, but point
        # the active execution-packet ledger at an empty fixture. In-flight
        # tasks in the real .governance/ must not fail this "should pass" case.
        with tempfile.TemporaryDirectory() as td:
            governance = Path(td) / ".governance"
            governance.mkdir()
            with patch.object(vw, "SAMPLE_PATH", governance / "plan-tracker.md"), \
                 patch.object(vw, "EXECUTION_PACKET_PATH", governance / "execution-packets.json"):
                result = vw.check_interruption_policy()
        self.assertTrue(result["pass"], result)
        self.assertEqual([], result["issues"])
        ids = [entry["id"] for entry in result["examples"]]
        self.assertIn("acceptance-standard-ambiguity", ids)
        self.assertIn("technical-acceptance-detail", ids)

    def test_canonical_cli_name_passes(self):
        # R0 P2-1 / R1 P3-a: --project-root isolates only the execution-packet
        # ledger; the boundary and template are still read from the installed
        # plugin root.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".governance").mkdir()
            completed = subprocess.run(
                [sys.executable, str(INFRA / "verify_workflow.py"),
                 "--project-root", str(root),
                 "check-interruption-policy", "--fail-on-issues"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        output = completed.stdout + completed.stderr
        self.assertEqual(0, completed.returncode, output)
        self.assertIn("technical-acceptance-detail", output)

    def test_removing_acceptance_standard_phrase_fails(self):
        text = BOUNDARY.read_text(encoding="utf-8").replace("acceptance standard", "acceptance criteria")
        with tempfile.TemporaryDirectory() as td:
            governance = Path(td) / ".governance"
            governance.mkdir()
            path = Path(td) / "interaction-boundary.md"
            path.write_text(text, encoding="utf-8")
            with patch.object(vw, "SAMPLE_PATH", governance / "plan-tracker.md"), \
                 patch.object(vw, "EXECUTION_PACKET_PATH", governance / "execution-packets.json"):
                result = vw.check_interruption_policy(interaction_boundary_path=str(path))
        self.assertFalse(result["pass"])
        self.assertTrue(
            any(
                "interaction boundary missing required phrase: acceptance standard" in issue
                for issue in result["issues"]
            ),
            result["issues"],
        )

    def _valid_packet(self):
        # R0 P3-4: keep the fixture verbatim with the product template so the
        # generated scaffold and the hand-written template share one wording.
        return {
            "task_id": "FIX-693",
            "interruption_policy": {
                "mode": "critical-only: default execute routine reversible work and record assumptions when needed",
                "critical_triggers": [
                    "Ask the user when product intent is unclear.",
                    "Ask the user when the product-level acceptance standard or done criteria are unclear "
                    "(what counts as done / what the user will see). Do not ask for acceptance commands, "
                    "expected outputs, demo evidence, or non-user-perceivable engineering thresholds; "
                    "derive them and record assumptions.",
                    "Ask the user before irreversible, release, risk acceptance, new external dependency "
                    "with cost, license, or long-term operations burden, incompatible data format or "
                    "external interface change, or mode change decisions.",
                ],
                "auto_execute": [
                    "Run routine execution, local validation, focused code edits, and governance record "
                    "updates when scope is known and reversible.",
                    "Derive acceptance commands, expected outputs, demo evidence, and non-user-perceivable "
                    "engineering thresholds from facts; record assumptions and submit them to independent review.",
                    "Commit and push normal single-task changes when validation, evidence, and review gates "
                    "are satisfied.",
                ],
                "assumption_record": {
                    "assumption": "Default choice used for a reversible non-critical ambiguity.",
                    "basis": "Fact source or repository pattern supporting the default.",
                    "reversibility": "Why the choice can be changed without product damage.",
                    "validation": "Command or demo that will verify the assumption.",
                    "rollback": "How to revert if the assumption is wrong.",
                },
                "interruption_budget": "Orchestration guidance only: ask at most three questions in one "
                "batch; a question that passes the B3 three gates is never deferred because of the count; "
                "re-asking unanswered questions when the user returns does not count.",
            },
        }

    def test_packet_without_acceptance_signal_fails(self):
        from interruption_contracts import _validate_packet_interruption_policy

        policy = vw._interruption_policy()
        packet = self._valid_packet()
        self.assertEqual([], _validate_packet_interruption_policy(packet, "FIX-693", policy))
        # "risk acceptance" also contains the substring "acceptance"; drop both
        # risk-acceptance and acceptance wording to isolate the missing signal.
        packet["interruption_policy"]["critical_triggers"] = [
            "Ask the user when product intent is unclear.",
            "Ask the user when done criteria are unclear.",
            "Ask the user before irreversible, release, external dependency, or mode change decisions.",
        ]
        issues = _validate_packet_interruption_policy(packet, "FIX-693", policy)
        self.assertTrue(any("missing acceptance" in issue for issue in issues), issues)

    def test_interruption_budget_accepts_budget_or_guidance_wording(self):
        # FIX-708 R12N N-4 (DEC-639/P11): old packets keep their count wording;
        # new guidance must pass by meaning (orchestration guidance + batch),
        # without depending on a count word such as "one".
        from interruption_contracts import _validate_packet_interruption_policy

        policy = vw._interruption_policy()
        packet = self._valid_packet()
        cases = (
            ("At most one user interruption per work unit.", True),
            (
                "Orchestration guidance only: ask at most three questions in one batch; a question "
                "that passes the B3 three gates is never deferred because of the count.",
                True,
            ),
            (
                "Orchestration guidance only: ask at most three questions in a batch; a question that "
                "passes the B3 three gates is never deferred because of the count.",
                True,
            ),
            ("Ask the user whenever useful.", False),
        )
        for budget, accepted in cases:
            with self.subTest(budget=budget):
                packet["interruption_policy"]["interruption_budget"] = budget
                issues = _validate_packet_interruption_policy(packet, "FIX-693", policy)
                budget_issues = [issue for issue in issues if "interruption_budget" in issue]
                if accepted:
                    self.assertEqual([], budget_issues, issues)
                else:
                    self.assertEqual(1, len(budget_issues), issues)
                    self.assertIn("budget or orchestration guidance", budget_issues[0])


class TechnicalAcceptanceWordTests(unittest.TestCase):
    """Rule 4 vocabulary: six technical words, product-level quality still passes."""

    def test_the_six_words_are_in_the_technical_choice_table(self):
        for word in TECH_WORDS:
            with self.subTest(word=word):
                self.assertIn(word, _TECH_CHOICE)

    def test_words_are_rejected_in_question(self):
        for word in TECH_WORDS:
            with self.subTest(word=word):
                sheet = base_sheet(question=f"这次要不要先定{word}？")
                issues = review_registration(sheet)["issues"]
                self.assertTrue(any(f"技术判断用词「{word}」" in issue for issue in issues), issues)

    def test_words_are_rejected_in_header(self):
        for word in TECH_WORDS:
            with self.subTest(word=word):
                sheet = base_sheet(question="这次交付按哪种方式推进？", header=f"{word}选择")
                issues = review_registration(sheet)["issues"]
                self.assertTrue(any(f"技术判断用词「{word}」" in issue for issue in issues), issues)

    def test_words_are_rejected_in_why_user_consequence(self):
        for word in TECH_WORDS:
            with self.subTest(word=word):
                sheet = base_sheet(
                    question="这次交付按哪种方式推进？",
                    consequence=f"这一项会决定{word}，并影响您最终看到的交付结果。",
                )
                issues = review_registration(sheet)["issues"]
                self.assertTrue(any(f"技术判断用词「{word}」" in issue for issue in issues), issues)

    def test_product_level_quality_question_is_not_rejected(self):
        sheet = base_sheet(question="导出的性能要在 2 秒内完成吗？", header="导出速度")
        issues = review_registration(sheet)["issues"]
        self.assertEqual([], issues)
        self.assertFalse(any("技术判断用词" in issue for issue in issues), issues)

    def test_product_level_done_definition_question_is_not_rejected(self):
        sheet = base_sheet(
            question="这次交付算做完，是您能打开导出文件就可以，还是要同时看到完整的操作记录？",
            header="完成标准",
        )
        issues = review_registration(sheet)["issues"]
        self.assertEqual([], issues)
        self.assertFalse(any("技术判断用词" in issue for issue in issues), issues)

    def test_user_perceivable_quality_goals_are_not_in_the_table(self):
        # R0 P2-3: bare 性能 / 准确率 stay out of the closed list; user-language
        # product questions that contain them must keep registering.
        for word in ("性能", "准确率"):
            with self.subTest(word=word):
                self.assertNotIn(word, _TECH_CHOICE)

    def test_question_batch_entry_refuses_acceptance_command(self):
        # R0 P2-2: the public question-batch entry, not only review_registration,
        # must refuse the new technical word and leave no record behind.
        from question_batch import question_batch

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".governance").mkdir()
            sheet = base_sheet(question="这次要不要先定验收命令？")
            code, result = question_batch(root, "check", sheet=sheet)
            self.assertEqual(2, code, result)
            self.assertIn("技术判断用词「验收命令」", str(result["details"]["issues"]))
            code, result = question_batch(root, "new", sheet=sheet)
            self.assertEqual(2, code, result)
            self.assertIn("技术判断用词「验收命令」", str(result["details"]["issues"]))
            self.assertFalse((root / ".governance" / "pending-questions.json").exists())

    def test_scan_scope_excludes_option_labels_and_descriptions(self):
        for word in TECH_WORDS:
            with self.subTest(word=word):
                sheet = base_sheet(question="这次交付按哪种方式推进？")
                sheet["questions"][0]["options"][1] = {
                    "label": f"{word}另选",
                    "description": f"得到：{word}由工作流按相邻测试推导；失去：要多花一轮时间",
                }
                result = review_registration(sheet)
                self.assertEqual([], result["issues"])
                self.assertFalse(any("技术判断用词" in issue for issue in result["issues"]), result["issues"])


class FixedShapeRegressionTests(unittest.TestCase):
    """Seven fixed shapes carry no preset reason and share the machine gate."""

    @staticmethod
    def supplied(shape):
        return {
            str(index): {
                "criterion": "what",
                "consequence": "这一问会影响您最终看到的交付结果。",
            }
            for index in range(1, len(FIXED_SHAPES[shape]["questions"]) + 1)
        }

    def test_seven_shapes_and_no_presets(self):
        # FIX-708 R3 (DEC-640/P11): fixed shapes carry no preset why_user.
        # FIX-690 K4 (DEC-592 (1); P11): the F-02 escalation shape is deleted
        # with the escalation chain it served, so the table now has seven.
        import question_shapes

        self.assertEqual(7, len(FIXED_SHAPES))
        self.assertNotIn("F-02", FIXED_SHAPES)
        self.assertFalse(hasattr(question_shapes, "FIXED_WHY_USER"))
        for shape in FIXED_SHAPES:
            with self.subTest(shape=shape):
                draft = build_sheet(shape)
                self.assertNotIn("why_user", draft)

    def test_every_fixed_sheet_requires_its_own_why_user(self):
        # FIX-708 R3 (DEC-640/P11): fixed and ad-hoc sheets share one gate.
        for shape in FIXED_SHAPES:
            with self.subTest(shape=shape):
                sheet = build_sheet(shape)
                missing = review_registration(sheet)
                self.assertTrue(
                    any("缺少或无效的 why_user" in issue for issue in missing["issues"]), missing
                )
                self.assertNotIn("expected_why_user", missing)
                sheet["why_user"] = self.supplied(shape)
                result = review_registration(sheet)
                self.assertEqual([], result["issues"], result["issues"])
                self.assertNotIn("expected_why_user", result)
                self.assertEqual([], result["trimmed_why_user_keys"])
                # None of the fixed recommendations is a status-quo label, so the
                # status-quo disclosure rule must stay silent for all seven shapes.
                self.assertEqual([], result["disclosures"], result["disclosures"])


class ExampleTableTests(unittest.TestCase):
    """The example table gains a technical case with a verifiable assumption record."""

    def _example(self, example_id):
        return next(example for example in INTERRUPTION_POLICY_DEFAULT_EXAMPLES if example["id"] == example_id)

    def test_technical_acceptance_detail_records_an_assumption(self):
        example = self._example("technical-acceptance-detail")
        self.assertEqual("record_assumption", example["expected_action"])
        self.assertEqual("record_assumption", vw.classify_user_interruption(example["decision"]))
        record = example["decision"]["assumption_record"]
        self.assertEqual([], validate_assumption_record(record))
        for field in INTERRUPTION_POLICY_REQUIRED_ASSUMPTION_FIELDS:
            with self.subTest(field=field):
                value = record[field]
                self.assertGreaterEqual(len(value.strip()), 12)
                self.assertIsNone(INTERRUPTION_POLICY_PLACEHOLDER_RE.search(value))

    def test_product_level_acceptance_ambiguity_still_asks_user(self):
        example = self._example("acceptance-standard-ambiguity")
        self.assertEqual("ask_user", example["expected_action"])
        self.assertEqual("ask_user", vw.classify_user_interruption(example["decision"]))

    def test_example_table_still_validates(self):
        examples = copy.deepcopy(INTERRUPTION_POLICY_DEFAULT_EXAMPLES)
        self.assertEqual([], vw._validate_interruption_policy_examples(examples))

    def test_e2e_mirror_carries_the_same_example_table(self):
        tree = ast.parse(MIRROR.read_text(encoding="utf-8"))
        found = [
            ast.literal_eval(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "INTERRUPTION_POLICY_DEFAULT_EXAMPLES"
                    for target in node.targets)
        ]
        self.assertEqual(1, len(found), "e2e mirror must define INTERRUPTION_POLICY_DEFAULT_EXAMPLES once")
        self.assertEqual(INTERRUPTION_POLICY_DEFAULT_EXAMPLES, found[0])


if __name__ == "__main__":
    unittest.main()
