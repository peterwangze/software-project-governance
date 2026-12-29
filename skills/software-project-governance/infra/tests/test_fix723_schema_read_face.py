"""FIX-723: Check 30's goal-line read face shares the declarative schema gate;
oversized integers report their leaf path with bounded diagnostic text."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import goal_bridge as gb  # noqa: E402
from checks import review_domain  # noqa: E402

TASK = "FIX-901"


def _artifact_data(task_ref=TASK):
    return {
        "goal_id": "goal-fix723",
        "task_ref": task_ref,
        "state": "RUNNING",
        "revision": 1,
        "path_state": {},
    }


def _write_artifact(gov, data, name="goal-fix723.json"):
    base = Path(gov) / "goal-bridge"
    base.mkdir(parents=True, exist_ok=True)
    path = base / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class Check30SchemaReadFaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="fix723-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)

    def test_check30_reader_uses_the_load_boundary_schema_gate(self):
        data = _artifact_data()
        data["budget_config"] = {"tokens": {"limit": "bad"}}
        path = _write_artifact(self.gov, data)
        shape = gb._goal_artifact_shape_problem(data)
        self.assertIsNotNone(shape)
        self.assertEqual("budget_config['tokens'].limit", shape[0])
        loaded, error = gb._load_artifact(
            path, data["goal_id"], gb.DEFAULT_BUDGET_CONFIG)
        self.assertIsNone(loaded)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, error.get("code"), error)
        self.assertIn(shape[0], str(error.get("detail") or ""))

        with mock.patch.object(
                gb, "_goal_artifact_shape_problem",
                wraps=gb._goal_artifact_shape_problem) as spy:
            artifacts, unreadable = review_domain._goal_line_artifacts(
                self.gov / "goal-bridge")
        self.assertTrue(spy.called)
        self.assertEqual([], artifacts)
        self.assertEqual(1, len(unreadable), unreadable)
        unreadable_path, exc, task_ref = unreadable[0]
        self.assertEqual(path, unreadable_path)
        self.assertEqual(TASK, task_ref)
        self.assertIn("goal artifact shape invalid", str(exc))
        self.assertIn(shape[0], str(exc))

        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov))
        errors = [item for item in violations
                  if str(path) in str(item.get("reason") or "")
                  and "没有结论" in str(item.get("reason") or "")]
        self.assertEqual(1, len(errors), violations)
        self.assertIn(shape[0], errors[0]["reason"])

    def test_check30_schema_invalid_artifact_keeps_scope_attribution(self):
        data = _artifact_data(task_ref="FIX-902")
        data["budget_config"] = {"tokens": {"limit": "bad"}}
        path = _write_artifact(
            self.gov, data, name="goal-FIX-902-broken.json")
        scoped, _d, _s = review_domain._review_limit_path_face(
            self.gov, task_ids=["FIX-901"])
        self.assertEqual(
            [], [item for item in scoped
                 if str(path) in str(item.get("reason") or "")],
            scoped)
        unscoped, _d, _s = review_domain._review_limit_path_face(self.gov)
        errors = [item for item in unscoped
                  if str(path) in str(item.get("reason") or "")
                  and "没有结论" in str(item.get("reason") or "")]
        self.assertEqual(1, len(errors), unscoped)

    def test_validate_line_path_state_remains_the_consumer_compat_face(self):
        # line_pending is the schema's consumer-validated special subtree;
        # Check 30 still rejects a non-object marker as unreadable.
        data = _artifact_data()
        data["path_state"] = {"line_pending": []}
        path = _write_artifact(self.gov, data)
        artifacts, unreadable = review_domain._goal_line_artifacts(
            self.gov / "goal-bridge")
        self.assertEqual([], artifacts)
        self.assertEqual(1, len(unreadable), unreadable)
        self.assertEqual(path, unreadable[0][0])
        self.assertIn("line_pending", str(unreadable[0][1]))


class OversizedIntegerSchemaDiagnosticTests(unittest.TestCase):
    def test_validator_gives_leaf_location_with_bounded_text(self):
        huge = 10 ** 5000

        def set_limit(data):
            data["budget_config"] = {"tokens": {"limit": huge}}

        def set_state(data):
            data["state"] = huge

        def set_negative_revision(data):
            data["revision"] = -huge

        def set_nested_value(data):
            data["usage_source"] = {"tokens": huge}

        cases = (
            ("budget-limit", set_limit,
             "budget_config['tokens'].limit", "bits"),
            ("state-enum", set_state, "state", "bits"),
            ("negative-revision", set_negative_revision, "revision", "bits"),
            ("usage-source-value", set_nested_value, "usage_source['tokens']",
             "got int"),
        )
        for label, mutate, expected_field, marker in cases:
            with self.subTest(case=label):
                data = _artifact_data()
                mutate(data)
                problem = gb._goal_artifact_shape_problem(data)
                self.assertIsNotNone(problem, label)
                field, message = problem
                self.assertEqual(expected_field, field, (label, problem))
                self.assertIsInstance(message, str)
                self.assertNotIn("value cannot be validated", message)
                self.assertNotIn("Exceeds the limit", message)
                self.assertIn(marker, message)
                self.assertLess(len(message), 200, message)
                shape_error = gb._goal_artifact_shape_error(
                    data, "goal-fix723.json")
                self.assertIn(expected_field,
                              str(shape_error.get("detail") or ""))
                self.assertLess(len(str(shape_error.get("detail") or "")),
                                300)

    def test_schema_problem_never_falls_back_to_root_for_oversized_int(self):
        huge = 10 ** 5000
        problem = gb._schema_problem(
            {"budget_config": {"tokens": {"limit": huge}}})
        self.assertIsNotNone(problem)
        self.assertEqual("budget_config['tokens'].limit", problem[0])
        self.assertNotEqual("$", problem[0])
        self.assertIn("bits", problem[1])

    def test_validate_goal_artifact_for_write_reports_leaf_for_huge_int(self):
        data = _artifact_data()
        data["budget_config"] = {"tokens": {"limit": 10 ** 5000}}
        with self.assertRaises(gb.GoalFieldError) as raised:
            gb._validate_goal_artifact_for_write(data, "goal-fix723.json")
        self.assertEqual("budget_config['tokens'].limit",
                         raised.exception.field)
        self.assertIn("bits", raised.exception.reason)


if __name__ == "__main__":
    unittest.main()
