"""FIX-559 (REL-108 S5) — ``unresolved_blockers`` write/read single source.

Guards for the annotation whitelist (design addendum 05 R3 §5):
  * read side: a zero followed only by separators and ``P0``-``P3`` count
    items is provably zero; anything else (``P1: 1``, CJK attachments,
    leading-zero counts, spaces around ``=``) is not;
  * write side: whitelist-internal annotated zeros pass, non-whitelist ones
    CONFLICT, and a table row whose FIRST cell is the key always CONFLICTs;
  * transition: evidence dated before ``BLOCKER_WHITELIST_EFFECTIVE_DATE``
    keeps the 0.102.0 judgment (parse and provably-zero), records re-read by
    the pre-commit gate keep it too; the file channel (no date) stays strict;
  * the seven synchronized wordings point at M7.4 step 4.6 (C4).

Only tokens (key, value, attached annotation) enter this file — no consumer
project text, no prose fixtures.
"""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import verify_workflow as vw  # noqa: E402
from git_env import clean_git_env  # noqa: E402
from checks import review_domain as rd  # noqa: E402
import review_record as rr  # noqa: E402
from review_facts import _record  # noqa: E402

_SKILL = _INFRA_DIR.parent

_NON_WHITELIST_ANNOTATED = (
    "unresolved_blockers=0（P1: 1）",
    "unresolved_blockers=0（P1 级 1 条）",
    "unresolved_blockers=0，p1=1",
    "unresolved_blockers=0，P1: 1",
    "unresolved_blockers=0.5",
)

_WHITELIST_ZERO = (
    "unresolved_blockers=0",
    "unresolved_blockers=0（P0=0，P1=0，P2=0）",
    "unresolved_blockers=0，P3=8",
    "unresolved_blockers=0 P3=8",
    "unresolved_blockers=0 P1=0 P2=0",
    "`unresolved_blockers=0`",
    "**unresolved_blockers=0**",
    "`unresolved_blockers=0（P0=0，P1=0）`",
)

_LEADING_ZERO_OR_SPELLING = (
    "unresolved_blockers=0（P1=01）",
    "unresolved_blockers=0 P1=010",
    "unresolved_blockers=0 P1×007",
    "unresolved_blockers=0 P1 = 1",
    "unresolved_blockers=0 P1=１",
)

_COLON_PAIRS = (
    ("unresolved_blockers: 0", "unresolved_blockers=0"),
    ("unresolved_blockers：0", "unresolved_blockers=0"),
    ("unresolved_blockers : 0", "unresolved_blockers=0"),
    ("unresolved_blockers:  0", "unresolved_blockers=0"),
    ("unresolved_blockers :0", "unresolved_blockers=0"),
)

_COLON_TAIL_PAIRS = (
    ("unresolved_blockers: 0 P1×1", "unresolved_blockers=0 P1×1"),
    ("unresolved_blockers: 0，P1: 1", "unresolved_blockers=0，P1: 1"),
    ("unresolved_blockers: 0 P3=8", "unresolved_blockers=0 P3=8"),
    ("unresolved_blockers: 0，P3=8", "unresolved_blockers=0，P3=8"),
)

_NINE_REGISTRATION_SHAPES = (
    "| 字段 | unresolved_blockers | 0 |",
    "| 字段 | unresolved_blockers | 2 |",
    "该报告 unresolved_blockers 为 0，无阻断",
    "我们确认 unresolved_blockers 是 0",
    "unresolved_blockers 0",
    "| x | unresolved_blockers | 0 | y |",
    "| 字段 | unresolved_blockers=0 |",
    "| 说明 | unresolved_blockers=0 |",
    "备注：unresolved_blockers=0 P1×1",
)

_MENTION_WITH_DECLARATION = (
    ("报告提到 `unresolved_blockers` 这个键", "missing"),
    ("## unresolved_blockers", "missing"),
    ("- unresolved_blockers", "missing"),
    ("```\nunresolved_blockers=2\n```", "missing"),
)

_PLAN_HEADER = (
    "# 计划\n\n"
    "### 优先级一览\n\n"
    "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
    "|--------|----|------|------|---------|---------|------|\n"
)


def _report(*lines):
    return ("# Report\n\n**审查结论**: **APPROVED_WITH_NOTES**\n\n"
            + "\n".join(lines) + "\n")


def _is_zero(token, *, pre_whitelist=False):
    """Read-side judgment: legal zero OR invalid-but-provably-zero."""
    facts = rd._parse_unresolved_blockers_fields(
        token.splitlines(), pre_whitelist=pre_whitelist)
    if facts["status"] == "valid":
        return facts["value"] == 0
    return rd._blocker_evidence_provably_zero(
        facts, pre_whitelist=pre_whitelist)


def _handwritten_file(conclusion, extra_lines=()):
    lines = [
        "# 审查报告",
        "",
        "审查对象：目标产物直读；事实依据逐项核验。",
        "",
        "审查结论：**{0}**".format(conclusion),
        "",
    ]
    lines.extend(extra_lines)
    lines.append("")
    return "\n".join(lines)


