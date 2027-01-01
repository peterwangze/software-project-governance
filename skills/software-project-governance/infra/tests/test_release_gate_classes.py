"""FIX-709 G1 — release gate class registry and scope object.

The registry (design 1.1/1.2) is the ONE place that says which class every
one of the 76 governance checks and every release-readiness face belongs to;
the scope object (design 2.1) applies it to a release-gate run.  These tests
pin the registry against the live ``registry._SEGMENT_LOADERS`` table and the
faces actually written into ``check_release_readiness``'s ``details`` — a new
check or face that is not classified fails the suite (fail-closed, the
``class_of_*`` lookups also raise ``KeyError``).
"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import registry  # noqa: E402
import release_gate_classes  # noqa: E402
import release_scope  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402

_ACTIVE_VERSION = read_active_version() or "0.0.0"

# Design 1.1: A 27 / B 24 / C 22 (+ D2 Check 44 in C = 23), 28l classified A by design 1.3.
# FEAT-152 / D6 (design §7.5): Check 44 flipped WARN -> FAIL and moved C -> B (A 27 / B 25 / C 22).
# FEAT-148 / D11a: Check 45 (external evidence body existence & fingerprint) added to B
# (A 27 / B 26 / C 22).
# P11 (FEAT-154 / D8, 0.105.0): Check 46 (closeout consistency) added to C
# deliberately — it blocks closeout (daily check-governance) but NOT release
# sign-off (class C is zeroed under an active release scope): A 27 / B 26 / C 23.
EXPECTED_A = frozenset({
    "10", "11", "12", "18", "18b", "18h", "24", "28", "28b", "28c", "28d",
    "28e", "28f", "28g", "28h", "28i", "28j", "28k", "28l", "28n", "28o",
    "28u", "28v", "28w", "30b", "33", "37",
})
EXPECTED_B = frozenset({
    "1", "3", "4", "5", "13", "14", "16", "17", "18c", "18d", "18e", "18f",
    "18g", "18i", "19", "20", "21", "22", "25", "30", "30c", "32", "34", "36",
    "44", "45",
})
EXPECTED_C = frozenset({
    "2", "2b", "6", "7", "8", "9", "15", "23", "26", "27", "28p", "28q",
    "28r", "28s", "28t", "29", "35", "38", "39", "41", "42", "43", "46",
})


def _details_keys_written(*module_names):
    """Collect the ``details["<key>"] = ...`` / ``details.setdefault`` keys.

    Reads the shipped aggregation sources directly (no second
    implementation): every release-readiness face is written into the one
    ``details`` mapping composed by ``check_release_readiness`` and the
    ``release_readiness`` gate helpers.
    """
    keys = set()
    for name in module_names:
        tree = ast.parse((INFRA / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                    and node.value.id == "details" and isinstance(node.slice, ast.Constant)
                    and isinstance(node.slice.value, str)):
                keys.add(node.slice.value)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setdefault"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "details"
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                keys.add(node.args[0].value)
            # The early "already published, replay hint" return builds the
            # whole return value as a dict literal; its face lives under the
            # literal's "details" key.
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (isinstance(key, ast.Constant) and key.value == "details"
                            and isinstance(value, ast.Dict)):
                        keys.update(
                            item.value for item in value.keys
                            if isinstance(item, ast.Constant)
                            and isinstance(item.value, str))
    return keys


class SectionFinaliseIdTests(unittest.TestCase):
    """Review note 1: every section passes its OWN id to ``finalise``."""

    SECTION_MODULES = (
        "health_governance_sections", "health_delivery_sections",
        "health_review_sections", "health_product_sections",
    )

    def test_section_finalise_ids_match_the_section_number(self):
        import re

        seen = set()
        for module_name in self.SECTION_MODULES:
            tree = ast.parse((INFRA / f"{module_name}.py").read_text(encoding="utf-8"))
            for node in tree.body:
                if not (isinstance(node, ast.FunctionDef)
                        and re.match(r"section_([0-9]+[a-z]?)_", node.name)):
                    continue
                check_id = re.match(r"section_([0-9]+[a-z]?)_", node.name).group(1)
                returns = [item for item in ast.walk(node)
                           if isinstance(item, ast.Return)]
                self.assertTrue(returns, f"{node.name}: no return to finalise")
                for returned in returns:
                    value = returned.value
                    self.assertIsInstance(
                        value, ast.Call,
                        f"{node.name}: return is not release_scope.finalise")
                    self.assertEqual(ast.unparse(value.func), "release_scope.finalise")
                    self.assertEqual(len(value.args), 2)
                    self.assertIsInstance(value.args[0], ast.Constant)
                    self.assertEqual(
                        value.args[0].value, check_id,
                        f"{node.name}: finalise id {value.args[0].value!r} "
                        f"!= section id {check_id!r}")
                seen.add(check_id)
        # P11 (FEAT-154 / D8): Check 46 (section_46_closeout_consistency)
        # added; 75 -> 76 sections.
        self.assertEqual(len(seen), 76)


class CheckClassRegistryTests(unittest.TestCase):
    def test_check_classes_cover_every_registry_segment(self):
        segment_ids = {segment for segment, _ in registry._SEGMENT_LOADERS}
        self.assertEqual(len(segment_ids), 76)
        self.assertEqual(set(release_gate_classes.CHECK_CLASSES), segment_ids)

    def test_class_counts_match_the_design(self):
        classes = release_gate_classes.CHECK_CLASSES
        self.assertEqual({value for value in classes.values()}, {"A", "B", "C"})
        by_class = {}
        for check_id, value in classes.items():
            by_class.setdefault(value, set()).add(check_id)
        self.assertEqual(by_class["A"], set(EXPECTED_A))
        self.assertEqual(by_class["B"], set(EXPECTED_B))
        self.assertEqual(by_class["C"], set(EXPECTED_C))
        self.assertEqual(
            (len(by_class["A"]), len(by_class["B"]), len(by_class["C"])),
            (27, 26, 23),
        )

    def test_class_of_check_returns_the_registered_class_and_fails_closed(self):
        self.assertEqual(release_gate_classes.class_of_check("11"), "A")
        self.assertEqual(release_gate_classes.class_of_check("25"), "B")
        self.assertEqual(release_gate_classes.class_of_check("9"), "C")
        with self.assertRaises(KeyError):
            release_gate_classes.class_of_check("999")
        with self.assertRaises(KeyError):
            release_gate_classes.class_of_check("")

    def test_face_classes_are_registered_details_and_fail_closed(self):
        faces = release_gate_classes.FACE_CLASSES
        written = _details_keys_written("release_check_bindings", "release_readiness")
        # Bidirectional (review note 2): every judged details key is
        # registered and every registered key is actually written.  The two
        # disclosure keys are not judged faces (design 6.7) and are excluded
        # from both sides.
        self.assertIn("governance_exceptions", written)
        self.assertIn("release_warnings", written)
        judged = written - {"governance_exceptions", "release_warnings"}
        self.assertEqual(set(faces), judged)
        self.assertLessEqual({value for value in faces.values()}, {"A", "B", "C"})
        # Design 6.1: the faces are A or C; there is no B face.
        self.assertEqual({value for value in faces.values()}, {"A", "C"})
        self.assertEqual(release_gate_classes.class_of_face("archive_integrity"), "C")
        self.assertEqual(release_gate_classes.class_of_face("decision_projection"), "C")
        self.assertEqual(release_gate_classes.class_of_face("project_ci_evidence"), "C")
        self.assertEqual(release_gate_classes.class_of_face("release_lineage"), "A")
        self.assertEqual(release_gate_classes.class_of_face("execution_gates"), "A")
        with self.assertRaises(KeyError):
            release_gate_classes.class_of_face("not_a_face")


class ReleaseScopeTests(unittest.TestCase):
    def test_from_args_without_the_internal_option_is_the_daily_path(self):
        self.assertIsNone(release_scope.from_args(SimpleNamespace()))
        self.assertIsNone(release_scope.from_args(SimpleNamespace(release_scope=None)))

    def test_finalise_zeroes_only_class_c(self):
        scope = release_scope.ReleaseScope(version=_ACTIVE_VERSION)
        self.assertEqual(scope.finalise("11", 5), 5)   # A: unchanged
        self.assertEqual(scope.finalise("3", 4), 4)    # B: unchanged (fail_only filters)
        self.assertEqual(scope.finalise("9", 2), 0)    # C: report-only
        with self.assertRaises(KeyError):
            scope.finalise("999", 1)

    def test_fail_only_keeps_only_failure_severities_for_class_b(self):
        scope = release_scope.ReleaseScope(version=_ACTIVE_VERSION)
        for severity in ("FAIL", "BLOCKING", "ERROR", "FATAL"):
            self.assertEqual(scope.fail_only("5", severity, 3), 3)
        for severity in ("WARN", "WARNING", "ADVISORY", "INFO"):
            self.assertEqual(scope.fail_only("5", severity, 3), 0)
        # Non-B classes are returned unchanged.
        self.assertEqual(scope.fail_only("11", "WARN", 3), 3)
        self.assertEqual(scope.fail_only("9", "WARN", 3), 3)

    def test_release_execution_scopes_governance_health_and_e2e_runs(self):
        import release_execution

        def commands_for(release_version):
            seen = []

            def runner(label, command, timeout=None):
                seen.append((label, list(command)))
                return {"label": label, "pass": True, "exit_code": 0,
                        "issue": None, "command": " ".join(command)}

            release_execution.run_release_execution_gates(
                runner=runner, package_root=INFRA.parents[2],
                release_version=release_version)
            return dict(seen)

        scoped = commands_for(_ACTIVE_VERSION)
        self.assertEqual(scoped["governance health"][-2:],
                         ["--release-scope", _ACTIVE_VERSION])
        daily = commands_for(None)
        self.assertNotIn("--release-scope", daily["governance health"])
        # FIX-709 (design 6.6; DEC-639/DEC-640/P11 — the e2e source-root
        # proxies read project state, so the release gate scopes them too):
        # the scoped run passes the option to e2e-check; the daily run does
        # not.
        self.assertEqual(scoped["e2e check"][-2:],
                         ["--release-scope", _ACTIVE_VERSION])
        self.assertNotIn("--release-scope", daily["e2e check"])

    def test_main_activates_the_scope_for_the_scoped_command(self):
        import registry
        import workflow_cli
        from unittest.mock import patch

        self.addCleanup(release_scope.activate, None)
        observed = {}

        def handler(args):
            observed["scope"] = release_scope.active()
            return 0

        with patch.object(registry, "load_handler", return_value=handler):
            self.assertEqual(
                workflow_cli.main(["check-governance", "--release-scope", _ACTIVE_VERSION]), 0)
        self.assertEqual(observed["scope"].version, _ACTIVE_VERSION)
        # The next unscoped dispatch must not inherit the previous scope.
        with patch.object(registry, "load_handler", return_value=handler):
            self.assertEqual(workflow_cli.main(["check-governance"]), 0)
        self.assertIsNone(observed["scope"])
        self.assertIsNone(release_scope.active())

    def test_narrow_requires_a_registered_adapter(self):
        scope = release_scope.ReleaseScope(version=_ACTIVE_VERSION)
        # G2: every B-class check except 30 (which takes ``scope_task_ids``
        # as its own scan parameter, design 3) has one adapter registered.
        b_ids = {check_id for check_id, value
                 in release_gate_classes.CHECK_CLASSES.items() if value == "B"}
        self.assertEqual(b_ids - {"30"}, set(release_scope._NARROWERS))
        with self.assertRaises(AssertionError):
            scope.narrow("not_a_check", {"issues": []})

    def test_module_finalise_is_identity_without_an_active_scope(self):
        release_scope.activate(None)
        self.assertEqual(release_scope.finalise("9", 4), 4)

    def test_module_finalise_applies_the_active_scope(self):
        release_scope.activate(release_scope.ReleaseScope(version=_ACTIVE_VERSION))
        try:
            self.assertEqual(release_scope.finalise("9", 4), 0)
            self.assertEqual(release_scope.finalise("11", 4), 4)
        finally:
            release_scope.activate(None)

    def test_build_reads_the_task_table_target_version_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n### 优先级一览\n\n"
                "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
                "|---|---|---|---|---|---|---|\n"
                f"| P0 | FIX-901 | a | — | {_ACTIVE_VERSION} | — | 进行中 |\n"
                "| P1 | FIX-902 | b | — | 0.102.0 | — | 进行中 |\n"
                f"| P1 | FIX-903 | c | — | {_ACTIVE_VERSION} | — | 进行中 |\n",
                encoding="utf-8",
            )
            scope = release_scope.build(_ACTIVE_VERSION, governance_dir=governance_dir)
        self.assertEqual(scope.version, _ACTIVE_VERSION)
        self.assertEqual(scope.task_ids, frozenset({"FIX-901", "FIX-903"}))
        self.assertEqual(scope.source["task_source"], "task_table")
        self.assertEqual(scope.source["unreadable"], [])
        # The fixture has no runtime ledger: the empty unit set is its own
        # explicit discovery, but no task-set precondition is raised.
        self.assertTrue(any("G9" in reason for reason in scope.source["empty_units"]))
        self.assertFalse(any("目标版本" in finding
                             for finding in scope.preconditions()))

    def test_build_marks_an_unreadable_task_table_explicitly(self):
        """P11 basis: before the design 2.2 fallback existed this test used
        the release version itself and expected an unreadable-ledger ERROR.
        With the fallback wired, an unreadable table PLUS the matching
        active version is a usable source (2.2) and must NOT raise a
        precondition ERROR; the ERROR belongs to the not-applicable case
        (2.4).  The fixture therefore uses a version the configured active
        version cannot equal."""
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            scope = release_scope.build("9.9.9", governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset())
        self.assertTrue(scope.source["unreadable"])
        preconditions = scope.preconditions()
        self.assertTrue(preconditions)
        self.assertIn("本版任务集不可读", preconditions[0])
        # Review R5 N-4: the uniform machine marker plus the actual cause
        # and way out — not the execution gates' environment sentence.
        self.assertTrue(preconditions[0].startswith("no_conclusion"))
        self.assertIn("账本读不了", preconditions[0])
        self.assertNotIn("environment", preconditions[0])

    def test_build_falls_back_to_the_active_version_when_it_matches(self):
        """Design 2.2: unreadable table + active version == scope means
        every task is in scope (strict direction), with no ERROR."""
        from resolve_entry import read_active_version

        active = read_active_version()
        if not active or active.count(".") != 2:
            self.skipTest(f"no semver active version configured ({active!r})")
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            scope = release_scope.build(active, governance_dir=governance_dir)
        self.assertEqual(scope.source["task_source"], "active_version")
        self.assertEqual(scope.source["task_scope"], "all_tasks")
        self.assertTrue(scope.includes_task("ANY-TASK-1"))
        # The fallback is a usable task source: no task-set ERROR.  The
        # fixture has no runtime ledger, so the separate empty-unit
        # discovery still fires (and only that one).
        findings = scope.preconditions()
        self.assertFalse(any("不可读" in finding for finding in findings))
        self.assertFalse(any("目标版本" in finding for finding in findings))
        self.assertTrue(any("G9" in finding for finding in findings))

    def test_build_marks_an_empty_task_set_explicitly(self):
        """Review note 4 (design 2.1 / analysis 4.2): a readable table with
        zero rows targeting this version must not become a silent empty set."""
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n### 优先级一览\n\n"
                "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
                "|---|---|---|---|---|---|---|\n"
                "| P0 | FIX-901 | a | — | 0.102.0 | — | 进行中 |\n",
                encoding="utf-8",
            )
            scope = release_scope.build(_ACTIVE_VERSION, governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset())
        self.assertTrue(any("目标版本" in reason for reason in scope.source["empty"]))
        self.assertTrue(any("本版任务集为空" in finding
                            for finding in scope.preconditions()))

    def test_empty_unit_set_uses_its_own_wording(self):
        """N-3: the empty-unit discovery names the G9 unit set, not the task
        set, so the reader does not have to parse the reason."""
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n### 优先级一览\n\n"
                "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
                "|---|---|---|---|---|---|---|\n"
                f"| P0 | FIX-901 | a | — | {_ACTIVE_VERSION} | — | 进行中 |\n",
                encoding="utf-8",
            )
            scope = release_scope.build(_ACTIVE_VERSION, governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset({"FIX-901"}))
        self.assertEqual(scope.source["empty"], [])
        self.assertTrue(scope.source["empty_units"])
        findings = scope.preconditions()
        self.assertTrue(any(finding.startswith(
                                "no_conclusion — 本版发布单元集为空")
                            for finding in findings))
        # Review G2N N-1: both no-conclusion wordings share the
        # ``no_conclusion — `` prefix, so the discriminating assertion must
        # name the task-set wording it rules out (previously the prefix
        # alone made this assertion always true).
        self.assertFalse(any(finding.startswith(
                                 "no_conclusion — 本版任务集为空")
                             for finding in findings))

    def test_build_marks_a_table_without_a_target_version_column(self):
        """P11 basis (review note 12): this fixture version moved from the
        project's release version to 9.9.9 because the design 2.2 fallback
        would otherwise treat the unreadable table as usable (active version
        == scope).  The case under test is the NOT-applicable branch, so the
        fixture must use a version the configured active version cannot
        match; the assertion itself is unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n### 优先级一览\n\n"
                "| 优先级 | ID | 事项 | 依赖 | 闭环路径 | 状态 |\n"
                "|---|---|---|---|---|---|\n"
                "| P0 | FIX-901 | a | — | — | 进行中 |\n",
                encoding="utf-8",
            )
            scope = release_scope.build("9.9.9", governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset())
        self.assertTrue(any("目标版本" in reason for reason in scope.source["unreadable"]))

    def test_release_unit_closure_walks_dependencies_and_children(self):
        units = [
            {"flow_unit_id": "REL-1", "gate_state": {"gate_id": "G9"},
             "release_version": _ACTIVE_VERSION, "dependencies": ["REL-0"]},
            {"flow_unit_id": "REL-0", "gate_state": {"gate_id": "G8"},
             "dependencies": []},
            {"flow_unit_id": "REL-1.child", "gate_state": {"gate_id": "G5"},
             "parent_unit_id": "REL-1", "dependencies": []},
            {"flow_unit_id": "REL-2", "gate_state": {"gate_id": "G9"},
             "release_version": "0.102.0", "dependencies": ["REL-9"]},
        ]
        self.assertEqual(
            release_scope._release_unit_ids(units, _ACTIVE_VERSION),
            frozenset({"REL-1", "REL-0", "REL-1.child"}),
        )


