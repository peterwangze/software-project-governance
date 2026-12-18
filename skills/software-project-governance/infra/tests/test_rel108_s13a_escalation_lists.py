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
    '4. **交付物审查（在 commit 之前 — 只对 P0 且含用户看得见、用得上的成品）** — '
    '交付审查只对用户看得见、用得上的成品，在自然验收点做一次；改治理关键文件不触发用户审查。'
    '审查在 commit 之前；无应答按 M5.6 暂行，提交在答复前不推送。'
    'P0 任务 MUST 在步骤 1 的证据说明里写明成品的判定及依据（`成品:可见——<路径>` '
    '或 `成品:不可见——<原因>`，原因只写事实，多个路径用「、」分隔，写在证据说明开头，其后用「；」接既有字段）。'
    '成品可复验、用户能操作时，用 AskUserQuestion（F-01）展示成品与复验方法；'
    '同一交付用户已答复过的，按 M5.6 第 6 条沿用，不再问。不是成品的交付 → 进入步骤 5。'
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
    """M5.3 points at the single B3 rule instead of restating it.

    FIX-708 R1 (DEC-638/DEC-639/P11): the key/non-key bullet copies and the
    judgment sentence were removed from M5.3; B3 in SKILL.md is the only
    authoritative statement. The guards below keep the surviving technical
    judgment and the limited-phrase surface (M5.6) under observation.
    """

    def test_m53_points_at_b3_and_drops_the_bullet_copy(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        self.assertIn("B3 三关", "\n".join(body))
        self.assertFalse([line for line in body if line.strip().startswith("**关键决策**")])

    def test_technical_judgment_survives_as_non_key(self):
        body = _find_section(_read(_BEHAVIOR), "M5.3 关键决策分类", 3)
        line = _unique_line(body, "**技术判断不是关键决策**")
        self.assertIn("技术判断不是关键决策", line)
        # This paragraph names the technical categories precisely because it
        # keeps them on the DRI side; the forbidden-word mixin only applies
        # to lists offered to the user (design §1.1).

    def test_n10_m56_no_provisional_categories_carry_limited_phrases(self):
        body = _find_section(_read(_BEHAVIOR), "M5.6 ", 3)
        line = _unique_line(body, "2. **可逆且在已授权范围内的事项**")
        self.assertIn("带成本、许可证或长期运维负担的外部依赖", line)
        self.assertTrue("数据格式或对外接口的不兼容变更" in line
                        or "对外接口或数据格式的不兼容变更" in line)


class InteractionBoundaryTests(_NoForbiddenMixin, unittest.TestCase):
    """The lists interaction-boundary.md uses to decide what must be escalated.

    FIX-708 R1 rework (addendum-1 N-10; ledger items 7, 8, 10, 11, 14, 17;
    DEC-638/DEC-639/P11): the judgment principles, Type C table, key-decision
    table and DRI table are deleted as separate criteria copies; the tests
    below guard that each section points at SKILL.md B3 and that the retained
    technical/limited-phrase surfaces stay intact.
    """

    @classmethod
    def setUpClass(cls):
        cls.lines = _read(_BOUNDARY)

    def test_judgment_principles_are_a_b3_pointer(self):
        body = _find_section(self.lines, "判定原则", 2)
        text = "\n".join(body)
        self.assertIn("判定按 SKILL.md B3", text)
        self.assertFalse([line for line in body if line.strip().startswith("1. 需要表达")])

    def test_type_c_is_a_b3_pointer(self):
        body = _find_section(self.lines, "类型 C：需用户确认", 3)
        text = "\n".join(body)
        self.assertIn("按 SKILL.md B3 三关判定", text)
        self.assertFalse(_table_rows(body))

    def test_key_decision_table_is_replaced_by_a_pointer(self):
        body = _find_section(self.lines, "关键决策分类", 2)
        text = "\n".join(body)
        self.assertIn("按 SKILL.md B3 三关判定", text)
        self.assertIn("交付物审查的触发以行为协议 M7.4 第 4 步为准", text)
        self.assertFalse(_table_rows(body))

    def test_dri_escalation_is_a_b3_pointer(self):
        body = _find_section(self.lines, "DRI 决策权限定义", 2)
        text = "\n".join(body)
        self.assertIn("先按 SKILL.md B3 三关判定", text)
        self.assertIn("技术方案、已确认方向内的排序由 DRI 自己定并记录", text)
        self.assertFalse([line for line in body if line.strip().startswith("### DRI 权限范围")])

    def test_maximum_autonomy_interrupt_list_is_user_only(self):
        body = _find_section(self.lines, "maximum-autonomy（最高权限）", 3)
        items = _numbered_block(body, "**唯一打断条件**")
        self.assert_no_forbidden("maximum-autonomy interrupt list", items)

    def test_n10_interaction_lists_carry_limited_phrases(self):
        # FIX-708 R1: the deleted key/DRI tables no longer carry the two
        # limited phrases; the retained M5.6 seven-category line and the
        # overview summary do (design §2 item 41 and the overview copy).
        behavior = _find_section(_read(_BEHAVIOR), "M5.6 ", 3)
        item = _unique_line(behavior, "2. **可逆且在已授权范围内的事项**")
        self.assertIn("带成本、许可证或长期运维负担的外部依赖", item)
        self.assertTrue("数据格式或对外接口的不兼容变更" in item
                        or "对外接口或数据格式的不兼容变更" in item)
        # Addendum-1 item 45: the overview pointer carries neither phrase.
        overview = _read(_OVERVIEW)
        for phrase in _EXTERNAL_DEPENDENCY_LIMITS:
            self.assertNotIn(phrase, overview)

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

    def test_n2_review_rationale_uses_only_the_product_trigger(self):
        # FIX-708 R2 (design §3.3; DEC-638/P11): 治理关键文件改动不再触发
        # 用户交付审查，只保留 P0 成品这一条触发。
        paragraph = _unique_line(_read(_BEHAVIOR), "**为什么审查在 commit 之前")
        self.assertNotIn("本审查在改动触及治理关键文件时触发", paragraph)
        self.assertIn(
            "本审查只在 P0 任务交付用户看得见、用得上的成品时触发，在自然验收点做一次", paragraph)
        self.assertIn("改治理关键文件不触发用户审查", paragraph)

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
        # FIX-708 R2: the list stays as the definition used by step 3/D1 but
        # no longer triggers user delivery review (design §3.3).
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        note = _unique_line(body, "> 治理关键文件清单")
        self.assertIn(
            "主技能目录（skills/software-project-governance/）下 references/、core/ 与 infra/hooks/ 的全部文件",
            note)
        self.assertIn(
            "adapters/ 下各适配器的 adapter-manifest.json、host-contract.json、*.template 与 skill-shims/",
            note)
        self.assertNotIn("hooks/pre-commit", note)

    def test_n6_step4_no_answer_and_push_exception(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "4. **交付物审查")
        self.assertIn("无应答按 M5.6 暂行", step)
        self.assertIn("提交在答复前不推送", step)

    # FIX-708 R1 (DEC-639/P11): the M5.4 skip table was deleted; the
    # review-before-commit obligation is still pinned by the M7.4 step 4
    # line guarded below (test_n1_m74_step4_matches_the_pinned_line) and by
    # test_n6_step4_no_answer_and_push_exception.

    def test_n15_step4_and_failure_mode_carry_product_trace_labels(self):
        body = _find_section(_read(_BEHAVIOR), "M7.4 任务完成协议", 3)
        step = _unique_line(body, "4. **交付物审查")
        section = "\n".join(_find_section(_read(_FAILURE_MODES), "失败模式 11", 2))
        for text in (step, section):
            self.assertIn("成品:可见——", text)
            self.assertIn("成品:不可见——", text)


class SkillSummaryGuardTests(_NoForbiddenMixin, unittest.TestCase):
    """SKILL.md §B3's first paragraph (CR0-04, N10/N11)."""

    def test_b3_first_paragraph_is_default_not_ask(self):
        body = _find_section(_read(_SKILL), "B3 何时问用户", 3)
        paragraph = _first_paragraph(body)
        self.assertTrue(paragraph)
        self.assertIn("默认不停、不问", "".join(paragraph))
        self.assert_no_forbidden("SKILL.md B3", paragraph)

    def test_n10_n11_b3_keeps_the_user_only_and_workflow_side_split(self):
        # FIX-708 R1 (design §1.2): B3 states the user-only categories as
        # gates and names what the workflow resolves itself; the exact
        # limited phrases now live in M5.6 and the overview summary.
        body = "\n".join(_find_section(_read(_SKILL), "B3 何时问用户", 3))
        self.assertIn("只有用户能给", body)
        self.assertIn("技术取法、内部限额、审查不收敛、流程怎么走", body)
        self.assertIn("由工作流自己解决", body)

    def test_n16_closing_check_excludes_provisional_push(self):
        lines = _read(_SKILL)
        item = _unique_line(lines, "**收工前检查（session 结束前）**")
        self.assertIn("暂行提交、用户尚未答复的成品不推送", item)


class CommandsSummaryGuardTests(_NoForbiddenMixin, unittest.TestCase):
    """The /governance key-decision summary list (CR0-04, N10)."""

    def test_overview_key_decision_summary_is_a_b3_pointer(self):
        # FIX-708 R1 rework (addendum-1 item 45; DEC-638/P11): the overview
        # key-decision list is a B3 pointer now; its old phrases are gone.
        body = _find_section(_read(_OVERVIEW), "交互规则", 3)
        items = [item for item in _bullet_items(body)
                 if item.startswith("- **关键决策**")]
        self.assertEqual(len(items), 1)
        self.assertIn("提问按主技能 B3 三关", items[0])
        self.assert_no_forbidden("overview key-decision summary", items)

    def test_router_key_decision_summary_is_a_b3_pointer(self):
        # FIX-708 R1 (design §2 item 25): the router no longer copies the
        # key-decision list; it points at B3.
        lines = _read(_GOVERNANCE_ROUTER)
        items = [line.strip() for line in lines
                 if line.strip().startswith("- **AskUserQuestion 是唯一合法用户提问方式**")]
        self.assertEqual(len(items), 1)
        self.assertIn("提问按主技能 B3 三关", items[0])
        self.assert_no_forbidden("governance router key-decision summary", items)

    def test_n10_overview_summary_carries_limited_phrases(self):
        # FIX-708 R1 rework (addendum-1 item 45; P11): the overview summary no
        # longer restates the categories. The two limited phrases are retained
        # in M5.6 item 41, so the guard moves to that authoritative surface.
        behavior = _find_section(_read(_BEHAVIOR), "M5.6 ", 3)
        item = _unique_line(behavior, "2. **可逆且在已授权范围内的事项**")
        self.assertIn("带成本、许可证或长期运维负担的外部依赖", item)
        self.assertTrue("数据格式或对外接口的不兼容变更" in item
                        or "对外接口或数据格式的不兼容变更" in item)

    # FIX-708 R1 (design §2 item 25): the router summary is a pointer now;
    # the retained limited-phrase surface is M5.6 item 41 (design §2 item 41).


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

    def test_n7_prevention_first_item_scopes_review_to_products(self):
        # FIX-708 R1 (design §3.3 / §2 item 19): 治理关键文件改动不再触发
        # 用户交付审查；只对用户看得见、用得上的成品在自然验收点做一次。
        body = _find_section(_read(_FAILURE_MODES), "失败模式 11", 2)
        item = _unique_line(body, "- **M7.4 step 4**")
        self.assertIn("交付物审查只对用户看得见、用得上的成品，在自然验收点做一次", item)
        self.assertIn("改治理关键文件不触发用户审查", item)
        self.assertIn("审查在 commit 之前", item)

    def test_n8_section_has_no_stale_triggers(self):
        for stale in ("step 5", "P0 task completion", "触发点，也不按任务优先级触发"):
            self.assertNotIn(stale, self.section)

    def test_n15_failure_mode_carries_product_trace_labels(self):
        for label in ("成品:可见——", "成品:不可见——"):
            self.assertIn(label, self.section)

    def test_r1_dec415_direction_paragraph(self):
        # FIX-708 R1 rework (addendum-1 N-10; ledger item 19/20; DEC-638/P11):
        # the old "默认是问" paragraphs are deleted; this test keeps the
        # surviving DEC-415 direction sentence pointed at B3 and M7.4 step 4.
        self.assertIn(
            "DEC-415 之后的口径：提问只在只有用户能定的事上发生（B3 三关），"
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
    """N10's e2e mirrors stay byte-identical; the retained surfaces carry the
    two limited phrases.

    FIX-708 R1 (design §1.1/§2 items 25/38): SKILL.md B3 and the router
    summary no longer restate the limited phrases, so the phrase check moves
    to the overview copy; byte identity still covers all three mirrors.
    """

    def test_n10_mirrors_are_byte_identical_and_carry_limits(self):
        pairs = (
            (_SKILL, _SKILL_MIRROR),
            (_OVERVIEW, _OVERVIEW_MIRROR),
            (_GOVERNANCE_ROUTER, _GOVERNANCE_ROUTER_MIRROR),
        )
        for source, mirror in pairs:
            self.assertEqual(source.read_bytes(), mirror.read_bytes())
        # Addendum-1 item 45: the overview is a pointer, so the limited-phrase
        # guard follows the phrase to its retained M5.6 item 41 surface.
        text = _read(_BEHAVIOR)
        line = _unique_line(text, "2. **可逆且在已授权范围内的事项**")
        self.assertIn("带成本、许可证或长期运维负担的外部依赖", line)
        self.assertTrue("数据格式或对外接口的不兼容变更" in line
                        or "对外接口或数据格式的不兼容变更" in line)


if __name__ == "__main__":
    unittest.main()
