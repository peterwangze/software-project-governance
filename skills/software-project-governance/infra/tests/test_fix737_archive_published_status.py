"""FIX-737: decorated published roadmap status and release-date resolution.

Covers the archive.py changes:
  - ``_is_published_roadmap_status``: exact 「已发布」 and decorated rows
    starting with 「已发布」 count as published; non-published states
    (规划中 / 未发布 / 已撤回 / 发布事故) never match (fail-closed).
  - ``_roadmap_release_date``: prefers the date cell; falls back to the
    ISO date embedded in the decorated status; returns None when neither
    carries a valid ISO date (fail-closed).
  - ``_window_end_release_date``: resolves the window-end version from
    decorated published rows via ``_roadmap_release_date``.
  - ``analyze_auto_archive_candidates``: counts decorated published rows
    and resolves the version_end date via ``_roadmap_release_date``.
  - Regression: exact 「已发布」 behavior is unchanged.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -p test_fix737_archive_published_status.py -v
or:
    python -m pytest skills/software-project-governance/infra/tests/test_fix737_archive_published_status.py -v
"""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import archive  # noqa: E402


_ROADMAP_HEADER = [
    "### 版本路线图",
    "",
    "| 版本 | 状态 | 预计日期 | 核心范围 | 包含 Tier/Layer | 关键交付物 |",
    "|------|------|---------|---------|---------------|-----------|",
]


def _roadmap_content(rows):
    """Build a plan-tracker roadmap table from (version, status, date) rows."""
    lines = ["# 当前项目样例", ""] + _ROADMAP_HEADER
    for version, status, date_cell in rows:
        lines.append(
            f"| {version} | {status} | {date_cell} | 范围 | - | 交付 |"
        )
    lines.append("")
    return "\n".join(lines)


def _entry(status="已发布", date_cell="", version="1.0.0"):
    return {"version": version, "status": status, "date": date_cell}


class PublishedRoadmapStatusTests(unittest.TestCase):
    """``_is_published_roadmap_status`` exact/decorated/negative matching."""

    def test_exact_published_status_matches(self):
        self.assertTrue(archive._is_published_roadmap_status("已发布"))

    def test_decorated_published_status_matches(self):
        for status in (
            "已发布（缺陷补丁，2026-12-28，DEC-668）",
            "已发布（2026-12-13）",
            " 已发布（DEC-566 授权） ",
        ):
            with self.subTest(status=status):
                self.assertTrue(archive._is_published_roadmap_status(status))

    def test_non_published_statuses_never_match(self):
        for status in ("规划中", "未发布", "已撤回", "发布事故", "进行中", "", None):
            with self.subTest(status=status):
                self.assertFalse(archive._is_published_roadmap_status(status))


class RoadmapReleaseDateTests(unittest.TestCase):
    """``_roadmap_release_date`` date preference and fail-closed fallback."""

    def test_date_cell_preferred_over_status_annotation(self):
        entry = _entry(
            status="已发布（缺陷补丁，2026-12-13，DEC-566 授权）",
            date_cell="2026-12-28",
        )
        self.assertEqual(archive._roadmap_release_date(entry), date(2026, 12, 28))

    def test_decorated_status_date_used_when_date_cell_pending(self):
        entry = _entry(
            status="已发布（缺陷补丁，2026-12-13，DEC-566 授权）",
            date_cell="待定",
        )
        self.assertEqual(archive._roadmap_release_date(entry), date(2026, 12, 13))

    def test_status_date_fallback_when_date_cell_missing(self):
        entry = _entry(status="已发布（2026-12-13）", date_cell="")
        self.assertEqual(archive._roadmap_release_date(entry), date(2026, 12, 13))

    def test_invalid_or_missing_dates_return_none(self):
        cases = [
            _entry(status="已发布", date_cell=""),
            _entry(status="已发布", date_cell="待定"),
            _entry(status="已发布（缺陷补丁，待定）", date_cell="待定"),
            _entry(status="已发布（2026-12-99）", date_cell="2026-13-45"),
            _entry(status="已发布（缺陷补丁，无日期）", date_cell="TBD"),
        ]
        for entry in cases:
            with self.subTest(entry=entry):
                self.assertIsNone(archive._roadmap_release_date(entry))


