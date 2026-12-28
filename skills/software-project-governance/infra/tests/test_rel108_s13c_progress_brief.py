"""REL-108 S13c. Keep progress inquiries informative and completion decisions scoped."""

import unittest

if __package__:
    from . import test_rel108_s13a_escalation_lists as protocol
else:  # Ubuntu CI discovers the tests as top-level modules.
    import test_rel108_s13a_escalation_lists as protocol


class ProgressBriefTests(unittest.TestCase):
    def setUp(self):
        self.lines = protocol._read(protocol._BEHAVIOR)

    def test_brief_follows_the_unanswered_policy_inside_m5(self):
        headings = [(title, level) for title, level, _ in protocol._sections(self.lines)]
        m5, m6 = [next(i for i, (title, level) in enumerate(headings)
                       if level == 2 and title.startswith(prefix)) for prefix in ("M5.", "M6.")]
        within = headings[m5 + 1:m6]
        self.assertIn(("M5.7 进度简报", 3), within)
        self.assertLess(within.index(("M5.6 无应答处置", 3)), within.index(("M5.7 进度简报", 3)))

    def test_four_paragraphs_distinguish_an_inquiry_from_natural_completion(self):
        body = protocol._unfenced(protocol._find_section(self.lines, "M5.7 ", 3))
        paragraphs = [line for line in body if line.startswith("**")]
        # FIX-691（DEC-592 第 (2) 条，Q-0051 第 2 问；M5.7 取数规则见 DEC-609 第 (3) 项）在 M5.7 新增「审查债显示（条件项）」一段；必选四段未变。
        # 按 DEC-612（P11）调整本用例：必选四段照旧，条件项单列看护。
        mandatory = [line for line in paragraphs if not line.split("**")[1].endswith("（条件项）")]
        conditional = [line for line in paragraphs if line.split("**")[1].endswith("（条件项）")]
        self.assertEqual([line.split("**")[1].split("（")[0] for line in mandatory],
                         ["触发", "内容", "与 M7.4 第 6 步、M5.8 的先后", "之后"])
        trigger, contents, order, after = mandatory
        for requirement in ("用户询问进度、全貌或现状", "会话恢复", "任务收口（进入 M7.4 第 6 步时）",
                            "MUST 先给进度简报", "不含问号、不含选项", "MUST NOT 把进度包装成决策问题"):
            self.assertIn(requirement, trigger)
        for requirement in ("loop status", "governance-bootstrap", "①原目标", "②现在能做什么",
                            "③验收", "已通过、未通过、未验证", "证据在哪", "④边界", "待用户裁决"):
            self.assertIn(requirement, contents)
        inquiry, closure = order.split("任务自然收口")
        for requirement in ("简报在前", "用户主动询问进度时，只给简报", "写进第四行", "不发起 AskUserQuestion"):
            self.assertIn(requirement, inquiry)
        for requirement in ("到了静止点，同一条简报加一个下一步推荐即导航简报", "按 M5.8 确认或继续",
                            "没到静止点，只写第 6 步 a 的机器快照",
                            "6c 不变", "提问无应答按 M5.6 处置"):
            self.assertIn(requirement, closure)
        self.assertIn("状态查询是只读动作", after)
        self.assertIn("silent-track 模式下不主动输出简报", after)
        self.assertIn("用户询问时仍按本条答复", after)
        self.assertEqual(len(conditional), 1)
        (debt,) = conditional
        self.assertEqual(debt.split("**")[1].split("（")[0], "审查债显示")
        self.assertTrue(debt.split("**")[1].endswith("（条件项）"), debt)
        self.assertLess(paragraphs.index(contents), paragraphs.index(debt))
        self.assertLess(paragraphs.index(debt), paragraphs.index(order))
        for requirement in ("enforcement-check", "review_debt.limit_state"):
            self.assertIn(requirement, debt)
        for line in paragraphs:
            label = line.split("**")[1]
            self.assertTrue(
                label.split("（")[0] in ("触发", "内容", "与 M7.4 第 6 步、M5.8 的先后", "之后")
                or label.endswith("（条件项）"), line)

    def test_step_six_reuses_the_trigger_before_candidates(self):
        brief = protocol._find_section(self.lines, "M5.7 ", 3)
        trigger = protocol._unique_line(brief, "**触发**")
        completion = protocol._unfenced(protocol._find_section(self.lines, "M7.4 任务完成协议", 3))
        opening = protocol._unique_line(completion, "6. **回父目标；静止点导航**")
        analysis = protocol._unique_line(completion, "- **a. 依赖分析")
        self.assertIn("静止点未到的收口只写 6a 的机器快照，不交互", opening)
        navigation = protocol._find_section(self.lines, "下一步导航（静止点交互）", 3)
        permission = protocol._unique_line(navigation, "需要新授权的候选")
        self.assertIn("任何模式下都不得默认执行", permission)
        labels = [line.strip() for line in completion]
        continuation = completion[labels.index(opening) + 1:labels.index(analysis)]
        matches = [line for line in continuation if line.strip() == trigger]
        self.assertEqual(len(matches), 1)
        for line in continuation[:continuation.index(matches[0]) + 1]:
            if line.strip():
                indent = len(line) - len(line.lstrip())
                self.assertIn(indent, range(len("6. "), len("6. ") + 4))
