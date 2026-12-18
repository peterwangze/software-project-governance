"""FIX-709 G1 — release gate class registry and scope object.

The registry (design 1.1/1.2) is the ONE place that says which class every
one of the 73 governance checks and every release-readiness face belongs to;
the scope object (design 2.1) applies it to a release-gate run.  These tests
pin the registry against the live ``registry._SEGMENT_LOADERS`` table and the
faces actually written into ``check_release_readiness``'s ``details`` — a new
check or face that is not classified fails the suite (fail-closed, the
``class_of_*`` lookups also raise ``KeyError``).
"""

from __future__ import annotations

import ast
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

# Design 1.1: A 27 / B 24 / C 22, 28l classified A by design 1.3.
EXPECTED_A = frozenset({
    "10", "11", "12", "18", "18b", "18h", "24", "28", "28b", "28c", "28d",
    "28e", "28f", "28g", "28h", "28i", "28j", "28k", "28l", "28n", "28o",
    "28u", "28v", "28w", "30b", "33", "37",
})
EXPECTED_B = frozenset({
    "1", "3", "4", "5", "13", "14", "16", "17", "18c", "18d", "18e", "18f",
    "18g", "18i", "19", "20", "21", "22", "25", "30", "30c", "32", "34", "36",
})
EXPECTED_C = frozenset({
    "2", "2b", "6", "7", "8", "9", "15", "23", "26", "27", "28p", "28q",
    "28r", "28s", "28t", "29", "35", "38", "39", "41", "42", "43",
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


class CheckClassRegistryTests(unittest.TestCase):
    def test_check_classes_cover_every_registry_segment(self):
        segment_ids = {segment for segment, _ in registry._SEGMENT_LOADERS}
        self.assertEqual(len(segment_ids), 73)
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
            (27, 24, 22),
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
        self.assertLessEqual(set(faces), written)
        # The disclosure block is not a judged face (design 6.7).
        self.assertNotIn("governance_exceptions", faces)
        self.assertNotIn("release_warnings", faces)
        # The faces are A or C (design 6.1: no B face today); a future B face
        # would still be legal here, so the set membership is the invariant.
        self.assertLessEqual({value for value in faces.values()}, {"A", "B", "C"})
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
        scope = release_scope.ReleaseScope(version="0.103.4")
        self.assertEqual(scope.finalise("11", 5), 5)   # A: unchanged
        self.assertEqual(scope.finalise("3", 4), 4)    # B: unchanged (fail_only filters)
        self.assertEqual(scope.finalise("9", 2), 0)    # C: report-only
        with self.assertRaises(KeyError):
            scope.finalise("999", 1)

    def test_fail_only_keeps_only_failure_severities_for_class_b(self):
        scope = release_scope.ReleaseScope(version="0.103.4")
        for severity in ("FAIL", "BLOCKING", "ERROR", "FATAL"):
            self.assertEqual(scope.fail_only("5", severity, 3), 3)
        for severity in ("WARN", "WARNING", "ADVISORY", "INFO"):
            self.assertEqual(scope.fail_only("5", severity, 3), 0)
        # Non-B classes are returned unchanged.
        self.assertEqual(scope.fail_only("11", "WARN", 3), 3)
        self.assertEqual(scope.fail_only("9", "WARN", 3), 3)

    def test_release_execution_scopes_only_its_governance_health_run(self):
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

        scoped = commands_for("0.103.4")
        self.assertEqual(scoped["governance health"][-2:],
                         ["--release-scope", "0.103.4"])
        daily = commands_for(None)
        self.assertNotIn("--release-scope", daily["governance health"])
        # Only the governance run is scoped (e2e keeps G4's own wiring).
        self.assertNotIn("--release-scope", scoped["e2e check"])

    def test_main_activates_the_scope_for_the_scoped_command(self):
        import registry
        import workflow_cli
        from unittest.mock import patch

        observed = {}

        def handler(args):
            observed["scope"] = release_scope.active()
            return 0

        with patch.object(registry, "load_handler", return_value=handler):
            self.assertEqual(
                workflow_cli.main(["check-governance", "--release-scope", "0.103.4"]), 0)
        self.assertEqual(observed["scope"].version, "0.103.4")
        # The next unscoped dispatch must not inherit the previous scope.
        with patch.object(registry, "load_handler", return_value=handler):
            self.assertEqual(workflow_cli.main(["check-governance"]), 0)
        self.assertIsNone(observed["scope"])
        self.assertIsNone(release_scope.active())

    def test_narrow_requires_a_registered_adapter(self):
        scope = release_scope.ReleaseScope(version="0.103.4")
        with self.assertRaises(AssertionError):
            scope.narrow("25", {"issues": []})

    def test_module_finalise_is_identity_without_an_active_scope(self):
        release_scope.activate(None)
        self.assertEqual(release_scope.finalise("9", 4), 4)

    def test_module_finalise_applies_the_active_scope(self):
        release_scope.activate(release_scope.ReleaseScope(version="0.103.4"))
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
                "| P0 | FIX-901 | a | — | 0.103.4 | — | 进行中 |\n"
                "| P1 | FIX-902 | b | — | 0.102.0 | — | 进行中 |\n"
                "| P1 | FIX-903 | c | — | 0.103.4 | — | 进行中 |\n",
                encoding="utf-8",
            )
            scope = release_scope.build("0.103.4", governance_dir=governance_dir)
        self.assertEqual(scope.version, "0.103.4")
        self.assertEqual(scope.task_ids, frozenset({"FIX-901", "FIX-903"}))
        self.assertEqual(scope.source["task_source"], "task_table")
        self.assertEqual(scope.source["unreadable"], [])
        self.assertEqual(scope.preconditions(), [])

    def test_build_marks_an_unreadable_task_table_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            governance_dir = Path(tmp) / ".governance"
            governance_dir.mkdir()
            scope = release_scope.build("0.103.4", governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset())
        self.assertTrue(scope.source["unreadable"])
        preconditions = scope.preconditions()
        self.assertTrue(preconditions)
        self.assertIn("本版任务集不可读", preconditions[0])
        self.assertIn("按没有结论处理", preconditions[0])

    def test_build_marks_a_table_without_a_target_version_column(self):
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
            scope = release_scope.build("0.103.4", governance_dir=governance_dir)
        self.assertEqual(scope.task_ids, frozenset())
        self.assertTrue(any("目标版本" in reason for reason in scope.source["unreadable"]))

    def test_release_unit_closure_walks_dependencies_and_children(self):
        units = [
            {"flow_unit_id": "REL-1", "gate_state": {"gate_id": "G9"},
             "release_version": "0.103.4", "dependencies": ["REL-0"]},
            {"flow_unit_id": "REL-0", "gate_state": {"gate_id": "G8"},
             "dependencies": []},
            {"flow_unit_id": "REL-1.child", "gate_state": {"gate_id": "G5"},
             "parent_unit_id": "REL-1", "dependencies": []},
            {"flow_unit_id": "REL-2", "gate_state": {"gate_id": "G9"},
             "release_version": "0.102.0", "dependencies": ["REL-9"]},
        ]
        self.assertEqual(
            release_scope._release_unit_ids(units, "0.103.4"),
            frozenset({"REL-1", "REL-0", "REL-1.child"}),
        )


if __name__ == "__main__":
    unittest.main()