def _live_run(plan_rows, files, evidence_rows=()):
    plan = _PLAN_HEADER + "".join(plan_rows)
    with tempfile.TemporaryDirectory() as td:
        gov = Path(td) / ".governance"
        gov.mkdir()
        (gov / "plan-tracker.md").write_text(plan, encoding="utf-8")
        (gov / "evidence-log.md").write_text(
            "".join(row + "\n" for row in evidence_rows), encoding="utf-8")
        for name, text in files.items():
            (gov / name).write_text(text, encoding="utf-8")
        with mock.patch.object(vw, "SAMPLE_PATH", gov / "plan-tracker.md"), \
             mock.patch.object(vw, "EVIDENCE_PATH", gov / "evidence-log.md"), \
             mock.patch.object(vw, "GOVERNANCE_DIR", gov):
            return vw.check_review_closure()


class BlockedWhitelistReadTests(unittest.TestCase):
    def test_fix559_non_whitelist_annotations_are_not_provable(self):
        for field in _NON_WHITELIST_ANNOTATED:
            facts = rd._parse_unresolved_blockers_fields([field])
            self.assertEqual(facts["status"], "invalid", field)
            self.assertFalse(
                rd._blocker_evidence_provably_zero(facts), field)

    def test_fix559_spaced_nonzero_annotation_is_not_a_zero(self):
        facts = rd._parse_unresolved_blockers_fields(
            ["unresolved_blockers=0 P1×1"])
        self.assertEqual(facts["status"], "invalid")
        self.assertFalse(rd._blocker_evidence_provably_zero(facts))

    def test_fix559_whitelist_annotations_stay_zero(self):
        for field in _WHITELIST_ZERO:
            facts = rd._parse_unresolved_blockers_fields([field])
            zero = (facts["status"] == "valid" and facts["value"] == 0) or (
                facts["status"] == "invalid"
                and rd._blocker_evidence_provably_zero(facts))
            self.assertTrue(zero, field)

    def test_fix559_leading_zero_and_other_spellings_are_not_provable(self):
        for field in _LEADING_ZERO_OR_SPELLING:
            facts = rd._parse_unresolved_blockers_fields([field])
            self.assertEqual(facts["status"], "invalid", field)
            self.assertFalse(
                rd._blocker_evidence_provably_zero(facts), field)
        # Same boundary before and after: no separator before the count item.
        facts = rd._parse_unresolved_blockers_fields(
            ["unresolved_blockers=0P1=0"])
        self.assertFalse(rd._blocker_evidence_provably_zero(facts))

    def test_fix559_colon_forms_pair_with_equals(self):
        for colon, equals in _COLON_PAIRS:
            c = rd._parse_unresolved_blockers_fields([colon])
            e = rd._parse_unresolved_blockers_fields([equals])
            self.assertEqual((c["status"], c["value"]),
                             (e["status"], e["value"]), (colon, equals))
            self.assertTrue(_is_zero(colon), colon)
            self.assertTrue(_is_zero(equals), equals)
        for colon, equals in _COLON_TAIL_PAIRS:
            c = rd._parse_unresolved_blockers_fields([colon])
            e = rd._parse_unresolved_blockers_fields([equals])
            self.assertEqual((c["status"], c["value"]),
                             (e["status"], e["value"]), (colon, equals))
            self.assertEqual(_is_zero(colon), _is_zero(equals), (colon, equals))
            self.assertEqual(_is_zero(colon), "P3" in colon, (colon, equals))
            self.assertEqual(
                rd._blocker_evidence_provably_zero(c),
                rd._blocker_evidence_provably_zero(e), (colon, equals))
            if "P3" not in colon:
                self.assertFalse(
                    rd._blocker_evidence_provably_zero(c), (colon, equals))
                self.assertFalse(
                    rd._blocker_evidence_provably_zero(e), (colon, equals))

    def test_fix559_colon_form_keeps_pre_whitelist_judgment(self):
        # Before the change a colon was not a separator; pre_whitelist keeps it.
        colon = rd._parse_unresolved_blockers_fields(
            ["unresolved_blockers: 0"], pre_whitelist=True)
        self.assertEqual(colon["status"], "invalid")
        self.assertFalse(
            rd._blocker_evidence_provably_zero(colon, pre_whitelist=True))
        equals = rd._parse_unresolved_blockers_fields(
            ["unresolved_blockers=0"], pre_whitelist=True)
        self.assertEqual((equals["status"], equals["value"]), ("valid", 0))
        # A colon tail is not judged by the whitelist in pre-whitelist mode.
        facts = rd._parse_unresolved_blockers_fields(
            ["unresolved_blockers: 0 P1×1"], pre_whitelist=True)
        self.assertEqual((facts["status"], facts["value"]), ("invalid", None))


class BlockedWhitelistWriteTests(unittest.TestCase):
    def test_fix559_annotated_zero_no_longer_conflicts(self):
        self.assertEqual(
            rr._conflicting_blocker_fields(
                _report("unresolved_blockers=0（P0=0，P1=0，P2=0）")), [])

    def test_fix559_unprovable_annotations_conflict(self):
        fields = _NON_WHITELIST_ANNOTATED + (
            "unresolved_blockers=0 备注均不阻断",)
        for field in fields:
            self.assertTrue(
                rr._conflicting_blocker_fields(_report(field)), field)

    def test_fix559_table_rows_with_key_in_first_cell_are_judged(self):
        rows = (
            "| unresolved_blockers | 2 |",
            "| unresolved_blockers | 0 |",
            "| unresolved_blockers | 2 | 备注 |",
            "| unresolved_blockers |",
            "- | unresolved_blockers | 2 |",
        )
        for row in rows:
            self.assertTrue(
                rr._conflicting_blocker_fields(_report(row)), row)
        # Counterexamples: a single-cell field is not a key-first table row,
        # and a key in a later cell is outside this rule (both sides unchanged).
        for row in ("| unresolved_blockers=0 |",
                    "| 字段 | unresolved_blockers | 0 |"):
            self.assertEqual(
                rr._conflicting_blocker_fields(_report(row)), [], row)


