"""REL-108 S13a — escalation lists only hand user-decidable choices to the user.

Design: .governance/materials/REL-108/design-0.102.1.md §4.1 and §S13a.

These are structural checks, not prose regexes: each "key decision" list is
parsed from its Markdown shape (a bullet block, a table, a table column, a
numbered list) and asserted free of technical-judgment categories. The guard
face is the one §S13a names: M5.3's bullets, interaction-boundary.md's
judgment principles, Type C rows, the key-decision table and the DRI
Escalation column, plus the sibling skills' same-type lists (today absent —
expected zero hits, kept as a guard against future additions).

Rework R1 (CR0-04, CR0-07): section parsing skips fenced code blocks,
section lookup is level-qualified, the sibling guard also reads table cells
and numbered items, and M7.4 step 4 is pinned as a whole line.

Rework R1 second segment (addendum 01-s13a R1 + phase2-final-texts): the
N1–N19 guards from §1.6, the template signal guard (N18) and the evidence
position guard (N19).

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s13a_escalation_lists.py -q
"""

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

from checks.evidence_domain import FACT_BASIS_RE  # noqa: E402
from governance_store import (  # noqa: E402
    _USER_IMPACT_PASSAGE_RE, _validate_user_impact_passage)
from interruption_contracts import (  # noqa: E402
    INTERRUPTION_POLICY_PACKET_CRITICAL_SIGNALS)

_BEHAVIOR = _REPO_ROOT / "skills/software-project-governance/references/behavior-protocol.md"
_BOUNDARY = _REPO_ROOT / "skills/software-project-governance/references/interaction-boundary.md"
_FAILURE_MODES = _REPO_ROOT / "skills/software-project-governance/references/agent-failure-modes.md"
_SKILL = _REPO_ROOT / "skills/software-project-governance/SKILL.md"
_SKILL_MIRROR = _REPO_ROOT / "project/e2e-test-project/skills/software-project-governance/SKILL.md"
_AUDIT_FRAMEWORK = _REPO_ROOT / "skills/software-project-governance/core/audit-framework.md"
_POLICY_TEMPLATE = _REPO_ROOT / "skills/software-project-governance/core/templates/user-interruption-policy.md"
_OVERVIEW = _REPO_ROOT / "commands/governance/overview.md"
_OVERVIEW_MIRROR = _REPO_ROOT / "project/e2e-test-project/commands/governance/overview.md"
_GOVERNANCE_ROUTER = _REPO_ROOT / "commands/governance.md"
_GOVERNANCE_ROUTER_MIRROR = _REPO_ROOT / "project/e2e-test-project/commands/governance.md"
_SKILLS_DIR = _REPO_ROOT / "skills"

#: Technical-judgment wording that must never be handed to the user as a
#: decision only the user can make (design §4.1: "技术判断不是关键决策").
_FORBIDDEN = ("架构", "技术选型", "技术栈", "模块拆分", "接口设计")

#: N10's two limited phrases; the same wording appears in nine Chinese places
#: and in the e2e mirrors.
_EXTERNAL_DEPENDENCY_LIMITS = (
    "带成本、许可证或长期运维负担的外部依赖",
    "数据格式或对外接口的不兼容变更",
)