class ReleaseScopeTaskFilterTests(unittest.TestCase):
    """G2 (design 3 / 9.2 reading 1): B-class findings narrow to this version."""

    @staticmethod
    def _goal_entry(task_id, status="FAIL"):
        return {"task_id": task_id, "evd_id": f"EVD-{task_id}",
                "status": status, "issues": ["missing 目标对齐"],
                "has_goal": False, "goal_len": 0}

    def _goal_result(self):
        return {
            "has_project_goal": True, "project_goal": "goal",
            "entries": [self._goal_entry("FIX-900"),
                        self._goal_entry("FIX-901")],
            "duplicates": [], "historical_exempted": [],
        }

    def test_other_tasks_findings_do_not_count_under_a_release_scope(self):
        import health_delivery_sections
        import io
        from contextlib import redirect_stdout

        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"})))
        try:
            with redirect_stdout(io.StringIO()) as out:
                count = health_delivery_sections.section_16_goal_alignment(
                    self._goal_result)
        finally:
            release_scope.activate(None)
        self.assertEqual(count, 1)
        self.assertIn("FIX-901", out.getvalue())
        self.assertNotIn("FIX-900", out.getvalue())

    def test_this_releases_findings_still_count_under_the_scope(self):
        import health_delivery_sections

        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"})))
        try:
            count = health_delivery_sections.section_16_goal_alignment(
                self._goal_result)
        finally:
            release_scope.activate(None)
        self.assertEqual(count, 1)

    def test_check30_scope_task_ids_only_narrows_the_scan(self):
        from checks.review_domain import check_review_closure

        # N-11: the in-scope task violates by the same rule as the out-of-scope
        # one, so the equality assertion below actually distinguishes a rule
        # change (both lists are non-empty and must match).
        sequence = [
            {"id": "REVIEW-FIX-900-R0", "task_ref": "FIX-900",
             "conclusion": "NEEDS_CHANGE", "date": "2026-12-01",
             "source_format": "machine"},
            {"id": "REVIEW-FIX-901-R0", "task_ref": "FIX-901",
             "conclusion": "NEEDS_CHANGE", "date": "2026-12-01",
             "source_format": "machine"},
        ]
        completed = {"FIX-900": True, "FIX-901": True}
        daily = check_review_closure(
            review_sequence=sequence, plan_tracker_completed=completed)
        scoped = check_review_closure(
            review_sequence=sequence, plan_tracker_completed=completed,
            scope_task_ids=frozenset({"FIX-901"}))
        self.assertTrue(any(v.get("task_id") == "FIX-900"
                            for v in daily["violations"]))
        self.assertFalse(any(v.get("task_id") == "FIX-900"
                             for v in scoped["violations"]))
        self.assertEqual(scoped["tasks_checked"], 1)
        # The same in-scope task is still judged by the same rules.
        daily_rules = [v["rule"] for v in daily["violations"]
                       if v.get("task_id") == "FIX-901"]
        scoped_rules = [v["rule"] for v in scoped["violations"]
                        if v.get("task_id") == "FIX-901"]
        self.assertTrue(daily_rules and scoped_rules)
        self.assertEqual(daily_rules, scoped_rules)


