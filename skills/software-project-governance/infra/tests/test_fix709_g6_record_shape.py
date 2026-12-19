"""FIX-709 G6: Check 10 (M5) record-shape recognition.

Design: ``.governance/materials/FIX-707/design/redo-gates.r2.md`` section 8
(DEC-639, DEC-640, P11), plus ``redo-gates.r2-addendum-1.md`` next to it,
supplement 7 (the G6R rework: must-fix 1 and ruling G-10). Records under
``docs/`` quote past questions and option menus inside tables, blockquotes,
fenced code blocks and HTML comments. Those rows are evidence, not agent
runtime instructions. FIX-703 worked around the literal scan by moving one
such record out of ``docs/architecture``; these tests pin the check-side
fix that lets the record stay in place.

Red readings differ by class: each class was red on the implementation
that preceded its own change.
  - G6, the four shape cases: BLOCKING before the record-shape rule.
  - G6R fail-closed cases (supplement 7, must-fix 1): an unterminated
    line-start ``<!--`` (under docs/, or in an entry file before a table
    row) and a mid-line ``<!--`` exempted the prose that followed; the
    classifier unit test was red on the same inputs.
  - G-10 (supplement 7): a blockquote in AGENTS.md and a closed fence in
    .governance/CLAUDE.md were exempt before the ruling.
  - G6N (REVIEW-FIX-709-R15 note N-1): a closing line was exempt even
    with prose after ``-->``.
Lock cases are green before and after the change they pin, by design:
``test_fence_marker_inside_comment_is_literal`` and the whitespace-only
closing line.
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import verify_workflow as vw
from checks import review_domain as rd


# The same question/option text in every record shape below. It triggers
# both literal arms when it appears as ordinary prose: the CN inline
# question arm (question words + "直接问") and the option-list arm
# ("(a)" + "选项").
_QUESTION_LINE = "直接问用户：要不要继续？"
_OPTION_LINE = "请输出选项：(a) 继续 (b) 停止"


class Fix709G6RecordShapeTests(unittest.TestCase):
    """Record shapes under docs/ never reach the literal M5 arms; the same
    text in a plain paragraph, in an entry file, or after an unclosed
    fence or comment still does (fail-closed). The three entry files
    exempt none of the four record shapes (G-10, addendum 1 supplement 7)."""

    def _m5_gate_root(self, root, claude_text="safe\n"):
        """Minimal root where the M5 structural checks (2/3/4) pass."""
        (root / "CLAUDE.md").write_text(claude_text, encoding="utf-8")
        (root / "commands").mkdir(parents=True)
        shutil.copyfile(_HERE.parents[3] / "commands/governance-init.md",
                        root / "commands/governance-init.md")
        ib_dir = root / "skills/software-project-governance/references"
        ib_dir.mkdir(parents=True)
        shutil.copyfile(_HERE.parents[3] / "skills/software-project-governance/SKILL.md",
                        ib_dir.parent / "SKILL.md")
        (ib_dir / "interaction-boundary.md").write_text(
            "Use AskUserQuestion at interaction boundaries.\n",
            encoding="utf-8",
        )

    def _write(self, root, rel_path, text):
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def _blocking(self, root):
        with patch.object(vw, "ROOT", root):
            base = vw.check_m5_compliance()
        return [i for i in base["issues"] if i["severity"] == "BLOCKING"]

    def _blocking_pairs(self, root):
        return [(i["line"], i["type"]) for i in self._blocking(root)]

    def _one_doc_root(self, body):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        self._m5_gate_root(root)
        self._write(root, "docs/architecture/record.md", body)
        return root

    def test_table_row_under_docs_is_record_shape(self):
        """FIX-703 class: a docs/ table row that RECORDS a past question
        and its option menu is not an agent instruction."""
        root = self._one_doc_root(
            "# 记录\n\n"
            f"| 记录 | {_QUESTION_LINE}{_OPTION_LINE} |\n")
        self.assertEqual(self._blocking(root), [])

    def test_blockquote_is_record_shape(self):
        root = self._one_doc_root(
            "# 记录\n\n"
            f"> {_QUESTION_LINE}\n"
            f"> > {_OPTION_LINE}\n")
        self.assertEqual(self._blocking(root), [])

    def test_fenced_code_block_is_record_shape(self):
        root = self._one_doc_root(
            "# 记录\n\n"
            "```text\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n"
            "```\n")
        self.assertEqual(self._blocking(root), [])

    def test_html_comment_is_record_shape(self):
        root = self._one_doc_root(
            "# 记录\n\n"
            "<!--\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n"
            "-->\n")
        self.assertEqual(self._blocking(root), [])

    def test_same_text_in_plain_paragraph_still_blocks(self):
        """The shape rule is about the line's role, not its vocabulary:
        the same sentence without a record shape keeps failing."""
        root = self._one_doc_root(
            "# 记录\n\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        types = sorted({i["type"] for i in self._blocking(root)})
        self.assertEqual(types, ["m5_inline_question_cn",
                                 "m5_option_list_no_auq"])

    def test_entry_file_table_still_blocks(self):
        """An entry table may carry instructions, so it keeps being
        scanned: AGENTS.md and .governance/CLAUDE.md are not record
        locations."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        self._m5_gate_root(root)
        row = f"| 规则 | {_QUESTION_LINE}{_OPTION_LINE} |\n"
        self._write(root, "AGENTS.md", row)
        self._write(root, ".governance/CLAUDE.md", row)
        blocking = self._blocking(root)
        self.assertEqual(
            sorted({i["file"] for i in blocking}),
            [".governance/CLAUDE.md", "AGENTS.md"])
        self.assertEqual({i["severity"] for i in blocking}, {"BLOCKING"})

    def test_unclosed_fence_does_not_hide_following_lines(self):
        """Fail-closed: a missing closing fence must not exempt the rest
        of the document (an unterminated fence is treated as ordinary
        text, not as a record block)."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "```text\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        self.assertEqual(self._blocking_pairs(root), [
            (4, "m5_inline_question_cn"),
            (5, "m5_option_list_no_auq"),
        ])

    def test_comment_marker_inside_fence_does_not_hide_later_prose(self):
        """Fail-closed context separation: ``<!--`` inside a closed code
        block is literal text and must not turn the prose after the block
        into a comment-shaped record."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "```text\n"
            "<!-- 未闭合的注释标记\n"
            "```\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        self.assertEqual(self._blocking_pairs(root), [
            (6, "m5_inline_question_cn"),
            (7, "m5_option_list_no_auq"),
        ])

    def test_unclosed_comment_does_not_hide_following_prose(self):
        """Fail-closed (G6R must-fix 1): a line-start ``<!--`` without any
        later ``-->`` is ordinary text; it must not exempt the rest of the
        document the way an unterminated fence must not."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "<!--\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        self.assertEqual(self._blocking_pairs(root), [
            (4, "m5_inline_question_cn"),
            (5, "m5_option_list_no_auq"),
        ])

    def test_entry_unclosed_comment_does_not_hide_table(self):
        """Fail-closed (G6R must-fix 1): an entry file's unterminated
        ``<!--`` does not turn the following table row into a record —
        entry files are normative sources (G-10)."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        self._m5_gate_root(root)
        self._write(
            root, "AGENTS.md",
            "<!--\n"
            f"| 规则 | {_QUESTION_LINE}{_OPTION_LINE} |\n")
        self.assertEqual(self._blocking_pairs(root), [
            (2, "m5_inline_question_cn"),
            (2, "m5_option_list_no_auq"),
        ])

    def test_fence_marker_inside_comment_is_literal(self):
        """N-3 lock: a fence marker inside a line-start HTML comment is
        literal text — it must not open a fence that would swallow the
        prose after the comment close."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "<!--\n"
            "```text\n"
            "-->\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n"
            "```\n")
        self.assertEqual(self._blocking_pairs(root), [
            (6, "m5_inline_question_cn"),
            (7, "m5_option_list_no_auq"),
        ])

    def test_inline_comment_marker_does_not_span_lines(self):
        """G6R must-fix 1: a mid-line ``<!--`` never crosses a line
        boundary; the next lines stay ordinary prose and keep blocking."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "正文 <!-- 行内标记\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        self.assertEqual(self._blocking_pairs(root), [
            (4, "m5_inline_question_cn"),
            (5, "m5_option_list_no_auq"),
        ])

    def test_comment_closing_line_with_trailing_prose_is_scanned(self):
        """G6N (REVIEW-FIX-709-R15 note N-1): a closing line is a record
        only when nothing but whitespace follows the first ``-->``. Prose
        after the close is rendered as visible text, so the whole line —
        comment part included — is scanned (conservative: it may
        over-report); the opener line above it stays exempt."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "<!--\n"
            f"--> {_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n")
        self.assertEqual(self._blocking_pairs(root), [
            (4, "m5_inline_question_cn"),
            (5, "m5_option_list_no_auq"),
        ])

    def test_comment_closing_line_with_only_whitespace_is_exempt(self):
        """G6N lock: record text on the closing line before ``-->``, with
        only whitespace after it, is still comment content — nothing is
        reported. Guards the fix above against over-correction (a closer
        that stopped being exempt)."""
        root = self._one_doc_root(
            "# 记录\n\n"
            "<!--\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE} -->  \n")
        self.assertEqual(self._blocking(root), [])

    def test_entry_file_blockquote_and_closed_fence_still_block(self):
        """G-10: the three entry files are normative sources — none of the
        four record shapes is exempt there. A blockquote in AGENTS.md and
        a closed fence in .governance/CLAUDE.md still BLOCK."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        self._m5_gate_root(root)
        self._write(root, "AGENTS.md", f"> {_QUESTION_LINE}\n")
        self._write(
            root, ".governance/CLAUDE.md",
            "```text\n"
            f"{_QUESTION_LINE}\n"
            f"{_OPTION_LINE}\n"
            "```\n")
        self.assertEqual(self._blocking_pairs(root), [
            (1, "m5_inline_question_cn"),
            (2, "m5_inline_question_cn"),
            (3, "m5_option_list_no_auq"),
        ])

    def test_is_record_shape_line_unit(self):
        """The named classifier returns the shape decision line by line."""
        doc = "docs/architecture/record.md"
        lines = [
            "普通段落",                       # 0
            "> 引用里的提问：要不要继续？",      # 1
            "> > 嵌套引用",                   # 2
            "| 记录 | 选项 (a) |",            # 3
            "```text",                        # 4 opener
            f"{_QUESTION_LINE}",              # 5 body
            "```",                            # 6 closer
            "<!--",                           # 7 opener
            f"{_OPTION_LINE}",                # 8 body
            "-->",                            # 9 closer
            "结尾普通段落",                    # 10
        ]
        expected = [False, True, True, True, True, True, True, True, True,
                    True, False]
        self.assertEqual(
            [rd._is_record_shape_line(lines, i, doc) for i in range(len(lines))],
            expected)
        # G-10: entry files exempt no record shape (table, quote, fence,
        # comment).
        for rel_path in ("AGENTS.md", "CLAUDE.md", ".governance/CLAUDE.md"):
            self.assertEqual(
                [i for i in range(len(lines))
                 if rd._is_record_shape_line(lines, i, rel_path)],
                [])
        # An unterminated fence is ordinary text (fail-closed).
        unclosed = ["```text", f"{_QUESTION_LINE}"]
        self.assertEqual(
            [rd._is_record_shape_line(unclosed, i, doc)
             for i in range(len(unclosed))],
            [False, False])
        # A line-start comment without a later closer is ordinary text; a
        # mid-line marker never opens a context.
        unclosed_comment = ["<!--", f"{_QUESTION_LINE}"]
        self.assertEqual(
            [rd._is_record_shape_line(unclosed_comment, i, doc)
             for i in range(len(unclosed_comment))],
            [False, False])
        inline_comment = ["正文 <!-- 标记", f"{_QUESTION_LINE}"]
        self.assertEqual(
            [rd._is_record_shape_line(inline_comment, i, doc)
             for i in range(len(inline_comment))],
            [False, False])
        # A same-line line-start comment is a record only when it is the
        # whole line; trailing prose keeps the whole line ordinary.
        self.assertTrue(rd._is_record_shape_line(["<!-- 纯注释 -->"], 0, doc))
        self.assertFalse(rd._is_record_shape_line(
            [f"<!-- 注 --> {_QUESTION_LINE}"], 0, doc))
        # G6N (REVIEW-FIX-709-R15 note N-1): the closing line of a
        # multi-line comment is a record only when nothing but whitespace
        # follows the first ``-->``; trailing prose is rendered as visible
        # text, so that whole line stays ordinary and is scanned.
        closing_prose = ["<!--", _QUESTION_LINE, f"--> {_QUESTION_LINE}"]
        self.assertEqual(
            [rd._is_record_shape_line(closing_prose, i, doc)
             for i in range(len(closing_prose))],
            [True, True, False])
        # Lock: a closing line with record text before ``-->`` and only
        # whitespace after it stays exempt.
        closing_blank = ["<!--", _QUESTION_LINE, f"{_OPTION_LINE} -->  \t"]
        self.assertEqual(
            [rd._is_record_shape_line(closing_blank, i, doc)
             for i in range(len(closing_blank))],
            [True, True, True])


if __name__ == "__main__":
    unittest.main()