class BlockedWhitelistConsistencyTests(unittest.TestCase):
    _SAMPLES = (
        "unresolved_blockers=0",
        "unresolved_blockers=0（P0=0，P1=0，P2=0）",
        "unresolved_blockers=0 P3=8",
        "unresolved_blockers=0 P1=0 P2=0",
        "unresolved_blockers=0 P1×1",
        "unresolved_blockers=0 备注均不阻断",
        "unresolved_blockers=0，P1: 1",
        "unresolved_blockers=0（P1: 1）",
        "unresolved_blockers=0（P1 级 1 条）",
        "unresolved_blockers=0，p1=1",
        "unresolved_blockers=0.5",
        "unresolved_blockers=0，P0=0/P1×1/P2×3",
        "unresolved_blockers=2",
        "unresolved_blockers=0，P3=8",
        "unresolved_blockers=0 P1 = 1",
        "unresolved_blockers=0P1=0",
        "unresolved_blockers=0 P1=１",
        "unresolved_blockers=0 P1=01",
        "unresolved_blockers=0（P1=01）",
        "`unresolved_blockers=0`",
        "**unresolved_blockers=0**",
    )

    def test_fix559_write_and_read_share_one_judgment(self):
        for sample in self._SAMPLES:
            write_passes = not rr._conflicting_blocker_fields(sample)
            read_zero = _is_zero(sample)
            self.assertEqual(write_passes, read_zero, sample)

    def test_fix559_table_rows_agree_on_both_sides(self):
        for row in ("| unresolved_blockers | 0 |",
                    "| unresolved_blockers | 2 |",
                    "| unresolved_blockers | 2 | 备注 |"):
            facts = rd._parse_unresolved_blockers_fields([row])
            self.assertEqual(facts["status"], "invalid", row)
            self.assertFalse(
                rd._blocker_evidence_provably_zero(facts), row)
            self.assertTrue(rr._conflicting_blocker_fields(_report(row)), row)