class ReleaseScopeDisclosureTests(unittest.TestCase):
    """Review note 1 (N-1): a scoped run tells the reader where its task set
    came from and how large it is."""

    def setUp(self):
        self.addCleanup(release_scope.activate, None)

    def test_summary_line_names_task_source_and_sizes(self):
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table", "task_count": 1,
                    "unit_count": 1}))
        self.assertEqual(
            release_scope.summary_line(),
            f"release scope {_ACTIVE_VERSION}: 任务集来源=任务表，任务数=1，发布单元=1")

    def test_summary_line_marks_the_active_version_fallback(self):
        """Review R5 N-1: the fallback judges ALL tasks, so the line names the
        range instead of printing the empty table's size as "任务数=0"."""
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION,
            source={"task_source": "active_version", "task_scope": "all_tasks",
                    "task_count": 0,
                    "unit_count": 2}))
        line = release_scope.summary_line()
        self.assertIn("任务集来源=活动版本（任务表不可读）", line)
        self.assertIn("任务范围=全部任务", line)
        self.assertNotIn("任务数=", line)
        self.assertIn("发布单元=2", line)

    def test_summary_line_is_empty_without_a_scope(self):
        release_scope.activate(None)
        self.assertEqual(release_scope.summary_line(), "")

    def test_section_1_prints_the_summary_line_first(self):
        import health_governance_sections
        import io
        from contextlib import redirect_stdout
        from checks.evidence_domain import emit_evidence_completeness

        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table", "task_count": 1,
                    "unit_count": 0}))

        def check():
            return {"completed_count": 0, "evidenced_count": 0,
                    "missing_evidence": [], "historical_missing_evidence": [],
                    "parse_warnings": []}

        with redirect_stdout(io.StringIO()) as out:
            health_governance_sections.section_1_evidence_completeness(
                emit_evidence_completeness, check)
        text = out.getvalue()
        self.assertTrue(text.startswith(f"[INFO] release scope {_ACTIVE_VERSION}"))
        self.assertLess(text.index("release scope"), text.index("Check 1"))