#: M7.4 step 4 as one whole line. Filled with the line that landed in the
#: first review round; the second rework segment replaces it with the
#: Architect's final wording (CR0-01).
#: M7.4 step 4 as one whole line (phase2-final-texts §1; N1).
#: M7.4 step 4 as one whole line (phase2-final-texts §1; N1).
M74_STEP4_EXPECTED = (
    '4. **交付物审查（在 commit 之前 — MANDATORY，两种触发任一成立时）** — (a) 完成的任务修改了任何治理关键文件（SKILL.md、stage-gates.md、'
    'audit-framework.md、verify_workflow.py、lifecycle.md、profiles.md、onboarding.md、'
    'interaction-boundary.md、agent-failure-modes.md、skills/main-workflow/SKILL.md、infra/TOOLS.md、'
    'governance-init.md，'
    '以及主技能目录（skills/software-project-governance/）下 references/、core/ 与 infra/hooks/ 的全部文件，'
    '插件根下 commands/ 的全部命令文件、agents/ 的角色文件、agent-presets/ 的全部文件、各技能的 skills/*/SKILL.md，'
    'adapters/ 下各适配器的 adapter-manifest.json、host-contract.json、*.template 与 skill-shims/）；或 (b) 任务是 P0 级别，'
    '且这次交付含**用户看得见、用得上的成品**——成品是这次改动里属于产品的部分：产品代码（测试与夹具除外）与承载设计决策、设计的产品文档；'
    '只改治理记录、测试与夹具、构建与 CI 配置、调研与评审记录，或不改变行为的重构，不算成品。(a) 或 (b) 成立 → **MUST** 使用 AskUserQuestion '
    '向用户展示交付物以供审查。**AskUserQuestion 就是此步骤的输出。** 问题正文包含所做工作的简要摘要并请用户确认；'
    '(b) 成立时另写明成品是什么、在哪里看、怎么用。选项："确认——继续 commit" / "修改——需要改动" / "拒绝——回滚"。**审查在 commit 之前：commit 是通过审查的奖励，'
    '而非跳过审查的触发器。** 跳过本审查 = M5 使用不足违规（Failure Mode 11）。P0 任务 MUST 在步骤 1 的证据说明里写明 (b) 的判定及依据（`成品:可见——<路径>` '
    '或 `成品:不可见——<原因>`，原因只写事实，多个路径用「、」分隔，写在证据说明开头，其后用「；」接既有字段）。用户已就同类交付明确答复过的，按 M5.6 第 6 条沿用，'
    '不再问。提问无应答按 M5.6 处置——走第 2 条：继续提交属于 M5.3 列明的非关键决策（自然边界的 commit 时机），按现行 record_assumption 记录后继续提交，'
    '并标注「暂行、可推翻」；这次提交及包含它的后续提交在用户答复前 MUST NOT 推送。(a)、(b) 都不成立 → 进入步骤 5。'
)


def _read(path):
    return path.read_text(encoding="utf-8").splitlines()


def _sections(lines):
    """Yield (heading, level, body) for ATX sections.

    A fenced code block is body text: '#' lines inside ``` / ~~~ fences are
    never headings. The body stops at the next heading of any level; callers
    that need one heading level use ``_find_section``'s level filter.
    """
    heading = None
    level = 0
    body = []
    fence = None
    for line in lines:
        text = line.strip()
        if fence is not None:
            if heading is not None:
                body.append(line)
            if text.startswith(fence):
                fence = None
            continue
        if text.startswith("```") or text.startswith("~~~"):
            fence = text[:3]
            if heading is not None:
                body.append(line)
            continue
        stripped = line.lstrip("#")
        new_level = len(line) - len(stripped)
        if 0 < new_level <= 6 and stripped.startswith(" "):
            if heading is not None:
                yield heading, level, body
            heading = stripped.strip()
            level = new_level
            body = []
            continue
        if heading is not None:
            body.append(line)
    if heading is not None:
        yield heading, level, body


def _find_section(lines, needle, level):
    """Return the body of the one heading at ``level`` containing ``needle``."""
    matches = [body for heading, heading_level, body in _sections(lines)
               if heading_level == level and needle in heading]
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one level-{level} section matching {needle!r}, found {len(matches)}")
    return matches[0]


def _unfenced(lines):
    """Drop fenced code lines; a fence closes on a line with the same prefix."""
    fence = None
    result = []
    for line in lines:
        text = line.strip()
        if fence is not None:
            if text.startswith(fence):
                fence = None
            continue
        if text.startswith("```") or text.startswith("~~~"):
            fence = text[:3]
            continue
        result.append(line)
    return result


def _numbered_item(text):
    """True for a Markdown numbered item such as ``7. text`` (any number)."""
    head, sep, _rest = text.partition(". ")
    return bool(sep) and head.isdigit()


def _numbered_block(body, marker):
    body = _unfenced(body)
    start = next((i for i, line in enumerate(body) if marker in line), None)
    if start is None:
        raise AssertionError(f"marker {marker!r} not found")
    items = []
    for line in body[start + 1:]:
        text = line.strip()
        if _numbered_item(text):
            items.append(text)
        elif items and text:
            break
    if not items:
        raise AssertionError(f"no numbered list after {marker!r}")
    return items