class BlockedWhitelistRegistrationTests(unittest.TestCase):
    """The registration-only three judgments (A §3.4 last clause)."""

    def test_fix559_nine_shapes_are_refused(self):
        reasons = ("trailing", "nonzero", "missing", "missing", "missing",
                   "trailing", "trailing", "trailing", "trailing")
        for shape, reason in zip(_NINE_REGISTRATION_SHAPES, reasons):
            result = rr._registration_blocker_conflicts(shape)
            self.assertIsNotNone(result, shape)
            self.assertEqual(result.get("kind"), "declaration", shape)
            self.assertEqual(result.get("reason"), reason, shape)
            if reason in ("nonzero", "trailing"):
                self.assertIn(shape, result.get("lines", []), shape)

    def test_fix559_unwrapped_inline_zero_and_no_declaration(self):
        for text in ("本次复审 unresolved_blockers 为 0，可以放行",
                     "报告正文不含该结构化字段。"):
            result = rr._registration_blocker_conflicts(text)
            self.assertIsNotNone(result, text)
            self.assertEqual(result.get("reason"), "missing", text)

    def test_fix559_nonzero_after_key_is_refused_anywhere(self):
        for text in ("| 字段 | unresolved_blockers | 2 |",
                     "备注：unresolved_blockers=2",
                     "报告引用了「unresolved_blockers=2」这一句",
                     "> unresolved_blockers=2",
                     "备注：unresolved_blockers=01",
                     "备注：unresolved_blockers=０１"):
            result = rr._registration_blocker_conflicts(text)
            self.assertIsNotNone(result, text)
            self.assertEqual(result.get("reason"), "nonzero", text)
            self.assertIn(text, result.get("lines", []), text)
        for text in ("**unresolved_blockers**：01",
                     "- **unresolved_blockers**: 01"):
            result = rr._registration_blocker_conflicts(text)
            self.assertIsNotNone(result, text)
            self.assertEqual(result.get("kind"), "fields", text)
        # R8 CR0-04: the indented example and mid-line inline code are judged.
        result = rr._registration_blocker_conflicts(
            "    unresolved_blockers=2")
        self.assertEqual(result.get("reason"), "nonzero")
        result = rr._registration_blocker_conflicts(
            "报告说明 `unresolved_blockers=2` 是错的")
        self.assertEqual(result.get("reason"), "nonzero")

    def test_fix559_mentions_are_ignored_with_a_declaration(self):
        # Each mention passes only because the report declares a bare zero.
        for shape, reason in _MENTION_WITH_DECLARATION:
            alone = rr._registration_blocker_conflicts(shape)
            self.assertIsNotNone(alone, shape)
            self.assertEqual(alone.get("reason"), reason, shape)
            declared = rr._registration_blocker_conflicts(
                shape + "\n\nunresolved_blockers=0\n")
            self.assertIsNone(declared, shape)
        # A zero stated inline inside marks is a mention, not a declaration.
        wrapped_inline_zero = "报告确认 `unresolved_blockers 为 0`，无阻断"
        self.assertIsNotNone(
            rr._registration_blocker_conflicts(wrapped_inline_zero))
        self.assertIsNone(rr._registration_blocker_conflicts(
            wrapped_inline_zero + "\n\nunresolved_blockers=0\n"))
        # A zero declared inside marks is itself a declaration.
        for shape in ("`unresolved_blockers=0`", "**unresolved_blockers=0**"):
            self.assertIsNone(rr._registration_blocker_conflicts(shape), shape)

    def test_fix559_colon_forms_pair_with_equals(self):
        for colon, equals in _COLON_PAIRS:
            self.assertIsNone(rr._registration_blocker_conflicts(colon), colon)
            self.assertIsNone(rr._registration_blocker_conflicts(equals), equals)
        for colon, equals in _COLON_TAIL_PAIRS:
            expected_pass = "P3" in colon
            for text in (colon, equals):
                result = rr._registration_blocker_conflicts(text)
                if expected_pass:
                    self.assertIsNone(result, text)
                else:
                    self.assertIsNotNone(result, text)
        self.assertIsNotNone(rr._registration_blocker_conflicts(
            "unresolved_blockers: 0 P1×1"))
        self.assertIsNotNone(rr._registration_blocker_conflicts(
            "unresolved_blockers=0 P1×1"))
        self.assertIsNone(rr._registration_blocker_conflicts(
            "unresolved_blockers: 0 P3=8"))
        self.assertIsNone(rr._registration_blocker_conflicts(
            "unresolved_blockers=0 P3=8"))
        # An after-label colon declaration passes, like its equals pair.
        for text in ("备注：unresolved_blockers: 0",
                     "备注：unresolved_blockers：0",
                     "备注：unresolved_blockers=0"):
            self.assertIsNone(rr._registration_blocker_conflicts(text), text)

    def test_fix559_spaced_equals_readings(self):
        for token in ("unresolved_blockers= 0",
                      "unresolved_blockers =0",
                      "unresolved_blockers = 0"):
            facts = rd._parse_unresolved_blockers_fields([token])
            self.assertEqual(
                (facts["status"], facts["value"]), ("valid", 0), token)
            self.assertIsNone(
                rr._registration_blocker_conflicts(token), token)

    def test_fix559_r7_wrapped_zero_with_narrative_passes(self):
        text = ("unresolved_blockers=0\n"
                "`unresolved_blockers=0` 说明文字。\n")
        self.assertEqual(rr._conflicting_blocker_fields(text), [])
        self.assertIsNone(rr._registration_blocker_conflicts(text))

    def test_fix559_r7_pre_whitelist_wrapped_narrative_guard(self):
        text = ("unresolved_blockers=0\n"
                "`unresolved_blockers=0` 说明文字。\n")
        self.assertEqual(
            rr._conflicting_blocker_fields(text, pre_whitelist=True), [])

    def test_fix559_r7_wrapped_spaced_zero_passes(self):
        for token in ("`unresolved_blockers = 0`",
                      "**unresolved_blockers: 0**"):
            text = "unresolved_blockers=0\n" + token + "\n"
            self.assertEqual(rr._conflicting_blocker_fields(text), [], token)
            self.assertIsNone(
                rr._registration_blocker_conflicts(text), token)

    def test_fix559_r7_green_guards_still_reject(self):
        for token in ("unresolved_blockers=0 说明文字。",
                      "`unresolved_blockers=0 P1×1` 说明。"):
            text = "unresolved_blockers=0\n" + token + "\n"
            self.assertTrue(rr._conflicting_blocker_fields(text), token)
            self.assertIsNotNone(
                rr._registration_blocker_conflicts(text), token)

    def test_fix559_r7_key_only_bold_colon_still_passes(self):
        text = "unresolved_blockers=0\n- **unresolved_blockers**: 0\n"
        self.assertEqual(rr._conflicting_blocker_fields(text), [])
        self.assertIsNone(rr._registration_blocker_conflicts(text))
        result = rr._registration_blocker_conflicts(
            "- **unresolved_blockers**: 01\n")
        self.assertEqual((result or {}).get("kind"), "fields")

    _INVARIANT_REPORTS = (
        "unresolved_blockers=0\n",
        "unresolved_blockers=0\n- unresolved_blockers\n",
        "unresolved_blockers=0\n`unresolved_blockers`\n",
        "unresolved_blockers=0\n## unresolved_blockers\n",
        "unresolved_blockers=0\n报告提到 unresolved_blockers 这个键\n",
        "unresolved_blockers=0\n`unresolved_blockers=0` 说明文字。\n",
        "unresolved_blockers=0\n**unresolved_blockers: 0**\n",
        "unresolved_blockers=0\n- **unresolved_blockers**: 0\n",
        "unresolved_blockers=0\n```\nunresolved_blockers=2\n```\n",
        "**审查结论**: **APPROVED_WITH_NOTES**\n\nunresolved_blockers=0\n",
    ) + tuple(colon for colon, _equals in _COLON_PAIRS) + (
        "unresolved_blockers= 0\n",
        "unresolved_blockers =0\n",
        "unresolved_blockers = 0\n",
    ) + tuple(token + "\n" for token in _WHITELIST_ZERO) + (
        # R9 CR1-03: a key that is not a declaration does not break the
        # re-read when the report declares a bare zero elsewhere.
        "unresolved_blockers=0\nunresolved_blockers\n",
        "unresolved_blockers=0\n<!-- unresolved_blockers=2 -->\n",
        "unresolved_blockers=0\n| 字段 | unresolved_blockers 计数 | 0 |\n",
    )

    def test_fix559_registration_pass_implies_reread_pass(self):
        # R8 CR0-01 invariant: the re-read uses the same field extraction as
        # registration in whitelist mode, so every report registration passes
        # must also pass the pre-commit re-read.
        for text in self._INVARIANT_REPORTS:
            self.assertIsNone(
                rr._registration_blocker_conflicts(text), text)
            self.assertEqual(rr._conflicting_blocker_fields(text), [], text)

    def test_fix559_r8_second_key_after_closing_mark_is_not_truncated(self):
        text = ("unresolved_blockers=0\n"
                "`unresolved_blockers=0` 叙述 unresolved_blockers=2\n")
        self.assertTrue(rr._conflicting_blocker_fields(text))
        self.assertTrue(
            rr._conflicting_blocker_fields(text, pre_whitelist=True))

    def test_fix559_registration_matches_conflicting_fields_on_matrix(self):
        for sample in BlockedWhitelistConsistencyTests._SAMPLES:
            self.assertEqual(
                bool(rr._registration_blocker_conflicts(sample)),
                bool(rr._conflicting_blocker_fields(sample)), sample)

    def test_fix559_conflicting_fields_behavior_unchanged(self):
        self.assertEqual(
            rr._conflicting_blocker_fields("unresolved_blockers=0 P1×1"),
            ["unresolved_blockers=0 P1×1"])
        self.assertEqual(
            rr._conflicting_blocker_fields(
                "unresolved_blockers=0（P0=0，P1=0，P2=0）"), [])
        self.assertTrue(rr._conflicting_blocker_fields("unresolved_blockers=2"))
        self.assertTrue(rr._conflicting_blocker_fields(
            "| unresolved_blockers | 2 |"))
        self.assertEqual(
            rr._conflicting_blocker_fields("| unresolved_blockers=0 |"), [])
        self.assertEqual(
            rr._conflicting_blocker_fields(
                "| 字段 | unresolved_blockers | 0 |"), [])
        self.assertEqual(
            rr._conflicting_blocker_fields(
                "| unresolved_blockers=0 |", pre_whitelist=True), [])
        self.assertEqual(
            rr._conflicting_blocker_fields(
                "| 字段 | unresolved_blockers | 0 |", pre_whitelist=True), [])

    def test_fix559_counterexample_table_forms_are_refused_on_registration(self):
        # A §5 line 453: neither row is a key-first table row. The R0
        # function returns [] for both modes; the registration judgment
        # treats each as a declaration form and refuses it.
        for text in ("| unresolved_blockers=0 |",
                     "| 字段 | unresolved_blockers | 0 |"):
            self.assertEqual(rr._conflicting_blocker_fields(text), [], text)
            self.assertEqual(
                rr._conflicting_blocker_fields(text, pre_whitelist=True),
                [], text)
            self.assertIsNotNone(
                rr._registration_blocker_conflicts(text), text)