class ReleaseScopeCheck3ReceiptTests(unittest.TestCase):
    """Review must-fix 1 / N-15: both receipt shapes attribute by unit and a
    global ledger failure is kept as an explicit no-conclusion."""

    def setUp(self):
        self.scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table"})
        self.addCleanup(release_scope.activate, None)

    def test_both_receipt_shapes_attribute_by_unit(self):
        result = [
            {"type": "loop_receipt",
             "detail": "REL-1: missing completion receipt"},
            {"type": "loop_receipt",
             "detail": "REL-2: missing completion receipt"},
            {"type": "loop_receipt",
             "detail": "REL-1 G9 #0: review belongs to another attempt"},
            {"type": "loop_receipt",
             "detail": "REL-2 G9 #0: review belongs to another attempt"},
        ]
        narrowed = self.scope.narrow("3", result)
        self.assertEqual(
            [issue["detail"] for issue in narrowed],
            ["REL-1: missing completion receipt",
             "REL-1 G9 #0: review belongs to another attempt"])

    def test_global_ledger_failure_is_kept_as_no_conclusion(self):
        result = [{"type": "loop_receipt",
                   "detail": "[Errno 2] No such file or directory: "
                             "'flow-unit-runtime.json'"}]
        narrowed = self.scope.narrow("3", result)
        self.assertEqual(len(narrowed), 1)
        self.assertTrue(narrowed[0]["no_conclusion"])

    def test_section_3_renders_the_global_failure_as_no_conclusion_error(self):
        import health_governance_sections
        import io
        from contextlib import redirect_stdout

        release_scope.activate(self.scope)

        def check():
            return [{"type": "loop_receipt",
                     "detail": "[Errno 2] No such file or directory: "
                               "'flow-unit-runtime.json'"}]

        with redirect_stdout(io.StringIO()) as out:
            count = health_governance_sections.section_3_gate_consistency(check)
        self.assertEqual(count, 1)
        # Review R5 N-4 / G2N N-5: uniform machine marker + the possible
        # causes (the adapter cannot tell an unreadable ledger from an
        # unrecognized receipt shape), never the execution gates' sentence.
        self.assertIn("no_conclusion — 回执条目无法归属到发布单元", out.getvalue())
        self.assertIn("运行台账读不了，或条目形态未识别", out.getvalue())
        self.assertNotIn("environment", out.getvalue())
        self.assertIn("[ERROR]", out.getvalue())


class ReleaseScopeCheck32TriageTests(unittest.TestCase):
    """Review must-fix 2: the aggregate "no triage record" line is rebuilt
    from the FILTERED task set, never attributed by its first task token."""

    def setUp(self):
        self.scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"})

    def test_aggregate_line_is_rebuilt_from_the_filtered_task_set(self):
        result = {
            "tasks_without_record": ["AUDIT-100", "FIX-901"],
            "issues": [
                "product-code task(s) with post-normalization evidence but "
                "no triage record: AUDIT-100, FIX-901 (MUST run "
                "change-triage before creating the task — FIX-237.4 "
                "fail-closed)",
                "AUDIT-100: triage record points at an unrunnable verification",
                "FIX-901: triage record points at an unrunnable verification",
                "change-triage CLI wiring missing: reason",
            ],
        }
        narrowed = self.scope.narrow("32", result)
        self.assertEqual(narrowed["tasks_without_record"], ["FIX-901"])
        self.assertEqual(len(narrowed["issues"]), 3)
        self.assertIn("no triage record: FIX-901 (MUST", narrowed["issues"][0])
        self.assertNotIn("AUDIT-100", narrowed["issues"][0])
        self.assertIn("FIX-901: triage record points",
                      narrowed["issues"][1])
        self.assertIn("change-triage CLI wiring",
                      narrowed["issues"][2])

    def test_aggregate_line_is_dropped_when_nothing_in_scope_remains(self):
        result = {
            "tasks_without_record": ["AUDIT-100"],
            "issues": [
                "product-code task(s) with post-normalization evidence but "
                "no triage record: AUDIT-100 (MUST run change-triage before "
                "creating the task — FIX-237.4 fail-closed)",
            ],
        }
        narrowed = self.scope.narrow("32", result)
        self.assertEqual(narrowed["tasks_without_record"], [])
        self.assertEqual(narrowed["issues"], [])


