"""REL-108 S22 / FIX-476 — reviewer identity has one source on both sides.

The write side resolves a free-text ``--reviewer`` value to a formal role
when binding a gate (``loop_engine.reviewer_gates``).  The read side
(review coverage) must apply the SAME normalization to the author cell,
otherwise the role short names the Coordinator actually writes
(``code-reviewer``, ``design-reviewer-G3`` ...) never count as coverage.
The samples below are the author values observed in the two repos'
machine-written REVIEW rows; unknown short names (``devops``,
``Architect`` ...) keep their old ignored reading.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_INFRA_DIR = Path(__file__).resolve().parents[1]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import verify_workflow as vw

from checks import review_domain as rd
import loop_engine


def _review_row(review_id, task_id, author, description="APPROVED", notes="APPROVED"):
    """Machine REVIEW row in the two repos' column layout (author at cell 7)."""
    return (
        f"| {review_id} | {task_id} | 维护 | 代码审查 | {description} | "
        f"transcript | {author} | 2026-06-01 | G11 | {notes} |"
    )


def _plan(rows):
    return "\n".join([
        "### 优先级一览",
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ] + rows + [""])


class WriteSideResolutionTests(unittest.TestCase):
    """The write side keeps its public behavior and return shape."""

    def test_registered_short_names_keep_their_gates(self):
        self.assertEqual(loop_engine.reviewer_gates("design-reviewer"), ["G3", "G4", "G5"])
        self.assertEqual(loop_engine.reviewer_gates("Design Reviewer"), ["G3", "G4", "G5"])
        self.assertEqual(loop_engine.reviewer_gates("design-reviewer-G3"), ["G3", "G4", "G5"])
        self.assertEqual(loop_engine.reviewer_gates("code-reviewer"), ["G6"])
        self.assertEqual(loop_engine.reviewer_gates("requirement-reviewer"), ["G1", "G2"])

    def test_unregistered_names_keep_resolving_to_none(self):
        for reviewer in ("devops", "Architect", "independent-code-review",
                         "Independent client acceptance", "governance-store"):
            with self.subTest(reviewer=reviewer):
                self.assertIsNone(loop_engine.reviewer_gates(reviewer))

    def test_write_side_delegates_to_the_shared_resolver(self):
        calls = []

        def fake(text, roles):
            calls.append((text, tuple(roles)))
            return "code reviewer"

        with patch.object(loop_engine, "resolve_reviewer_role", side_effect=fake):
            allowed = loop_engine.reviewer_gates("anything")
        self.assertEqual(allowed, ["G6"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "anything")
        self.assertIn("code reviewer", calls[0][1])


class SharedResolverIdentityTests(unittest.TestCase):
    """Both sides call the one pure function; neither keeps a private copy."""

    def test_read_side_delegates_to_the_shared_resolver(self):
        calls = []

        def fake(text, roles):
            calls.append((text, tuple(roles)))
            return "design reviewer" if text == "unregistered label" else None

        with patch.object(loop_engine, "resolve_reviewer_role", side_effect=fake):
            reason = rd._review_entry_skip_reason("unregistered label", "", "", "")
        self.assertEqual(reason, "")
        self.assertEqual([call[0] for call in calls], ["unregistered label"])

    def test_shared_resolver_matches_the_write_side_rule(self):
        roles = tuple(loop_engine.load_loop_registry()[0]["reviewer_gates"])
        self.assertEqual(loop_engine.resolve_reviewer_role("design-reviewer-G3", roles), "design reviewer")
        self.assertEqual(loop_engine.resolve_reviewer_role("Design Reviewer", roles), "design reviewer")
        self.assertIsNone(loop_engine.resolve_reviewer_role("devops", roles))
        self.assertIsNone(loop_engine.resolve_reviewer_role("independent-code-review", roles))


class ReadSideAuthorTests(unittest.TestCase):
    """Red→green: the author cell now uses the write-side rule."""

    def test_role_short_names_count_as_independent_review(self):
        for author in ("design-reviewer", "code-reviewer",
                       "requirement-reviewer", "design-reviewer-G3"):
            with self.subTest(author=author):
                self.assertEqual(
                    rd._review_entry_skip_reason(author, "APPROVED", "transcript"), "")

    def test_display_name_that_counted_before_still_counts(self):
        self.assertEqual(
            rd._review_entry_skip_reason("Design Reviewer", "APPROVED", "transcript"), "")

    def test_unregistered_short_names_stay_ignored(self):
        for author in ("devops", "Architect", "independent-code-review",
                       "Independent client acceptance"):
            with self.subTest(author=author):
                self.assertEqual(
                    rd._review_entry_skip_reason(author, "APPROVED", "transcript"),
                    "review evidence lacks independent reviewer marker")

    def test_degraded_rows_stay_ignored_even_with_a_role_short_name(self):
        reason = rd._review_entry_skip_reason(
            "code-reviewer", "不构成独立审查，不得计入审查通过，不得解锁", "transcript")
        self.assertIn("degraded", reason)

    def test_self_review_rows_stay_ignored(self):
        for author in ("Coordinator", "Developer", "Governance Developer"):
            with self.subTest(author=author):
                reason = rd._review_entry_skip_reason(author, "APPROVED", "transcript")
                self.assertIn("self-review", reason)

    def test_bare_short_names_stay_unknown_on_both_sides(self):
        """E42: names without the reviewer word are unknown to both sides."""
        for author in ("code", "release", "design", "architecture-review",
                       "independent-code-review", "governance-store"):
            with self.subTest(author=author):
                self.assertIsNone(loop_engine.reviewer_gates(author))
                self.assertEqual(
                    rd._review_entry_skip_reason(author, "APPROVED", "transcript"),
                    "review evidence lacks independent reviewer marker")


class CoverageScanTests(unittest.TestCase):
    """Hot rows and cold rows go through the same rules inside one scan."""

    def _write(self, root, lines):
        gov = root / ".governance"
        gov.mkdir(parents=True, exist_ok=True)
        evidence = gov / "evidence-log.md"
        evidence.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return evidence

    def test_scan_counts_short_names_and_ignores_unknown_ones(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            evidence = self._write(root, [
                _review_row("REVIEW-AAA-001-R0", "AAA-001", "design-reviewer"),
                _review_row("REVIEW-AAA-002-R0", "AAA-002", "code-reviewer"),
                _review_row("REVIEW-AAA-003-R0", "AAA-003", "devops"),
                _review_row("REVIEW-AAA-004-R0", "AAA-004", "Architect"),
            ])
            covered, ignored = rd._parse_review_coverage_details(
                evidence_path=evidence, review_dir=root / "none")
        self.assertEqual(sorted(covered), ["AAA-001", "AAA-002"])
        self.assertEqual(sorted(item["source"] for item in ignored),
                         ["REVIEW-AAA-003-R0", "REVIEW-AAA-004-R0"])
        for item in ignored:
            self.assertEqual(item["reason"], "review evidence lacks independent reviewer marker")

    def test_cold_rows_use_the_same_author_rule(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            evidence = self._write(root, [
                _review_row("REVIEW-AAA-005-R0", "AAA-005", "devops"),
            ])
            covered, ignored = rd._parse_review_coverage_details(
                evidence_path=evidence, review_dir=root / "none",
                cold_rows=[_review_row("REVIEW-AAA-006-R0", "AAA-006", "requirement-reviewer")])
        self.assertEqual(sorted(covered), ["AAA-006"])
        self.assertEqual([item["source"] for item in ignored], ["REVIEW-AAA-005-R0"])

    def test_registry_roles_load_once_per_scan(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            evidence = self._write(root, [
                _review_row("REVIEW-AAA-007-R0", "AAA-007", "design-reviewer"),
                _review_row("REVIEW-AAA-008-R0", "AAA-008", "code-reviewer"),
                _review_row("REVIEW-AAA-009-R0", "AAA-009", "devops"),
            ])
            with patch.object(rd._sources, "reviewer_roles",
                              wraps=rd._sources.reviewer_roles) as spy:
                rd._parse_review_coverage_details(
                    evidence_path=evidence, review_dir=root / "none")
        self.assertEqual(spy.call_count, 1)


class CheckAgentTeamReviewTests(unittest.TestCase):
    """Check 19 now credits a short-name review row end to end."""

    def test_completed_product_task_counts_short_name_review(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gov = root / ".governance"
            gov.mkdir(parents=True, exist_ok=True)
            plan = gov / "plan-tracker.md"
            plan.write_text(_plan([
                "| **P1** | FIX-951 | item | — | 9.8.7 | tests | ✅ 已完成 |",
                "| **P1** | FIX-952 | item | — | 9.8.7 | tests | ✅ 已完成 |",
            ]), encoding="utf-8")
            evidence = gov / "evidence-log.md"
            cutoff = rd.S26_RELEASE_UTC_DATE
            evidence_day = cutoff.isoformat() if cutoff else "2026-06-01"
            evidence.write_text("\n".join([
                f"| EVD-951 | FIX-951 | 开发 | 实现 | product work | skills/foo.py | Developer | {evidence_day} | G4 | PASS |",
                f"| EVD-952 | FIX-952 | 开发 | 实现 | product work | skills/bar.py | Developer | {evidence_day} | G4 | PASS |",
                _review_row("REVIEW-FIX-951-R0", "FIX-951", "code-reviewer"),
                _review_row("REVIEW-FIX-952-R0", "FIX-952", "devops"),
            ]) + "\n", encoding="utf-8")
            with patch.object(vw, "EVIDENCE_PATH", evidence), \
                    patch.object(vw, "SAMPLE_PATH", plan), \
                    patch.object(vw, "GOVERNANCE_DIR", gov), \
                    patch.object(vw, "HOST_PROJECT_ROOT", root):
                result = rd.check_agent_team_review()
        self.assertEqual(result["total_tasks"], 2)
        self.assertEqual(result["reviewed"], 1)
        self.assertEqual(result["review_gap_tasks"], ["FIX-952"])
        self.assertFalse(result["pass"])
        self.assertEqual([item["source"] for item in result["ignored_review_entries"]],
                         ["REVIEW-FIX-952-R0"])


if __name__ == "__main__":
    unittest.main()