def _review_repository(root):
    """Minimal Git repo so the registration path can pin its snapshot."""
    root = Path(root)
    (root / ".governance").mkdir()
    hooks = root / ".fixture-hooks"
    hooks.mkdir()
    (root / ".gitignore").write_text(
        ".governance/\n.fixture-hooks/\nreport*.md\n", encoding="utf-8")
    (root / "subject.txt").write_text(
        "Reviewed fixture revision.\n", encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "core.hooksPath=" + str(hooks),
           "-c", "user.name=Review Fixture",
           "-c", "user.email=fixture@example.invalid",
           "-c", "commit.gpgsign=false"]
    for args in (("init", "--quiet"),
                 ("add", "subject.txt", ".gitignore"),
                 ("commit", "--quiet", "-m", "Create reviewed fixture revision")):
        subprocess.run([*git, *args], env=clean_git_env(),
                       check=True, capture_output=True)
    report = root / "report.md"
    report.write_text("**APPROVED_WITH_NOTES**\n", encoding="utf-8")
    return report


def _reread_record_round(date_line, report_body):
    """Resolve a historical receipt and re-read the report under its recorded date."""
    from review_identity import ReviewIdentities

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        gov = root / ".governance"
        gov.mkdir()
        body = "**审查结论**: **APPROVED_WITH_NOTES**\n\n" + report_body
        (gov / "report.md").write_bytes(body.encode("utf-8"))
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        lines = ["# Review Record (machine-written by review-record)",
                 "", "- task: ARCH-140", "- round: R0"]
        if date_line:
            lines.append("- date: " + date_line)
        lines += [
            "- reviewer: Code Reviewer",
            "- report: .governance/report.md",
            "- report_sha256: " + digest,
            "- snapshot_commit: " + "0" * 40,
            "", "**审查结论**: **APPROVED_WITH_NOTES**", "",
            "unresolved_blockers=0", "",
        ]
        filename, review_id = rr._record_names("ARCH-140", 0)
        (gov / filename).write_text("\n".join(lines), encoding="utf-8")
        payload = {
            "review_id": review_id, "task_id": "ARCH-140", "round": 0,
            "reviewer": "Code Reviewer",
            "report_path": ".governance/report.md",
            "report_sha256": digest, "commit": "0" * 40,
            "verdict": "APPROVED_WITH_NOTES",
        }
        # The formal row still carries its date when the machine file has lost its own.
        row, _ = rr._evidence_row(
            payload["task_id"], payload["round"], payload["verdict"], payload["reviewer"],
            payload["report_path"], filename, date_line or rd.BLOCKER_WHITELIST_EFFECTIVE_DATE.isoformat(),
            review_id=review_id, pins=rr._evidence_pins(digest, payload["commit"]))
        (gov / "evidence-log.md").write_text(row, encoding="utf-8")
        events = [{"kind": "review_recorded", "actor": "review_record", "payload": payload}]
        resolved = ReviewIdentities(root, events).resolve(review_id, task=payload["task_id"])
        return _record(root, review_id, resolved)