class ReleaseScopeFailureOnlyCountTests(unittest.TestCase):
    """Review must-fix 3 and addendum G-1/G-2/G-3: WARN arms are displayed
    but do not count under a scope; failure-level arms still count."""

    def setUp(self):
        self.addCleanup(release_scope.activate, None)

    def _activate(self, unit_ids=()):
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            unit_ids=frozenset(unit_ids),
            source={"task_source": "task_table"}))

    def test_check1_missing_evidence_warn_arm_is_not_counted_under_scope(self):
        import io
        from contextlib import redirect_stdout
        from checks.evidence_domain import emit_evidence_completeness

        result = {"completed_count": 3, "evidenced_count": 1,
                  "missing_evidence": ["FIX-900", "FIX-901"],
                  "historical_missing_evidence": [],
                  "parse_warnings": []}
        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = emit_evidence_completeness(dict(result))
        self._activate()
        with redirect_stdout(io.StringIO()) as out:
            scoped = emit_evidence_completeness(dict(result))
        self.assertEqual(daily, 2)
        self.assertEqual(scoped, 0)
        self.assertIn("[WARN]", out.getvalue())

    def test_check1_parse_warning_error_still_counts_under_scope(self):
        import io
        from contextlib import redirect_stdout
        from checks.evidence_domain import emit_evidence_completeness

        result = {"completed_count": 0, "evidenced_count": 0,
                  "missing_evidence": [],
                  "historical_missing_evidence": [],
                  "parse_warnings": ["task table header not recognized"]}
        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = emit_evidence_completeness(dict(result))
        self._activate()
        with redirect_stdout(io.StringIO()) as out:
            scoped = emit_evidence_completeness(dict(result))
        self.assertEqual(daily, 1)
        self.assertEqual(scoped, 1)
        self.assertIn("[ERROR]", out.getvalue())

    def test_check4_warn_arms_are_not_counted_under_scope(self):
        import io
        from contextlib import redirect_stdout
        from checks.evidence_domain import emit_evidence_quality

        result = {"session_context": ["EVD-1"], "circular_refs": ["EVD-2"],
                  "empty_output": ["EVD-3"]}
        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = emit_evidence_quality(dict(result))
        self._activate()
        with redirect_stdout(io.StringIO()) as out:
            scoped = emit_evidence_quality(dict(result))
        self.assertEqual(daily, 3)
        self.assertEqual(scoped, 0)
        self.assertIn("[WARN]", out.getvalue())

    def test_check5_unattributed_entries_are_disclosed_not_counted(self):
        import health_governance_sections
        import io
        from contextlib import redirect_stdout

        self._activate()

        def check():
            return {"dri_applicable": True, "dri_reason": "",
                    "dri_violations": [],
                    "evidence_format": ["EVD-8: missing fields — Date"],
                    "evidence_format_tasks": [""],
                    "unattributed": []}

        with redirect_stdout(io.StringIO()) as out:
            count = health_governance_sections.section_5_protocol_compliance(
                check)
        self.assertEqual(count, 0)
        self.assertIn("[INFO] unattributed evidence-format entry", out.getvalue())
        self.assertIn("EVD-8", out.getvalue())
        # Review R5 N-2: with only unattributable findings remaining, the
        # "All evidence entries have required fields" PASS sentence would
        # contradict the INFO disclosure — it must not be printed.
        self.assertNotIn("All evidence entries have required fields",
                         out.getvalue())

    @staticmethod
    def _sequential_result():
        return {
            "baseline_diagnostics": [],
            "baseline": None,
            "gap_changes": {"TASK": {"new": ["FIX-900"],
                                     "stock": [], "prune": []}},
            "task_table_parse_error": None,
            "completed_missing_evidence": ["FIX-900", "FIX-901"],
            "historical_completed_missing_evidence": [],
            "reference_changes": {"orphan_task": {}, "unregistered": {}},
            "reference_classes": {"other": {"tokens": 0, "locations": 0}},
        }

    def test_check13_gap_and_evidence_warn_arms_do_not_count_under_scope(self):
        import health_governance_sections
        import ledger_identifiers
        import io
        from contextlib import redirect_stdout

        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = health_governance_sections.section_13_sequential_ids(
                self._sequential_result,
                ledger_identifiers._print_sequential_id_check)
        scoped_input = self._sequential_result()
        self._activate()
        # Review G2N N-2: the section hands the printer a NEW dict built by
        # ``narrow`` — asserting on ``scoped_input`` cannot tell an in-place
        # mutation of the printer's argument from the new no-mutation
        # contract.  Wrap the printer and capture exactly what it receives.
        received = []

        def capture(result):
            received.append(result)
            return ledger_identifiers._print_sequential_id_check(result)

        with redirect_stdout(io.StringIO()) as out:
            scoped = health_governance_sections.section_13_sequential_ids(
                lambda: scoped_input,
                capture)
        self.assertEqual(daily, 3)      # 1 gap + 2 evidence findings
        self.assertEqual(scoped, 0)
        # R5 N-5: the report no longer mutates what the printer receives; the
        # arm counts ride on the printer's return value instead.
        self.assertEqual(len(received), 1)
        self.assertNotIn("gap_issue_count", received[0])
        self.assertNotIn("evidence_issue_count", received[0])
        # The display stays WARN: the scope filters the count, not the label.
        # (The task-scoped adapter has already narrowed the evidence arm, so
        # the scoped display names this release's one task.)
        self.assertIn("[WARN] TASK-ID gaps", out.getvalue())
        self.assertIn("[WARN] 1 completed task(s) without evidence",
                      out.getvalue())

    def test_check13_residual_failure_arm_still_counts_under_scope(self):
        import health_governance_sections
        import ledger_identifiers
        import io
        from contextlib import redirect_stdout

        def check():
            return {"completed_missing_evidence": []}

        def fake_print(si_result):
            # e.g. a future FAIL arm; only the two WARN arms filter.  The
            # split travels with the return value (R5 N-5).
            printed = ledger_identifiers._SequentialIssueCount(5)
            printed.gap_issues = 1
            printed.evidence_issues = 1
            return printed

        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = health_governance_sections.section_13_sequential_ids(
                check, fake_print)
        self._activate()
        with redirect_stdout(io.StringIO()):
            scoped = health_governance_sections.section_13_sequential_ids(
                check, fake_print)
        self.assertEqual(daily, 5)
        self.assertEqual(scoped, 3)     # 5 - 2 WARN arms; residual still counts

    def test_check3_completed_task_warn_arm_is_not_counted_under_scope(self):
        import health_governance_sections
        import io
        from contextlib import redirect_stdout

        def check():
            return [{"type": "completed_tasks_missing_evidence",
                     "detail": ["FIX-900", "FIX-901"]}]

        release_scope.activate(None)
        with redirect_stdout(io.StringIO()):
            daily = health_governance_sections.section_3_gate_consistency(check)
        self._activate()
        with redirect_stdout(io.StringIO()):
            scoped = health_governance_sections.section_3_gate_consistency(check)
        self.assertEqual(daily, 2)
        self.assertEqual(scoped, 0)