def _bullet_block(body, marker):
    body = _unfenced(body)
    start = next((i for i, line in enumerate(body) if marker in line), None)
    if start is None:
        raise AssertionError(f"marker {marker!r} not found")
    bullets = []
    for line in body[start + 1:]:
        text = line.strip()
        if text.startswith("- "):
            bullets.append(text)
        elif bullets:
            break
    if not bullets:
        raise AssertionError(f"no bullet list after {marker!r}")
    return bullets


def _bullet_items(lines):
    return [line.strip() for line in _unfenced(lines) if line.strip().startswith("- ")]


def _numbered_items(lines):
    return [line.strip() for line in _unfenced(lines) if _numbered_item(line.strip())]


def _first_paragraph(body):
    paragraph = []
    for line in body:
        text = line.strip()
        if not text:
            if paragraph:
                break
            continue
        paragraph.append(text)
    return paragraph


def _table_rows(body):
    rows = []
    for line in _unfenced(body):
        text = line.strip()
        if not (text.startswith("|") and text.endswith("|")):
            continue
        cells = [cell.strip() for cell in text.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def _unique_line(lines, prefix):
    matches = [line.strip() for line in lines if line.strip().startswith(prefix)]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one line starting {prefix!r}, found {len(matches)}")
    return matches[0]


def _unique_row(body, first_cell):
    rows = [row for row in _table_rows(body) if row[0] == first_cell]
    if len(rows) != 1:
        raise AssertionError(f"expected exactly one table row {first_cell!r}, found {len(rows)}")
    return rows[0]


def _yaml_critical_triggers(lines):
    in_yaml = False
    collecting = False
    items = []
    for line in lines:
        text = line.strip()
        if not in_yaml:
            if text == "```yaml":
                in_yaml = True
            continue
        if text == "```":
            break
        if text == "critical_triggers:":
            collecting = True
            continue
        if collecting:
            if line.startswith("    - "):
                items.append(text)
            elif text:
                break
    return items


def _validation_outcome(description):
    try:
        _validate_user_impact_passage(description)
    except Exception as exc:  # StoreError carries the writer refusal
        return ("refused", type(exc).__name__)
    return ("ok", "")


class _NoForbiddenMixin:
    def assert_no_forbidden(self, label, texts):
        hits = [(label, term, text) for text in texts for term in _FORBIDDEN if term in text]
        self.assertFalse(hits, f"{label} still hands technical judgment to the user: {hits}")


class HelperGuardTests(unittest.TestCase):
    """The parsing helpers themselves (CR0-07)."""

    def test_sections_ignore_fenced_headings(self):
        lines = ["# Document", "```markdown", "# fenced heading", "```", "## Real", "body"]
        headings = [heading for heading, _level, _body in _sections(lines)]
        self.assertIn("Real", headings)
        self.assertNotIn("fenced heading", headings)

    def test_find_section_requires_the_heading_level(self):
        lines = ["## 判定原则", "top-level", "### 判定原则", "nested"]
        self.assertEqual(_find_section(lines, "判定原则", 2), ["top-level"])
        self.assertEqual(_find_section(lines, "判定原则", 3), ["nested"])

    def test_numbered_block_reads_every_item(self):
        body = ["**唯一打断条件**：", "1. a", "2. b", "3. c", "4. d",
                "5. e", "6. f", "7. g", "", "**自动执行范围**"]
        items = _numbered_block(body, "**唯一打断条件**")
        self.assertEqual(len(items), 7)
        self.assertTrue(items[-1].startswith("7. "))

    def test_item_scans_ignore_fenced_items(self):
        lines = ["- outside", "```", "- fenced bullet", "1. fenced number", "```", "1. numbered"]
        self.assertEqual(_bullet_items(lines), ["- outside"])
        self.assertEqual(_numbered_items(lines), ["1. numbered"])

    def test_table_rows_ignore_fenced_tables(self):
        lines = ["```", "| 架构方案 | x |", "```", "| a | b |"]
        self.assertEqual(_table_rows(lines), [["a", "b"]])


class BehaviorProtocolM53Tests(_NoForbiddenMixin, unittest.TestCase):
    """M5.3's key-decision bullet block and judgment sentence."""

    def test_key_decision_bullets_are_user_only(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        bullets = _bullet_block(body, "**关键决策**")
        for condition in ("意图或偏好", "不可逆或高代价", "风险接受", "授权"):
            self.assertTrue(any(condition in bullet for bullet in bullets),
                            f"missing M5.3 condition: {condition}")
        self.assert_no_forbidden("M5.3 关键决策 bullets", bullets)

    def test_technical_judgment_is_listed_as_non_key(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        bullets = _bullet_block(body, "**非关键决策**")
        self.assertTrue(any("技术判断" in bullet for bullet in bullets))

    def test_judgment_sentence_uses_user_visible_consequences(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        judgment = [line.strip() for line in body if line.strip().startswith("**判断标准**")]
        self.assertEqual(len(judgment), 1)
        self.assertIn("用户可见行为", judgment[0])
        self.assert_no_forbidden("M5.3 judgment sentence", judgment)

    def test_n10_m53_irreversible_bullet_carries_limited_phrases(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        bullet = _unique_line(body, "- **不可逆或高代价**")
        for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
            self.assertIn(phrase, bullet)


class InteractionBoundaryTests(_NoForbiddenMixin, unittest.TestCase):
    """The lists interaction-boundary.md uses to decide what must be escalated."""

    @classmethod
    def setUpClass(cls):
        cls.lines = _read(_BOUNDARY)

    def test_judgment_principles_are_user_only(self):
        body = _find_section(self.lines, "判定原则", 2)
        items = _numbered_block(body, "**默认自动执行")
        self.assertEqual(len(items), 3)
        self.assert_no_forbidden("判定原则", items)

    def test_type_c_review_rows_are_user_only(self):
        body = _find_section(self.lines, "类型 C：需用户确认", 3)
        rows = _table_rows(body)
        self.assertTrue(rows)
        self.assert_no_forbidden("类型 C rows", [" | ".join(row) for row in rows])

    def test_key_decision_table_is_user_only(self):
        body = _find_section(self.lines, "关键决策（必须停下来用 AskUserQuestion）", 3)
        rows = _table_rows(body)
        self.assertTrue(rows)
        self.assert_no_forbidden("关键决策 table rows", [" | ".join(row) for row in rows])

    def test_dri_escalation_column_is_user_only(self):
        body = _find_section(self.lines, "DRI 权限范围", 3)
        rows = _table_rows(body)
        header = rows[0]
        self.assertIn("需 Escalation 决定", header)
        escalation_index = header.index("需 Escalation 决定")
        escalation = [row[escalation_index] for row in rows[1:]]
        self.assertTrue(escalation)
        self.assert_no_forbidden("DRI Escalation column", escalation)
        # The same table keeps technical solution choice on the DRI side.
        decision_index = header.index("DRI 有权决定")
        self.assertTrue(any("技术方案选择" in row[decision_index] for row in rows[1:]))

    def test_maximum_autonomy_interrupt_list_is_user_only(self):
        body = _find_section(self.lines, "maximum-autonomy（最高权限）", 3)
        items = _numbered_block(body, "**唯一打断条件**")
        self.assert_no_forbidden("maximum-autonomy interrupt list", items)

    def test_dri_alignment_section_is_user_only(self):
        body = _find_section(self.lines, "DRI 与 M5.3 关键决策分类的对齐", 3)
        items = _bullet_items(body)
        self.assertTrue(items)
        self.assert_no_forbidden("DRI/M5.3 alignment", items)

    def test_n9_m52_relationship_line_points_at_step4(self):
        line = _unique_line(self.lines, "> **与 M5.2 触发映射的关系**")
        self.assertIn("此列表与行为协议 M5.2 触发映射互补", line)
        self.assertIn("交付物审查的触发以行为协议 M7.4 第 4 步为准", line)
        self.assertNotIn("P0 task completion", line)

    def test_n10_interaction_lists_carry_limited_phrases(self):
        key_table = _find_section(self.lines, "关键决策（必须停下来用 AskUserQuestion）", 3)
        dri_table = _find_section(self.lines, "DRI 权限范围", 3)
        texts = [
            _unique_line(self.lines, "- **irreversible** 或高代价决策"),
            _unique_line(self.lines, "1. 关键决策（范围/发布"),
            " | ".join(_unique_row(key_table, "外部依赖/对外接口")),
            " | ".join(_unique_row(dri_table, "外部依赖/对外接口")),
            _unique_line(self.lines, "- Escalation 决定关键决策"),
        ]
        for text in texts:
            for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
                self.assertIn(phrase, text)

    def test_n12_dri_architecture_row_names_the_dri_side(self):
        body = _find_section(self.lines, "DRI 权限范围", 3)
        row = _unique_row(body, "架构决策")
        self.assertIn("后果不满足 M5.3 任一条件时", row[1])

    def test_r1_m74_provisional_submit_exception_in_both_git_rows(self):
        for prefix in ("- git 全系列：", "- git：commit、push（非 force）"):
            line = _unique_line(self.lines, prefix)
            self.assertIn("（M7.4 第 4 步暂行提交、用户尚未答复的成品除外）", line)

    def test_option_capable_mirror_lines_agree(self):
        behavior = next(line for line in _read(_BEHAVIOR) if "可选项化的关键决策" in line)
        boundary = next(line for line in self.lines if "可选项化的关键决策" in line)

        def categories(line):
            start = line.index("（", line.index("可选项化的关键决策"))
            inner = line[start + 1:line.index("）", start)]
            # The behavior-protocol side carries a trailing reference ("，M5.3");
            # the categories before the first full-width comma are the mirror.
            return [part.strip() for part in inner.split("，")[0].split("/")]

        self.assertEqual(categories(behavior), categories(boundary))
        self.assert_no_forbidden("M5.1c mirror", ["/".join(categories(behavior))])


class ProtocolNarrowingTests(_NoForbiddenMixin, unittest.TestCase):
    """M7.3 / M7.4 wording narrowed to the user-only criteria."""

    def test_m73_flow_defect_fix_uses_user_only_criteria(self):
        body = _find_section(_read(_BEHAVIOR), "M7.3 实时关闭", 3)
        sentences = [line.strip() for line in body if "关键决策" in line]
        self.assertTrue(sentences)
        self.assert_no_forbidden("M7.3 key-decision sentence", sentences)

    def test_n1_m74_step4_matches_the_pinned_line(self):
        steps = [line for line in _read(_BEHAVIOR) if line.startswith("4. **交付物审查")]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0], M74_STEP4_EXPECTED)
        self.assertNotIn("P0 优先级或", steps[0])

    def test_n2_review_rationale_uses_both_triggers(self):
        paragraph = _unique_line(_read(_BEHAVIOR), "**为什么审查在 commit 之前")
        self.assertIn(
            "本审查在改动触及治理关键文件时触发；P0 任务另在交付用户看得见、用得上的成品时触发"
            "——除此之外不按任务优先级触发", paragraph)

    def test_n3_m72_exception_names_step4_generically(self):
        body = _find_section(_read(_BEHAVIOR), "M7.2 禁止的中断", 3)
        item = _numbered_block(body, "以下情况永远不是")[0]
        self.assertIn("M7.4 step 4 的交付物审查除外", item)
        self.assertNotIn("治理关键任务的交付物审查", item)

    def test_n4_step3_points_at_step4_list(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "3. **自审计**")
        self.assertIn("清单见步骤 4", step)

    def test_n5_step4_list_covers_references_core_agents_and_persona(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "4. **交付物审查")
        self.assertIn(
            "主技能目录（skills/software-project-governance/）下 references/、core/ 与 infra/hooks/ 的全部文件",
            step)
        self.assertIn(
            "adapters/ 下各适配器的 adapter-manifest.json、host-contract.json、*.template 与 skill-shims/",
            step)
        self.assertNotIn("hooks/pre-commit", step)

    def test_n6_step4_no_answer_and_push_exception(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "4. **交付物审查")
        self.assertIn("提问无应答按 M5.6 处置", step)
        self.assertIn("在用户答复前 MUST NOT 推送", step)

    def test_n14_m54_execution_chain_row_keeps_review_before_commit(self):
        body = _find_section(_read(_BEHAVIOR), "M5.4 何时跳过 AskUserQuestion", 3)
        row = _unique_row(
            body, "**执行链中途** — 正在连续动作序列中（例如，证据 → 验证 → 审计 → commit）")
        self.assertIn("交互边界就是 commit 之前", row[1])
        self.assertNotIn("commit 之后，继续下一个任务之前", row[1])

    def test_n15_step4_and_failure_mode_carry_product_trace_labels(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "4. **交付物审查")
        section = "\n".join(_find_section(_read(_FAILURE_MODES), "失败模式 11", 2))
        for text in (step, section):
            self.assertIn("成品:可见——", text)
            self.assertIn("成品:不可见——", text)


class SkillSummaryGuardTests(_NoForbiddenMixin, unittest.TestCase):
    """SKILL.md §B3's first paragraph (CR0-04, N10/N11)."""

    def test_b3_first_paragraph_is_user_only(self):
        body = _find_section(_read(_SKILL), "B3 提问规则三清单", 3)
        paragraph = _first_paragraph(body)
        self.assertTrue(paragraph)
        self.assertIn("用户可见行为", "".join(paragraph))
        self.assert_no_forbidden("SKILL.md B3", paragraph)

    def test_n10_n11_b3_first_paragraph_carries_limited_phrases(self):
        body = _find_section(_read(_SKILL), "B3 提问规则三清单", 3)
        paragraph = "".join(_first_paragraph(body))
        for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
            self.assertIn(phrase, paragraph)

    def test_n16_closing_check_excludes_provisional_push(self):
        lines = _read(_SKILL)
        item = _unique_line(lines, "**收工前检查（session 结束前）**")
        self.assertIn("暂行提交、用户尚未答复的成品不推送", item)


class CommandsSummaryGuardTests(_NoForbiddenMixin, unittest.TestCase):
    """The /governance key-decision summary list (CR0-04, N10)."""

    def test_overview_key_decision_summary_is_user_only(self):
        body = _find_section(_read(_OVERVIEW), "交互规则", 3)
        items = [item for item in _bullet_items(body)
                 if item.startswith("- **关键决策永远停下来**")]
        self.assertEqual(len(items), 1)
        self.assertIn("用户可见行为", items[0])
        self.assert_no_forbidden("overview key-decision summary", items)

    def test_router_key_decision_summary_is_user_only(self):
        lines = _read(_GOVERNANCE_ROUTER)
        items = [line.strip() for line in lines
                 if line.strip().startswith("- **AskUserQuestion 是唯一合法用户提问方式**")]
        self.assertEqual(len(items), 1)
        self.assertIn("用户可见行为", items[0])
        self.assert_no_forbidden("governance router key-decision summary", items)

    def test_n10_overview_summary_carries_limited_phrases(self):
        body = _find_section(_read(_OVERVIEW), "交互规则", 3)
        item = [item for item in _bullet_items(body)
                if item.startswith("- **关键决策永远停下来**")][0]
        for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
            self.assertIn(phrase, item)

    def test_n10_router_summary_carries_limited_phrases(self):
        item = _unique_line(_read(_GOVERNANCE_ROUTER),
                            "- **AskUserQuestion 是唯一合法用户提问方式**")
        for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
            self.assertIn(phrase, item)


class SiblingSkillGuardTests(_NoForbiddenMixin, unittest.TestCase):
    """Sibling skills carry no escalation list today; the scan is a guard."""

    _HEADING_HINTS = ("关键决策", "升级", "提问", "交互")

    @classmethod
    def setUpClass(cls):
        cls.paths = sorted(path for path in _SKILLS_DIR.glob("*/SKILL.md")
                           if path.parent.name != "software-project-governance")
        assert cls.paths

    def test_sibling_escalation_sections_are_user_only(self):
        for path in self.paths:
            for heading, _level, body in _sections(_read(path)):
                if not any(hint in heading for hint in self._HEADING_HINTS):
                    continue
                cells = [cell for row in _table_rows(body) for cell in row]
                items = _bullet_items(body) + _numbered_items(body)
                self.assert_no_forbidden(f"{path.name}: {heading}", cells + items)

    def test_sibling_ask_question_rows_and_items_are_user_only(self):
        for path in self.paths:
            texts = [cell for row in _table_rows(_read(path)) for cell in row]
            texts += _bullet_items(_read(path)) + _numbered_items(_read(path))
            for text in texts:
                if "AskUserQuestion" in text:
                    self.assert_no_forbidden(f"{path.name}: item", [text])


class FailureMode11Tests(_NoForbiddenMixin, unittest.TestCase):
    """Mirror of M7.4 step 4 (N7, N8, N15, ADR0R1-09)."""

    @classmethod
    def setUpClass(cls):
        cls.section = "\n".join(_find_section(_read(_FAILURE_MODES), "失败模式 11", 2))

    def test_n7_prevention_first_item_uses_step4_triggers(self):
        body = _find_section(_read(_FAILURE_MODES), "失败模式 11", 2)
        item = _unique_line(body, "- **M7.4 step 4**")
        self.assertIn(
            "修改 governance-critical 文件的任务，或交付用户看得见、用得上的成品的 P0 任务，"
            "交付物 MUST 通过 AskUserQuestion 审查后才能 commit", item)

    def test_n8_section_has_no_stale_triggers(self):
        for stale in ("step 5", "P0 task completion", "触发点，也不按任务优先级触发"):
            self.assertNotIn(stale, self.section)

    def test_n15_failure_mode_carries_product_trace_labels(self):
        for label in ("成品:可见——", "成品:不可见——"):
            self.assertIn(label, self.section)

    def test_r1_dec415_direction_paragraph(self):
        self.assertIn(
            "DEC-415 之后的口径：提问只在只有用户能定的事上发生（M5.3），"
            "交付物审查的触发只看 M7.4 step 4", self.section)


class AuditAndTemplateTests(unittest.TestCase):
    """D1's trigger row (N13) and the English interruption policy (N17, N18)."""

    def test_n13_d1_trigger_row_points_at_step4_list(self):
        body = _find_section(_read(_AUDIT_FRAMEWORK), "D1 — 项目目标一致性审计", 4)
        row = _unique_row(body, "触发时机")
        self.assertIn("governance-critical 文件（清单见行为协议 M7.4 第 4 步）", row[1])
        self.assertNotIn("main-workflow.md", row[1])
        self.assertNotIn("TOOLS.md", row[1])

    def test_n17_template_carries_limited_external_dependency(self):
        lines = _read(_POLICY_TEMPLATE)
        trigger = _unique_line(lines, '- "Ask the user before irreversible')
        example = _unique_line(lines, "- new external dependency")
        phrase = "external dependency with cost, license, or long-term operations burden"
        for line in (trigger, example):
            self.assertIn(phrase, line)
        self.assertNotIn("risk acceptance, external dependency, or mode change", trigger)
        self.assertFalse(example.startswith("- new external dependency ->"))

    def test_n18_template_signals_cover_the_packet_contract(self):
        items = _yaml_critical_triggers(_read(_POLICY_TEMPLATE))
        self.assertEqual(len(items), 3)
        joined = " ".join(items).lower()
        for signal in INTERRUPTION_POLICY_PACKET_CRITICAL_SIGNALS:
            self.assertIn(signal.lower(), joined)


class EvidenceTraceTests(unittest.TestCase):
    """N19: the 成品 label written at the start keeps the captures/validation stable."""

    def test_n19_product_label_position_does_not_change_captures_or_validation(self):
        description = (
            "成品:可见——a、b；事实依据:改了三处并重放；"
            "目标对齐:本片交付用户可见的审查规则；"
            "用户影响:获得=plugin update，感知=提交前多一次审查，体验变化=否，迁移指南=不需要。")
        without = description.replace("成品:可见——a、b；", "", 1)
        for text in (description, without):
            self.assertIsNotNone(FACT_BASIS_RE.search(text))
            self.assertIsNotNone(_USER_IMPACT_PASSAGE_RE.search(text))
        self.assertEqual(FACT_BASIS_RE.search(description).group(1),
                         FACT_BASIS_RE.search(without).group(1))
        self.assertEqual(_USER_IMPACT_PASSAGE_RE.search(description).group(1),
                         _USER_IMPACT_PASSAGE_RE.search(without).group(1))
        self.assertEqual(_validation_outcome(description), _validation_outcome(without))


class MirrorGuardTests(unittest.TestCase):
    """N10's e2e mirrors: byte-identical and carrying both limited phrases."""

    def test_n10_mirrors_are_byte_identical_and_carry_limits(self):
        pairs = (
            (_SKILL, _SKILL_MIRROR),
            (_OVERVIEW, _OVERVIEW_MIRROR),
            (_GOVERNANCE_ROUTER, _GOVERNANCE_ROUTER_MIRROR),
        )
        for source, mirror in pairs:
            self.assertEqual(source.read_bytes(), mirror.read_bytes())
            text = mirror.read_text(encoding="utf-8")
            for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
                self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