class BlockedWhitelistRegistrationMessageTests(unittest.TestCase):
    def test_fix559_refusal_names_offending_line_and_spelling(self):
        for shape, reason in (
                ("| 字段 | unresolved_blockers | 2 |", "nonzero"),
                ("备注：unresolved_blockers=0 P1×1", "trailing")):
            with self.subTest(shape=shape), \
                    tempfile.TemporaryDirectory() as td:
                report = _review_repository(Path(td))
                report.write_text(
                    "**APPROVED_WITH_NOTES**\n\n" + shape + "\n",
                    encoding="utf-8")
                summary = rr.write_review_record(
                    root=Path(td), task_id="FIX-559", round_n=0,
                    result="APPROVED_WITH_NOTES", report_path=str(report),
                    reviewer="Code Reviewer")
                self.assertEqual(
                    summary.get("code"), "conflict_report_vs_record", summary)
                message = summary.get("error", "")
                self.assertIn(shape, message)
                self.assertIn("Offending line", message)
                self.assertIn("whitelist spelling", message)
                self.assertEqual(
                    summary.get("conflict", {}).get("reason"), reason)
                self.assertTrue(summary.get("remedy"))

    def test_fix559_r8_remedy_per_reason_on_output_surface(self):
        cases = (
            ("missing", "**APPROVED_WITH_NOTES**\n", False,
             "mentioning the key in prose does not count as a declaration"),
            ("nonzero",
             "**APPROVED_WITH_NOTES**\n\n备注：unresolved_blockers=2\n", True,
             "when quoting an earlier round's count, drop the key or move "
             "the spelling into a fenced example"),
            ("trailing",
             "**APPROVED_WITH_NOTES**\n\n备注：unresolved_blockers=0 P1×1\n",
             True, "or wrap the mention in backticks"),
        )
        for reason, body, has_line, wording in cases:
            with self.subTest(reason=reason), \
                    tempfile.TemporaryDirectory() as td:
                report = _review_repository(Path(td))
                report.write_text(body, encoding="utf-8")
                summary = rr.write_review_record(
                    root=Path(td), task_id="FIX-559", round_n=0,
                    result="APPROVED_WITH_NOTES", report_path=str(report),
                    reviewer="Code Reviewer")
                self.assertEqual(
                    summary.get("code"), "conflict_report_vs_record", summary)
                self.assertEqual(
                    summary.get("conflict", {}).get("reason"), reason)
                self.assertEqual(
                    summary.get("remedy"),
                    rr._BLOCKER_DECLARATION_REMEDIES[reason])
                # R9 CR1-03: pin each sentence by a literal fragment, so a
                # wrong module constant cannot keep this test green.
                self.assertIn(wording, summary.get("remedy", ""), reason)
                message = summary.get("error", "")
                self.assertEqual(
                    "Offending line" in message, has_line, message)
                self.assertEqual(
                    "Offending line(s):" in message, has_line, message)


class BlockedWhitelistFrozenTokenTests(unittest.TestCase):
    _TOKENS = {
        "T01": "unresolved_blockers=0, P0=0/P1=0/P2=2/P3=2）",
        "T02": "unresolved_blockers=0, P0=0/P1=1/P2=0/P3=3）",
        "T03": "unresolved_blockers=0, P0=0/P1×1/P2×3/P3×5，共 9 发现）",
        "T04": "unresolved_blockers=0；P0=0/P1=0/P2=1/P3=2）",
        "T05": "unresolved_blockers=0）。",
        "T06": "unresolved_blockers=0;",
        "T07": "unresolved_blockers=0, **release_authorized=true**）",
        "T08": "unresolved_blockers=0, 0 BLOCKING/4 WARNING/7 SUGGESTION）",
        "T09": "unresolved_blockers=0, P0=0/P1=0/P2=1→R1 闭合/P3=3）",
        "T10": "unresolved_blockers=0, P0=0/P1=0/P2=0/P3=3——",
        "C01": ("unresolved_blockers=0\n"
                "`unresolved_blockers=0` P1 均已闭合"),
        "C02": "unresolved_blockers=0（仅计 P1）",
    }

    def test_fix559_frozen_flip_surface_tokens(self):
        strict_zero = {name for name, token in self._TOKENS.items()
                       if _is_zero(token)}
        expected_zero = {"T01", "T06", "T04"}
        self.assertEqual(strict_zero, expected_zero)
        self.assertTrue({"T02", "T03"} <= set(self._TOKENS) - strict_zero)
        for name, token in self._TOKENS.items():
            self.assertTrue(_is_zero(token, pre_whitelist=True), name)