class ReleaseScopeAdapterMatrixTests(unittest.TestCase):
    """Review note 10: every registered adapter is exercised with the scope
    active — other-task findings are filtered, this release's findings are
    kept, and unattributable entries are disclosed instead of dropped."""

    def setUp(self):
        self.scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table"})

    @staticmethod
    def _entries(*task_ids):
        return [{"task_id": task_id} for task_id in task_ids]

    def test_every_adapter_filters_keeps_and_discloses(self):
        cases = []

        def case(check_id, result, verify):
            cases.append((check_id, result, verify))

        case("1", {"missing_evidence": ["FIX-900", "FIX-901"]},
             lambda n: self.assertEqual(n["missing_evidence"], ["FIX-901"]))
        case("3", [
                {"type": "completed_tasks_missing_evidence",
                 "detail": ["FIX-900", "FIX-901"]},
                {"type": "loop_receipt",
                 "detail": "REL-1: missing completion receipt"},
                {"type": "loop_receipt",
                 "detail": "REL-2 G9 #0: gate result differs from its evidence"},
             ],
             lambda n: self.assertEqual(
                 [issue.get("detail") for issue in n],
                 [["FIX-901"], "REL-1: missing completion receipt"]))
        case("4", {
                "session_context": ["EVD-1 (line 2): 会话上下文"],
                "circular_refs": ["EVD-2 (line 3): self-referencing"],
                "empty_output": ["EVD-3 (line 4): empty evidence location"],
                # EVD-3 has no task mapping (placeholder/range/multi-task
                # cell) → disclosed, never dropped (review R5 N-3).
                "task_by_evidence": {"EVD-1": "FIX-900", "EVD-2": "FIX-901"},
             },
             lambda n: (self.assertEqual(n["session_context"], []),
                        self.assertEqual(n["circular_refs"],
                                         ["EVD-2 (line 3): self-referencing"]),
                        self.assertEqual(n["empty_output"], []),
                        self.assertEqual(n["unattributed"],
                                         ["EVD-3 (line 4): empty evidence location"])))
        case("5", {
                "dri_violations": self._entries("FIX-900", "FIX-901"),
                "evidence_format": ["EVD-1: missing fields — Date",
                                    "EVD-2: missing fields — Date"],
                "evidence_format_tasks": ["FIX-900", "FIX-901"],
             },
             lambda n: (self.assertEqual(
                            [v["task_id"] for v in n["dri_violations"]],
                            ["FIX-901"]),
                        self.assertEqual(n["evidence_format"],
                                         ["EVD-2: missing fields — Date"])))
        case("13", {"completed_missing_evidence": ["FIX-900", "FIX-901"]},
             lambda n: self.assertEqual(n["completed_missing_evidence"],
                                        ["FIX-901"]))
        case("14", [{"task_id": "FIX-900", "type": "row"},
                    {"task_id": "FIX-901", "type": "row"},
                    {"type": "header", "detail": "file-level"}],
             lambda n: (self.assertEqual(len(n), 2),
                        self.assertNotIn("FIX-900",
                                         [i.get("task_id") for i in n]),
                        self.assertIn("file-level", [i.get("detail") for i in n])))
        for check_id in ("16", "17", "18i", "19", "20", "21", "22"):
            if check_id == "16":
                result = {"entries": self._entries("FIX-900", "FIX-901")}
            elif check_id == "17":
                result = {"entries": self._entries("FIX-900", "FIX-901")}
            elif check_id == "18i":
                result = {"entries": self._entries("FIX-900", "FIX-901")}
            elif check_id == "19":
                result = {"review_gap_tasks": ["FIX-900", "FIX-901"],
                          "unreviewed": 2}
            elif check_id == "20":
                result = {"bypassed_tasks": ["FIX-900", "FIX-901"],
                          "analyst_bypassed": 2}
            elif check_id == "21":
                result = {"review_debt_tasks": ["FIX-900", "FIX-901"],
                          "review_debt_count": 2,
                          "degraded_fuse_tasks": ["FIX-900", "FIX-901"]}
            else:
                result = {"unreviewed_tasks": ["FIX-900", "FIX-901"],
                          "unreviewed": 2}
            if check_id in ("16", "17", "18i"):
                verify = lambda n: self.assertEqual(
                    [e["task_id"] for e in n["entries"]], ["FIX-901"])
            elif check_id == "19":
                verify = lambda n: (self.assertEqual(n["review_gap_tasks"],
                                                     ["FIX-901"]),
                                    self.assertEqual(n["unreviewed"], 1))
            elif check_id == "20":
                verify = lambda n: (self.assertEqual(n["bypassed_tasks"],
                                                     ["FIX-901"]),
                                    self.assertEqual(n["analyst_bypassed"], 1))
            elif check_id == "21":
                verify = lambda n: (self.assertEqual(n["review_debt_tasks"],
                                                     ["FIX-901"]),
                                    self.assertEqual(n["review_debt_count"], 1),
                                    self.assertEqual(n["degraded_fuse_tasks"],
                                                     ["FIX-901"]))
            else:
                verify = lambda n: (self.assertEqual(n["unreviewed_tasks"],
                                                     ["FIX-901"]),
                                    self.assertEqual(n["unreviewed"], 1))
            case(check_id, result, verify)
        for check_id in ("18c", "18d", "18e", "18f", "18g"):
            case(check_id, {
                    "required_tasks": ["FIX-900", "FIX-901"],
                    "entries": self._entries("FIX-900", "FIX-901"),
                    "issues": ["package-level issue"],
                 },
                 lambda n: (self.assertEqual(n["required_tasks"], ["FIX-901"]),
                            self.assertEqual([e["task_id"] for e in n["entries"]],
                                             ["FIX-901"]),
                            self.assertEqual(n["issues"],
                                             ["package-level issue"])))
        case("25", {"pass": False, "untracked_count": 2,
                    "actionable_entry_files": [".governance/x.md"]},
             lambda n: (self.assertFalse(n["pass"]),
                        self.assertEqual(n["untracked_count"], 2)))
        case("30c", {
                "violations": self._entries("FIX-900", "FIX-901")
                              + [{"rule": "global"}],
                "warnings": self._entries("FIX-900", "FIX-901")
                            + [{"rule": "global-w"}],
             },
             lambda n: (self.assertEqual(
                            [v.get("task_id") for v in n["violations"]],
                            ["FIX-901", None]),
                        self.assertEqual(
                            [w.get("task_id") for w in n["warnings"]],
                            ["FIX-901", None])))
        case("32", {
                "tasks_without_record": ["AUDIT-100", "FIX-901"],
                "issues": ["no triage record: AUDIT-100, FIX-901 (MUST run)"],
             },
             lambda n: (self.assertEqual(n["tasks_without_record"],
                                         ["FIX-901"]),
                        self.assertEqual(n["issues"],
                                         ["no triage record: FIX-901 (MUST run)"])))
        case("34", {
                "violations": self._entries("FIX-900", "FIX-901")
                              + [{"rule": "global"}],
                "warnings": self._entries("FIX-900", "FIX-901")
                            + [{"rule": "global-w"}],
             },
             lambda n: (self.assertEqual(
                            [v.get("task_id") for v in n["violations"]],
                            ["FIX-901", None]),
                        self.assertEqual(
                            [w.get("task_id") for w in n["warnings"]],
                            ["FIX-901", None])))
        case("36", {
                "violations": [
                    {"risk_id": "R-1", "rule": "R2",
                     "task_refs": ["FIX-900"], "reason": "x"},
                    {"risk_id": "R-2", "rule": "R2",
                     "task_refs": ["FIX-901"], "reason": "y"},
                    {"risk_id": "R-3", "rule": "R2", "reason": "no refs"},
                ],
                "warnings": [
                    {"risk_id": "R-4", "rule": "R1",
                     "reason": "task_status_map 无法验证 — task-priority "
                               "unavailable"},
                    {"risk_id": "R-5", "rule": "R2",
                     "task_refs": ["FIX-900"], "reason": "z"},
                    {"risk_id": "R-6", "rule": "R2", "reason": "no refs warn"},
                ],
             },
             lambda n: (self.assertEqual([v["risk_id"] for v in n["violations"]],
                                         ["R-2"]),
                        self.assertEqual(n["warnings"], []),
                        self.assertEqual([v["risk_id"] for v in n["no_conclusion"]],
                                         ["R-4"]),
                        self.assertEqual([v["risk_id"] for v in n["unattributed"]],
                                         ["R-3", "R-6"])))

        # FEAT-148 / D11a: Check 45 (class B) — external-body findings narrow
        # to the release's tasks; issue_count recomputed from kept FAIL rows.
        case("45", {
                "findings": [
                    {"window": "fail", "task_id": "FIX-900", "status": "missing"},
                    {"window": "fail", "task_id": "FIX-901", "status": "missing"},
                    {"window": "fail", "task_id": "", "status": "missing"},
                    {"window": "historical", "task_id": "FIX-900", "status": "missing"},
                ],
                "stats": {"findings_total": 4},
                "issue_count": 3,
             },
             lambda n: (self.assertEqual(n["issue_count"], 2),
                        self.assertEqual([f["task_id"] for f in n["findings"]], ["FIX-901", ""]),
                        self.assertEqual(n["stats"]["findings_total"], 2)))

        # FEAT-152 / D6: Check 44 (class B) — findings narrow to the release's
        # tasks per window; issue_count is recomputed from kept violations.
        case("44", {
                "findings": [
                    {"window": "fail", "task_id": "FIX-900", "reason": "bare_id"},
                    {"window": "fail", "task_id": "FIX-901", "reason": "bare_id"},
                    {"window": "fail", "task_id": "", "reason": "bare_id"},
                    {"window": "warn", "task_id": "FIX-900", "reason": "bare_id"},
                ],
                "stats": {"violations": 3, "warnings": 1, "findings_total": 4},
                "issue_count": 3,
             },
             lambda n: (self.assertEqual(n["issue_count"], 2),
                        self.assertEqual([f["task_id"] for f in n["findings"]], ["FIX-901", ""]),
                        self.assertEqual(n["stats"]["violations"], 2),
                        self.assertEqual(n["stats"]["warnings"], 0)))

        self.assertEqual(set(release_scope._NARROWERS),
                         {check_id for check_id, _, _ in cases})
        for check_id, result, verify in cases:
            with self.subTest(check=check_id):
                verify(self.scope.narrow(check_id, result))

    def test_check25_adapter_is_the_documented_identity(self):
        result = {"pass": False, "untracked_count": 2,
                  "actionable_entry_files": [".governance/x.md"]}
        self.assertIs(self.scope.narrow("25", result), result)