class WindowEndReleaseDateTests(unittest.TestCase):
    """``_window_end_release_date`` resolves decorated published rows."""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.tracker = Path(self.tempdir.name) / "plan-tracker.md"

    def _resolve(self, rows, version_end="0.12.0"):
        self.tracker.write_text(_roadmap_content(rows), encoding="utf-8")
        with patch.object(archive, "_plan_tracker", return_value=self.tracker):
            return archive._window_end_release_date(version_end)

    def test_decorated_published_row_resolves_status_date(self):
        result = self._resolve([
            ("0.12.0", "已发布（缺陷补丁，2026-12-13，DEC-566 授权）", "待定"),
        ])
        self.assertEqual(result, date(2026, 12, 13))

    def test_decorated_published_row_prefers_date_cell(self):
        result = self._resolve([
            ("0.12.0", "已发布（缺陷补丁，2026-12-13，DEC-566 授权）", "2026-12-28"),
        ])
        self.assertEqual(result, date(2026, 12, 28))

    def test_exact_published_row_regression(self):
        result = self._resolve([
            ("0.12.0", "已发布", "2026-11-30"),
        ])
        self.assertEqual(result, date(2026, 11, 30))

    def test_non_published_rows_never_resolve_even_with_iso_dates(self):
        for status in (
            "未发布（2026-12-13）",
            "规划中（2026-12-13）",
            "已撤回（2026-12-13）",
            "发布事故（2026-12-13）",
        ):
            with self.subTest(status=status):
                result = self._resolve([
                    ("0.12.0", status, "2026-12-13"),
                ])
                self.assertIsNone(result)

    def test_decorated_published_row_without_valid_date_returns_none(self):
        result = self._resolve([
            ("0.12.0", "已发布（缺陷补丁，待定）", "待定"),
        ])
        self.assertIsNone(result)

    def test_missing_plan_tracker_returns_none(self):
        missing = Path(self.tempdir.name) / "missing-plan-tracker.md"
        with patch.object(archive, "_plan_tracker", return_value=missing):
            self.assertIsNone(archive._window_end_release_date("0.12.0"))


class AnalyzeAutoArchiveDecoratedStatusTests(unittest.TestCase):
    """``analyze_auto_archive_candidates`` published counting + date window."""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)

    def _analyze(self, rows, tasks_archived=1):
        (self.gov / "plan-tracker.md").write_text(
            _roadmap_content(rows), encoding="utf-8"
        )
        pre_check = {
            "tasks_archived": tasks_archived,
            "evidence_archived": 0,
            "decisions_archived": 0,
            "risks_archived": 0,
            "row_families_archived": {},
            "decision_migration_deferred": None,
        }
        with patch.object(archive, "ROOT", self.root), \
                patch.object(archive, "PLUGIN_ROOT", self.root), \
                patch.object(archive, "migrate_by_version",
                             return_value=pre_check):
            return archive.analyze_auto_archive_candidates()

    def test_counts_decorated_rows_and_resolves_version_end_date(self):
        rows = [
            ("0.10.0", "已发布", "2020-01-10"),
            ("0.11.0", "已发布（缺陷补丁，2020-02-20，DEC-668）", "待定"),
            ("0.12.0", "已发布（2026-12-28，DEC-669）", "待定"),
            ("0.13.0", "规划中", "待定"),
        ]
        result = self._analyze(rows)

        self.assertTrue(result["success"])
        self.assertEqual(result["published_count"], 3)
        self.assertEqual(result["versions_range"], ("0.10.0", "0.11.0"))
        self.assertEqual(result["versions_archived"], ["0.10.0", "0.11.0"])
        # version_end (0.11.0) date comes from the decorated status date
        # (2020-02-20), which is older than the 90-day fallback window.
        self.assertIn("fallback_90d", result["triggers"])
        self.assertTrue(result["should_archive"])

    def test_exact_published_rows_regression(self):
        rows = [
            ("0.10.0", "已发布", "2020-01-10"),
            ("0.11.0", "已发布", "2020-02-20"),
            ("0.12.0", "已发布", "2020-03-01"),
        ]
        result = self._analyze(rows)

        self.assertEqual(result["published_count"], 3)
        self.assertEqual(result["versions_range"], ("0.10.0", "0.11.0"))
        self.assertEqual(result["versions_archived"], ["0.10.0", "0.11.0"])
        self.assertIn("fallback_90d", result["triggers"])
        self.assertTrue(result["should_archive"])

    def test_non_published_states_are_not_counted(self):
        rows = [
            ("0.10.0", "已发布", "2020-01-10"),
            ("0.11.0", "未发布（2020-02-20，DEC-1）", "2020-02-20"),
            ("0.12.0", "已发布", "2020-03-01"),
            ("0.13.0", "已撤回", "2020-04-01"),
            ("0.14.0", "发布事故", "2020-05-01"),
            ("0.15.0", "规划中", "2020-06-01"),
        ]
        result = self._analyze(rows)

        self.assertEqual(result["published_count"], 2)
        self.assertEqual(result["versions_range"], ("0.10.0", "0.10.0"))
        self.assertEqual(result["versions_archived"], ["0.10.0"])

    def test_unresolvable_version_end_date_does_not_fire_fallback(self):
        rows = [
            ("0.10.0", "已发布", "2020-01-10"),
            ("0.11.0", "已发布（缺陷补丁，待定）", "待定"),
            ("0.12.0", "已发布", "2020-03-01"),
        ]
        result = self._analyze(rows)

        self.assertEqual(result["published_count"], 3)
        self.assertEqual(result["versions_range"], ("0.10.0", "0.11.0"))
        # Fail-closed: no date cell date and no status ISO date for 0.11.0.
        self.assertNotIn("fallback_90d", result["triggers"])
        self.assertFalse(result["should_archive"])
        self.assertTrue(result["skipped"])


if __name__ == "__main__":
    unittest.main()