class BlockedWhitelistTransitionTests(unittest.TestCase):
    def test_fix559_effective_date_boundary(self):
        effective = rd.BLOCKER_WHITELIST_EFFECTIVE_DATE
        before = effective - timedelta(days=1)
        self.assertTrue(rd._predates_blocker_whitelist(before.isoformat()))
        self.assertTrue(rd._predates_blocker_whitelist(before))
        for value in (effective.isoformat(), effective, "", "not-a-date",
                      None, 12345):
            self.assertFalse(rd._predates_blocker_whitelist(value), value)

    @staticmethod
    def _row(task, date):
        return (
            "| REVIEW-{0}-R0 | {0} | 旧轮证据 | 备注 | 事实依据：旧轮 | "
            "r.md; review-{0}.md | rv | {1} | — | APPROVED_WITH_NOTES |"
        ).format(task, date)

    def _sequence(self, task, token, date):
        plan = ["| **P1** | {0} | 旧任务 | — | 0.2.0 | closed | "
                "✅ 完成 (2026-08-01) |\n".format(task)]
        files = {"review-{0}.md".format(task):
                 _handwritten_file("APPROVED_WITH_NOTES",
                                   ["unresolved_blockers=0（仅计 P1）"
                                    if token else ""])}
        rows = (self._row(task, date),) if date else ()
        return _live_run(plan, files, evidence_rows=rows)

    def test_fix559_v5_judgment_follows_round_date(self):
        effective = rd.BLOCKER_WHITELIST_EFFECTIVE_DATE
        early = (effective - timedelta(days=1)).isoformat()
        r = self._sequence("ARCH-130", True, early)
        self.assertEqual(r["verdict"], "WARN", r["violations"])
        self.assertTrue([w for w in r["warnings"]
                         if w["rule"] == "V5" and w["task_id"] == "ARCH-130"])
        r = self._sequence("ARCH-131", True, effective.isoformat())
        self.assertIn("ARCH-131",
                      [v["task_id"] for v in r["violations"]
                       if v["rule"] == "V5"])
        r = self._sequence("ARCH-132", True, None)
        self.assertIn("ARCH-132",
                      [v["task_id"] for v in r["violations"]
                       if v["rule"] == "V5"])

    def test_fix559_file_channel_stays_strict(self):
        text = _handwritten_file("APPROVED_WITH_NOTES",
                                 ["unresolved_blockers=0（仅计 P1）"])
        facts = rd._parse_unresolved_blockers_fields(text.splitlines())
        self.assertEqual(facts["status"], "invalid")
        self.assertFalse(rd._blocker_evidence_provably_zero(facts))

    _C01 = "unresolved_blockers=0\n`unresolved_blockers=0` P1 均已闭合\n"
    _C02 = "unresolved_blockers=0（仅计 P1）\n"

    def test_fix559_reread_judges_by_record_date(self):
        # R7: the wrapped zero in C01 ends at its closing mark, so the
        # narrative after it is not a tail — both modes accept it now.
        self.assertEqual(
            rr._conflicting_blocker_fields(self._C01, pre_whitelist=True), [])
        self.assertEqual(rr._conflicting_blocker_fields(self._C01), [])
        self.assertEqual(
            rr._conflicting_blocker_fields(self._C02, pre_whitelist=True), [])
        self.assertTrue(rr._conflicting_blocker_fields(self._C02))

        def run(date_line):
            return _reread_record_round(
                date_line, "unresolved_blockers=0（仅计 P1）\n")

        early = (rd.BLOCKER_WHITELIST_EFFECTIVE_DATE
                 - timedelta(days=1)).isoformat()
        origin, _, _ = run(early)
        self.assertEqual(origin["conclusion"], "APPROVED_WITH_NOTES")
        effective = rd.BLOCKER_WHITELIST_EFFECTIVE_DATE
        for day in (effective, effective + timedelta(days=1)):
            with self.subTest(day=day), self.assertRaisesRegex(
                    ValueError, "report contradicts its recorded verdict"):
                run(day.isoformat())
        with self.assertRaisesRegex(ValueError, "missing or ambiguous date"):
            run(None)

    _R9_WINDOW_REPORTS = (
        # CR1-01 family 1: a line that is only the key, plus a bare zero.
        "unresolved_blockers=0\n- unresolved_blockers\n",
        # CR1-01 family 2: a bare zero, plus a wrapped zero whose narrative
        # after the closing mark quotes a P1 count.
        "unresolved_blockers=0\n"
        "`unresolved_blockers=0`（上一轮的 P1=1 已在 R2 关闭）\n",
    )

    def test_fix559_r9_window_reread_falls_back_to_whitelist(self):
        # R9 CR1-01: a record registered between the merge and the effective
        # date is dated pre-whitelist but was judged by the whitelist at
        # registration. The old reading conflicts; the whitelist reading
        # decides — the re-read must pass for both families.
        early = (rd.BLOCKER_WHITELIST_EFFECTIVE_DATE
                 - timedelta(days=1)).isoformat()
        for body in self._R9_WINDOW_REPORTS:
            self.assertTrue(
                rr._conflicting_blocker_fields(body, pre_whitelist=True), body)
            self.assertEqual(rr._conflicting_blocker_fields(body), [], body)
            _reread_record_round(early, body)  # must not raise
        # Bare-zero control: both readings pass.
        _reread_record_round(early, "unresolved_blockers=0\n")
        # A genuine nonzero still raises on the same date.
        with self.assertRaisesRegex(
                ValueError, "report contradicts its recorded verdict"):
            _reread_record_round(early, "unresolved_blockers=2\n")