class ReleaseScopeAttributionBoundaryTests(unittest.TestCase):
    """Review R5 N-5 (previous round): attribution is written only for ONE
    bare task id; ranges, lists, placeholders and prose stay unattributable so
    their findings are disclosed instead of dropped by another scope."""

    def test_task_id_of_cell_accepts_only_a_single_bare_id(self):
        self.assertEqual(release_scope.task_id_of_cell("FIX-901"), "FIX-901")
        self.assertEqual(release_scope.task_id_of_cell(" `FIX-901` "), "FIX-901")
        for cell in ("FIX-900, FIX-901", "FIX-900、FIX-901", "FIX-900/FIX-901",
                     "FIX-900~902", "FIX-901（备注）",
                     "待补", "", None, "—"):
            with self.subTest(cell=cell):
                self.assertIsNone(release_scope.task_id_of_cell(cell))

    def test_check4_multi_task_cell_is_not_attributed_and_is_disclosed(self):
        from unittest.mock import patch
        from checks import evidence_domain

        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "evidence-log.md").write_text(
                "| EVD | TaskID | Type | Description | Basis | Location | "
                "EntryMethod | Date | Gate | Notes |\n"
                "|---|---|---|---|---|---|---|---|---|---|\n"
                "| EVD-1 | FIX-901 | 实现 | d | f | skills/x.py | manual | "
                "2026-09-01 | G6 | n |\n"
                "| EVD-2 | FIX-900, FIX-901 | 实现 | d | f | 会话上下文 | "
                "manual | 2026-09-01 | G6 | n |\n",
                encoding="utf-8")
            with patch.object(evidence_domain, "_governance_directory",
                              return_value=governance_dir):
                issues = evidence_domain.check_evidence_quality()
        self.assertEqual(issues["task_by_evidence"], {"EVD-1": "FIX-901"})
        self.assertEqual(len(issues["session_context"]), 1)
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"})
        narrowed = scope.narrow("4", issues)
        self.assertEqual(narrowed["session_context"], [])
        self.assertEqual(narrowed["unattributed"], issues["session_context"])

    def test_check5_multi_task_cell_is_not_attributed_and_is_disclosed(self):
        from types import SimpleNamespace
        from governance_readers import markdown_table_cells
        from gate_consistency import check_protocol_compliance

        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "evidence-log.md").write_text(
                "| EVD-1 | FIX-900, FIX-901 | 实现 | d | f |  | manual | "
                "2026-09-01 | G6 | n |\n",
                encoding="utf-8")
            plan_path = governance_dir / "plan-tracker.md"
            plan_path.write_text("# Plan\n", encoding="utf-8")
            issues = check_protocol_compliance(
                governance_dir=governance_dir, plan_path=plan_path,
                date_shape=lambda value: False,
                governance_table_cells=markdown_table_cells,
                status_is_terminal_cell=lambda value: False,
                read_task_rows=lambda text: SimpleNamespace(
                    rows=[], table_rows_read=0, header_text=lambda: "",
                    notes=lambda: []))
        self.assertEqual(len(issues["evidence_format"]), 1)
        self.assertEqual(issues["evidence_format_tasks"], [""])
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"})
        narrowed = scope.narrow("5", issues)
        self.assertEqual(narrowed["evidence_format"], [])
        self.assertEqual(narrowed["unattributed"],
                         issues["evidence_format"])

    def test_check14_multi_task_cell_is_not_attributed_and_is_disclosed(self):
        from checks.version import extract_skill_version
        from governance_readers import markdown_table_cells
        from ledger_identifiers import check_structural_validity

        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n", encoding="utf-8")
            (governance_dir / "evidence-log.md").write_text(
                "| EVD-1 | FIX-901 | 实现 | d | f | skills/x.py | manual | "
                "2026-09-01 | G6 | n |\n"
                "| EVD-2 | FIX-900, FIX-901 | 实现 | d | f | skills/x.py | "
                "manual | 2026-09-01 | G6 | n | extra |\n",
                encoding="utf-8")
            issues = check_structural_validity(
                governance_dir=governance_dir,
                skill_file=lambda: INFRA.parent / "SKILL.md",
                manifest_file=lambda: INFRA.parent / "core" / "manifest.json",
                extract_skill_version=extract_skill_version,
                split_markdown_table_row=markdown_table_cells)
        row_issues = [issue for issue in issues
                      if issue.get("type") == "evidence_col_mismatch"]
        self.assertEqual(len(row_issues), 1)
        self.assertIsNone(row_issues[0].get("task_id"))
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"})
        self.assertEqual(scope.narrow("14", row_issues), row_issues)

    def test_check14_attributes_through_the_id_column_header(self):
        """G2N N-8 (G4a I-6): table attribution follows the header's ID
        column and the shared ``task_id_of_cell`` reader — not the first
        cell that happens to look like a task id; an unparseable ID cell
        stays unattributed (the row is kept and disclosed)."""
        from checks.version import extract_skill_version
        from governance_readers import markdown_table_cells
        from ledger_identifiers import check_structural_validity

        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            # The ID column is the SECOND one; the first column carries a
            # decoy token in the same shape.
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n"
                "| 优先级 | ID | 事项 | 状态 |\n"
                "|---|---|---|---|\n"
                "| FIX-999 | FIX-901 | a | 进行中 | extra |\n"
                "| P1 | 待补 | b | 进行中 | extra |\n",
                encoding="utf-8")
            (governance_dir / "evidence-log.md").write_text(
                "| EVD-1 | FIX-901 | 实现 | d | f | skills/x.py | manual | "
                "2026-09-01 | G6 | n |\n", encoding="utf-8")
            issues = check_structural_validity(
                governance_dir=governance_dir,
                skill_file=lambda: INFRA.parent / "SKILL.md",
                manifest_file=lambda: INFRA.parent / "core" / "manifest.json",
                extract_skill_version=extract_skill_version,
                split_markdown_table_row=markdown_table_cells)
        mismatches = [issue for issue in issues
                      if issue.get("type") == "table_column_mismatch"]
        self.assertEqual([issue["task_id"] for issue in mismatches],
                         ["FIX-901", None])


class ReleaseScopeDisclosureR5Tests(unittest.TestCase):
    """Review R5 N-4 and the check 4 / check 36 disclosure legs."""

    def setUp(self):
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"}))
        self.addCleanup(release_scope.activate, None)

    def test_check4_unattributed_finding_is_disclosed_and_not_counted(self):
        import io
        from contextlib import redirect_stdout
        from checks.evidence_domain import emit_evidence_quality

        result = {"session_context": ["EVD-3 (line 4): 会话上下文"],
                  "circular_refs": [], "empty_output": [],
                  "task_by_evidence": {}}
        narrowed = release_scope.narrow("4", result)
        with redirect_stdout(io.StringIO()) as out:
            count = emit_evidence_quality(narrowed)
        self.assertEqual(count, 0)
        self.assertIn("unattributed evidence row (not counted)",
                      out.getvalue())
        self.assertIn("EVD-3", out.getvalue())
        # Review G2N N-4 (G4a I-4): with unattributed rows present, the
        # "No … found." PASS lines would contradict the disclosure above —
        # none of the three empty-arm PASS lines may be printed.
        for pass_line in ("No '会话上下文' references found.",
                          "No circular references found.",
                          "No empty evidence locations found."):
            self.assertNotIn(pass_line, out.getvalue())

    def test_check36_no_conclusion_marker_and_no_full_verdict(self):
        import io
        from contextlib import redirect_stdout
        from checks.risk_domain import emit_risk_mitigation_closure

        result = {
            "violations": [{"risk_id": "R-2", "rule": "R2",
                            "task_refs": ["FIX-900"],
                            "reason": "out-of-scope violation"}],
            "warnings": [{"risk_id": "R-1", "rule": "R1",
                          "reason": "task_status_map 无法验证 — task-priority "
                                    "unavailable"}],
            "no_conclusion": [], "unattributed": [],
            "stats": {"risks_scanned": 2, "closed_skipped": 0,
                      "exempted_skipped": 0, "ragged_skipped": 0,
                      "judged": 2, "pass": 0},
            "verdict": "FAIL", "reason": "2 violation(s)",
        }
        narrowed = release_scope.narrow("36", result)
        with redirect_stdout(io.StringIO()) as out:
            count = emit_risk_mitigation_closure(narrowed)
        text = out.getvalue()
        self.assertEqual(count, 1)          # the no-conclusion ERROR counts
        self.assertIn("no_conclusion — R-1", text)
        # R5 N-8 / G4a I-3: the full-run verdict line does not sit next to
        # the disclosed item when nothing in scope remains; the statistics
        # line stays and is marked 全量.
        self.assertNotIn("Verdict: FAIL", text)
        self.assertNotIn("Verdict（全量）: FAIL", text)
        self.assertIn("Risks scanned（全量）", text)
        self.assertNotIn("[FAIL] 2 violation(s)", text)
        self.assertIn("no in-scope risk violation/warning remains", text)

    def test_check36_warnings_only_suppresses_the_full_run_verdict(self):
        """G4a I-3: warnings remain, no violation — the full-run verdict
        (possibly another release's FAIL) is not shown; the scoped warning
        lines are the conclusion and the statistics line says 全量."""
        import io
        from contextlib import redirect_stdout
        from checks.risk_domain import emit_risk_mitigation_closure

        result = {
            "violations": [{"risk_id": "R-2", "rule": "R2",
                            "task_refs": ["FIX-900"],
                            "reason": "out-of-scope violation"}],
            "warnings": [{"risk_id": "R-1", "rule": "R1",
                          "task_refs": ["FIX-901"],
                          "reason": "in-scope warning"}],
            "no_conclusion": [], "unattributed": [],
            "stats": {"risks_scanned": 2, "closed_skipped": 0,
                      "exempted_skipped": 0, "ragged_skipped": 0,
                      "judged": 2, "pass": 0},
            "verdict": "FAIL", "reason": "2 violation(s)",
        }
        narrowed = release_scope.narrow("36", result)
        with redirect_stdout(io.StringIO()) as out:
            count = emit_risk_mitigation_closure(narrowed)
        text = out.getvalue()
        self.assertEqual(count, 0)          # WARN never counts under a scope
        self.assertIn("Risks scanned（全量）", text)
        self.assertIn("R-1", text)
        self.assertNotIn("Verdict: FAIL", text)
        self.assertNotIn("Verdict（全量）: FAIL", text)

    def test_full_scope_marker_only_with_an_active_scope(self):
        release_scope.activate(None)
        self.assertEqual(release_scope.full_scope_marker(), "")
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset({"FIX-901"}),
            source={"task_source": "task_table"}))
        self.assertEqual(release_scope.full_scope_marker(), "（全量）")

    def test_section_22_marks_full_run_totals_under_scope(self):
        """G2 review N-8 (G4a G): totals and coverage stay full-run readings
        and are marked 全量; the unreviewed list is the scoped set."""
        import io
        from contextlib import redirect_stdout
        import health_review_sections

        result = {"total_tasks": 3, "reviewed": 1, "coverage_pct": 33,
                  "unreviewed": 2,
                  "unreviewed_tasks": ["FIX-900", "FIX-901"]}
        with redirect_stdout(io.StringIO()) as out:
            count = health_review_sections.section_22_review_coverage(
                lambda: result)
        text = out.getvalue()
        self.assertEqual(count, 0)          # WARN never counts under a scope
        self.assertIn("Product code tasks（全量）: 3", text)
        self.assertIn("Coverage（全量）: 33%", text)
        self.assertIn("FIX-901", text)
        self.assertNotIn("FIX-900", text)