class BlockedWhitelistWordingTests(unittest.TestCase):
    def test_fix559_wordings_share_one_judgment(self):
        import re

        phrase = "为 0，或带注解但可证明为零"

        def references(name):
            return (_SKILL / "references" / name).read_text(encoding="utf-8")

        def passage(text, start, stop):
            # Locate the rule by its responsibility before inspecting its wording.
            matches = list(re.finditer(start + r".*?(?=" + stop + r"|\Z)", text, re.M | re.S))
            self.assertEqual(len(matches), 1, f"Expected one rule matching {start}")
            return matches[0].group()

        heading = r"^[ \t]*#{1,3}[ \t]"
        mapping = passage(references("loop-role-mapping.md"), r"^[ \t]*## 裁决与复审", heading)
        approved = passage(mapping, r"^[ \t]*- `APPROVED` 表示", r"^[ \t]*(?:- |$)")
        self.assertIn("APPROVED_WITH_NOTES", approved)
        self.assertIn("unresolved_blockers=0", approved, "裁决与复审 / APPROVED_WITH_NOTES")

        protocol = passage(references("behavior-protocol.md"), r"^[ \t]*### M7\.4\b", heading)
        review = passage(protocol, r"^[ \t]*4\.5 \*\*审查触达检查", r"^[ \t]*4\.(?:5[a-z]|6)\b")
        states = passage(review, r"^[ \t]*审查状态 MUST 同步更新到", r"^[ \t]*(?:IF |$)")
        machine = passage(protocol, r"^[ \t]*4\.6 \*\*Review 闭环状态机", r"^[ \t]*5\. \*\*Commit")
        details = passage(references("behavior-contract-details.md"), r"^[ \t]*### C1[ \t]*$", heading)
        recheck = passage(details, r"^[ \t]*1\. \*\*复审必达", r"^[ \t]*$")
        communication = passage(references("agent-communication-protocol.md"),
                                r"^[ \t]*## Review 结论的 Coordinator 处理流程", heading)
        output = passage(communication, r"^[ \t]*每个 Reviewer 的 Output", r"^[ \t]*(?:\||$)")

        actions = passage(communication, r"^[ \t]*\|[ \t]*Reviewer 结论[ \t]*\|", r"^[ \t]*$")
        terminal = passage(recheck, r"(?<=[；;])[ \t\n]*APPROVED 或带", "[；;。]")
        self.assertIn("唯一通过终态", terminal, "细则 C1 / 通过分句")

        rules = {
            "mapping / 通过条件": approved,
            "M7.4 4.5 / 审查之前": passage(review, r"^[ \t]*\*\*产品代码任务执行完成后", "。"),
            "M7.4 4.5 / 审查通过后": passage(review, r"^[ \t]*只有审查结论为", "。"),
            "M7.4 4.5 / 已审查": passage(states, r"^[ \t]*- 审查 APPROVED，或带", r"^[ \t]*(?:- |$)"),
            "细则 C1 / 唯一通过终态": terminal,
            "Reviewer 输出 / 备注通过条件": passage(output, r"`APPROVED_WITH_NOTES` 必须保留具体备注", "[；;。]"),
            "Reviewer 结论表 / 动作": passage(actions, r"^[ \t]*\|[ \t]*APPROVED_WITH_NOTES[ \t]*\|", r"\||$"),
        }

        # S5 precedes S14. G8 owns the existence of the new definition after S14.
        definition = r"^[ \t]*\*\*可证明为零\*\*："
        if re.search(definition, machine, re.M):
            c4 = passage(machine, r"^[ \t]*\(C4\)[ \t]", r"^[ \t]*\(C5\)[ \t]")
            rule = passage(c4, definition, r"^[ \t]*(?:\*\*|$)")
            # Bind the verdict, field and allowed zero to the opening affirmative clause.
            claim = re.sub(definition, "", rule, count=1, flags=re.M)
            claim = "".join(claim.replace("`", "").split()).replace(",", "，")
            with self.subTest(rule="M7.4 4.6 / C4 可证明为零"):
                self.assertRegex(
                    claim, r"^APPROVED_WITH_NOTES的通过条件(?:是|为)?[：:]?"
                    r"unresolved_blockers(?:字段|的值)?[，：:]?"
                    + re.escape("".join(phrase.split())),
                )

        for label, rule in rules.items():
            with self.subTest(rule=label):
                # Markdown source may wrap a sentence across lines.
                self.assertIn("".join(phrase.split()), "".join(rule.split()), label)


if __name__ == "__main__":
    unittest.main()