class ReleaseScopeRealProducerTests(unittest.TestCase):
    """Review R5 N-6: the text coupling is pinned against the REAL producers.

    Hand-written strings stay in the other classes; these two run the actual
    upstream functions on temp fixtures, so a wording change upstream turns
    red instead of silently falling back to first-token attribution.
    """

    def _scope(self, task_ids=("FIX-901",), unit_ids=()):
        return release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, task_ids=frozenset(task_ids),
            unit_ids=frozenset(unit_ids),
            source={"task_source": "task_table"})

    def test_real_check_change_triage_aggregate_is_rebuilt_for_this_release(self):
        from checks import triage_domain as td

        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            (governance_dir / "plan-tracker.md").write_text(
                "# Plan\n\n### 优先级一览\n\n"
                "| 优先级 | ID | 事项 | 依赖 |\n"
                "|---|---|---|---|\n"
                "| P1 | AUDIT-100 | a | — |\n"
                "| P1 | FIX-901 | b | — |\n",
                encoding="utf-8")
            (governance_dir / "evidence-log.md").write_text(
                "# Evidence\n\n"
                "| EVD | TaskID | Type | Description | Basis | Location | "
                "EntryMethod | Date | Gate | Notes |\n"
                "|---|---|---|---|---|---|---|---|---|---|\n"
                "| EVD-1 | AUDIT-100 | 实现 | d | f | skills/x.py | manual | "
                "2026-09-01 | G1 | n |\n"
                "| EVD-2 | FIX-901 | 实现 | d | f | skills/y.py | manual | "
                "2026-09-01 | G1 | n |\n",
                encoding="utf-8")
            result = td.check_change_triage(
                root=tmp, governance_dir=governance_dir,
                verify_path=INFRA / "verify_workflow.py")
        self.assertEqual(result["tasks_without_record"],
                         ["AUDIT-100", "FIX-901"])
        raw = [issue for issue in result["issues"]
               if "no triage record: " in issue]
        self.assertEqual(len(raw), 1)
        self.assertIn("AUDIT-100, FIX-901", raw[0])
        narrowed = self._scope().narrow("32", result)
        rebuilt = [issue for issue in narrowed["issues"]
                   if "no triage record: " in issue]
        self.assertEqual(len(rebuilt), 1)
        self.assertIn("no triage record: FIX-901 (MUST", rebuilt[0])
        self.assertNotIn("AUDIT-100", rebuilt[0])

    def _valid_units_with_bad_observation(self):
        import loop_workflow

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        governance_dir = root / ".governance"
        governance_dir.mkdir()
        for unit_id in ("REL-A", "REL-B"):
            loop_workflow.start(root, unit_id=unit_id, goal="g",
                                 acceptance="a", tier="inner")
        runtime = governance_dir / "flow-unit-runtime.json"
        state = json.loads(runtime.read_text(encoding="utf-8"))
        for unit in state["flow_units"]:
            if unit["flow_unit_id"] != "REL-B":
                continue
            unit["gate_history"] = [{
                "gate": "G6", "tier": "inner", "iteration": 0,
                "result": "APPROVED",
                "evidence_ref": "loop-evidence/not-a-hash.json",
                "actor": "acceptance-command", "cas_version": 0,
                "decision": "advance",
            }]
            unit["gate_state"]["last_result"] = "APPROVED"
            unit["loop_state"]["last_gate_result"] = "APPROVED"
        runtime.write_text(json.dumps(state, ensure_ascii=False, indent=4)
                           + "\n", encoding="utf-8")
        return root

    def test_real_receipt_issues_unit_shape_is_attributed_by_unit(self):
        from checks.loop_receipts import receipt_issues

        root = self._valid_units_with_bad_observation()
        details = [{"type": "loop_receipt", "detail": issue}
                   for issue in receipt_issues(root)]
        self.assertEqual(len(details), 1)
        self.assertTrue(details[0]["detail"].startswith("REL-B G6 #0: "),
                        details)
        kept = self._scope(unit_ids=("REL-B",)).narrow("3", details)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["detail"], details[0]["detail"])
        dropped = self._scope(unit_ids=("REL-A",)).narrow("3", details)
        self.assertEqual(dropped, [])

    def test_real_receipt_issues_global_failure_stays_no_conclusion(self):
        import loop_workflow
        from checks.loop_receipts import receipt_issues

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        governance_dir = root / ".governance"
        governance_dir.mkdir()
        loop_workflow.start(root, unit_id="REL-A", goal="g",
                            acceptance="a", tier="inner")
        runtime = governance_dir / "flow-unit-runtime.json"
        state = json.loads(runtime.read_text(encoding="utf-8"))
        # Completed without an evidenced exit: the v2 validator refuses the
        # payload, so receipt_issues returns its global failure string — the
        # real producer of the "cannot name a unit" entry.
        state["flow_units"][0]["runtime_status"] = "completed"
        runtime.write_text(json.dumps(state, ensure_ascii=False, indent=4)
                           + "\n", encoding="utf-8")
        raw = receipt_issues(root)
        self.assertEqual(len(raw), 1)
        self.assertIn("completion requires an evidenced exit", raw[0])
        details = [{"type": "loop_receipt", "detail": issue} for issue in raw]
        narrowed = self._scope(unit_ids=("REL-A",)).narrow("3", details)
        self.assertEqual(len(narrowed), 1)
        self.assertTrue(narrowed[0].get("no_conclusion"))


if __name__ == "__main__":
    unittest.main()
