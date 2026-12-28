"""FIX-709 — the release gate's task scope reaches Check 30's V7 path face.

The release gate narrows its task set before Check 30 runs; that filtered set
travels as ``scope_task_ids`` and reaches the V7 face through
``_review_limit_path_face(..., task_ids=...)`` (K2 design line 190).  Scope
only narrows the SCAN — it never relaxes a rule (FIX-709): the in-scope task
is still judged by the same V7/V1-V6 rules.

MG1R2 adds the two scope-boundary regressions: an empty filtered ordinary
sequence must still run the independently sourced V7 face (MG1-F1), and a
damaged path state that is attributable to an out-of-scope task must not
block this version (MG1-F2).
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

TASKS = ("FIX-901", "FIX-902")


def _project():
    root = Path(tempfile.mkdtemp(prefix="fix709-v7-"))
    gov = root / ".governance"
    gov.mkdir()
    return root, gov


def _write_reviews(gov, rows):
    """Write ``review_recorded`` events: rows are (task, round, verdict, gate)."""
    from authority_ledger import LedgerWriter
    writer = LedgerWriter(gov, actor="review_record")
    batch = []
    for task, rnd, verdict, gate in rows:
        payload = {
            "review_id": "REVIEW-{0}-R{1}".format(task, rnd),
            "task_id": task, "round": rnd, "verdict": verdict,
            "reviewer": "Code Reviewer", "report_path": "report.md",
            "report_sha256": "0" * 64, "commit": "git:unavailable",
            "worktree": "clean", "bindings": [], "scope": "full",
            "loop_binding": {
                "unit": task, "gate": gate, "iteration": 0, "attempt": rnd},
        }
        batch.append(("review_recorded", payload))
    if batch:
        writer.transact(batch)


def _historical_record(task):
    return {
        "path_id": "path-old",
        # Historical records are not judged; an unparseable trigger keeps the
        # pre-existing ledger window so FIX-902's V7a limit round stays R3.
        "trigger_review": "",
        "trigger_id": "tid-old",
        "switch_type": "narrow-step",
        "idea": "earlier step",
        "unresolved_findings": "finding A",
        "recorded_at": "2026-06-15",
        "stagnation_evidence": "",
    }


def _write_artifact(gov, *, goal, task_ref, pending_key, line_paths=None):
    data = {
        "goal_id": goal, "task_ref": task_ref, "state": "RUNNING",
        "revision": 3,
        "path_state": {
            "line_paths": dict(line_paths or {}), "line_path_history": {},
            "line_pending": {pending_key: {
                "trigger_id": "tid-{0}".format(task_ref),
                "trigger_review": "REVIEW-{0}-R3".format(task_ref)}},
            "line_parked": {}, "line_switch_index": {},
        },
        "transition_history": [],
    }
    base = gov / "goal-bridge"
    base.mkdir(parents=True, exist_ok=True)
    (base / "{0}.json".format(goal)).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _fixture(*, historical_902=False):
    """Two tasks, each with a V7a-detectable at-limit review line.

    With ``historical_902`` the out-of-scope FIX-902 artifact also carries a
    historical path record, so the daily path really produces its ADVISORY
    disclosure (MG1-N1).
    """
    root, gov = _project()
    rows = []
    for task in TASKS:
        rows.extend((task, rnd, "NEEDS_CHANGE", "G6") for rnd in range(4))
        line_paths = None
        if historical_902 and task == "FIX-902":
            line_paths = {"FIX-902:G6": [_historical_record("FIX-902")]}
        _write_artifact(gov, goal="goal-{0}".format(task), task_ref=task,
                        pending_key="{0}:G6".format(task),
                        line_paths=line_paths)
    _write_reviews(gov, rows)
    return root, gov


def _sequence(*tasks):
    return [
        {"id": "REVIEW-{0}-R0".format(task), "task_ref": task,
         "conclusion": "NEEDS_CHANGE", "date": "2026-12-05",
         "source_format": "machine"}
        for task in tasks
    ]


def _v7(result, task=None):
    return [v for v in result["violations"]
            if v.get("rule") == "V7"
            and (task is None or v.get("task_id") == task)]


def _add_damaged(gov, filename, *, task_ref=None, raw=None):
    base = gov / "goal-bridge"
    base.mkdir(parents=True, exist_ok=True)
    if raw is None:
        payload = {"state": "RUNNING", "path_state": {"line_paths": []}}
        if task_ref is not None:
            payload["task_ref"] = task_ref
        raw = json.dumps(payload, ensure_ascii=False)
    (base / filename).write_text(raw, encoding="utf-8")


class ReleaseScopeV7Tests(unittest.TestCase):
    def test_v7_path_face_follows_release_scope_task_ids(self):
        from checks.review_domain import check_review_closure

        root, gov = _fixture(historical_902=True)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        sequence = _sequence(*TASKS)
        completed = {task: True for task in TASKS}

        daily = check_review_closure(
            review_sequence=sequence, plan_tracker_completed=completed,
            limit_face_dir=gov)
        scoped = check_review_closure(
            review_sequence=sequence, plan_tracker_completed=completed,
            limit_face_dir=gov, scope_task_ids=frozenset({"FIX-901"}))

        # Unscoped (daily health path): the V7 face judges both tasks with the
        # stable V7a reason, and really produces FIX-902's historical
        # disclosure (positive disclosure fixture, MG1-N1).
        daily_v7 = _v7(daily)
        self.assertEqual({v["task_id"] for v in daily_v7}, set(TASKS),
                         daily["violations"])
        self.assertTrue(any("到限轮 REVIEW-FIX-901-R3" in v["reason"]
                            for v in daily_v7), daily_v7)
        self.assertTrue(any("到限轮 REVIEW-FIX-902-R3" in v["reason"]
                            for v in daily_v7), daily_v7)
        self.assertTrue(any(d.get("task") == "FIX-902"
                            and d.get("category") == "path_record_history"
                            and d.get("level") == "ADVISORY"
                            for d in daily["disclosures"]),
                        daily["disclosures"])

        # Scoped (release gate): only the in-scope task's V7 is reported;
        # the out-of-scope task and its disclosure are gone.
        scoped_v7 = _v7(scoped)
        self.assertEqual({v["task_id"] for v in scoped_v7}, {"FIX-901"},
                         scoped["violations"])
        self.assertTrue(any("到限轮 REVIEW-FIX-901-R3" in v["reason"]
                            for v in scoped_v7), scoped_v7)
        self.assertEqual(scoped["tasks_checked"], 1)
        self.assertFalse(any(v.get("task_id") == "FIX-902"
                             for v in scoped["violations"]), scoped["violations"])
        self.assertFalse(any(d.get("task") == "FIX-902"
                             for d in scoped["disclosures"]),
                         scoped["disclosures"])

        # Narrowing the scan does not change any rule on the retained task:
        # its V1-V6 findings are identical with and without the scope.
        def v1_v6(result, task):
            return [(v.get("rule"), v.get("task_id"), v.get("reason"))
                    for v in result["violations"]
                    if v.get("task_id") == task
                    and v.get("rule") != "V7"]

        daily_901 = v1_v6(daily, "FIX-901")
        scoped_901 = v1_v6(scoped, "FIX-901")
        self.assertEqual(daily_901, scoped_901)
        self.assertTrue(scoped_901, "fixture must exercise V1-V6 for FIX-901")

    def test_scoped_empty_sequence_still_runs_v7_for_in_scope_task(self):
        # MG1-F1: the ordinary sequence holds only the out-of-scope task;
        # scope filtering leaves it empty, but the independently sourced V7
        # face still contains the in-scope task's path violation.
        from checks.review_domain import check_review_closure

        root, gov = _fixture()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        sequence = _sequence("FIX-902")

        daily = check_review_closure(
            review_sequence=sequence, plan_tracker_completed={},
            limit_face_dir=gov)
        self.assertEqual({v["task_id"] for v in _v7(daily)}, set(TASKS),
                         daily["violations"])

        scoped = check_review_closure(
            review_sequence=sequence, plan_tracker_completed={},
            limit_face_dir=gov, scope_task_ids=frozenset({"FIX-901"}))
        v7 = _v7(scoped)
        self.assertEqual({v["task_id"] for v in v7}, {"FIX-901"},
                         scoped["violations"])
        self.assertTrue(any("到限轮 REVIEW-FIX-901-R3" in v["reason"]
                            for v in v7), v7)
        self.assertEqual(scoped["tasks_checked"], 0)
        self.assertFalse(any(v.get("task_id") == "FIX-902"
                             for v in scoped["violations"]),
                         scoped["violations"])
        self.assertEqual(scoped["verdict"], "FAIL", scoped["reason"])

    def test_scoped_empty_sequence_without_in_scope_evidence_stays_no_verdict(self):
        # MG1-F1 negative contrast: daily sees FIX-902's path violation, but a
        # FIX-901 scope has no judgeable evidence -> no failure is invented.
        from checks.review_domain import check_review_closure

        root, gov = _project()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _write_reviews(gov, [("FIX-902", rnd, "NEEDS_CHANGE", "G6")
                             for rnd in range(4)])
        _write_artifact(gov, goal="goal-FIX-902", task_ref="FIX-902",
                        pending_key="FIX-902:G6")
        sequence = _sequence("FIX-902")

        daily = check_review_closure(
            review_sequence=sequence, plan_tracker_completed={},
            limit_face_dir=gov)
        self.assertEqual({v["task_id"] for v in _v7(daily)}, {"FIX-902"},
                         daily["violations"])

        scoped = check_review_closure(
            review_sequence=sequence, plan_tracker_completed={},
            limit_face_dir=gov, scope_task_ids=frozenset({"FIX-901"}))
        self.assertEqual(scoped["verdict"], "no-verdict", scoped["reason"])
        self.assertEqual(scoped["violations"], [], scoped["violations"])
        self.assertEqual(scoped["tasks_checked"], 0)

    def test_empty_sequence_boundaries_keep_daily_and_fixture_behavior(self):
        # MG1-F1 boundaries: no scope keeps the daily convention; no path
        # directory keeps the existing fixture behavior.
        from checks.review_domain import check_review_closure

        root, gov = _fixture()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        daily_empty = check_review_closure(
            review_sequence=[], plan_tracker_completed={},
            limit_face_dir=gov)
        self.assertEqual(daily_empty["verdict"], "no-verdict",
                         daily_empty["reason"])
        self.assertEqual(daily_empty["violations"], [],
                         daily_empty["violations"])

        no_dir = check_review_closure(
            review_sequence=_sequence("FIX-902"), plan_tracker_completed={},
            scope_task_ids=frozenset({"FIX-901"}))
        self.assertEqual(no_dir["verdict"], "no-verdict", no_dir["reason"])
        self.assertEqual(no_dir["violations"], [], no_dir["violations"])

    def test_damaged_path_state_is_attributed_before_scope_filter(self):
        # MG1-F2: attributable damage is filtered by task scope; in-scope or
        # unattributable damage stays an explicit no-conclusion error; the
        # unscoped daily call keeps full judgment.
        from checks.review_domain import check_review_closure

        def run(filename, *, task_ref=None, raw=None, scope=frozenset({"FIX-901"})):
            root, gov = _project()
            self.addCleanup(shutil.rmtree, root, ignore_errors=True)
            _add_damaged(gov, filename, task_ref=task_ref, raw=raw)
            kwargs = {"review_sequence": _sequence("FIX-901"),
                      "plan_tracker_completed": {}, "limit_face_dir": gov}
            if scope is not None:
                kwargs["scope_task_ids"] = scope
            return check_review_closure(**kwargs)

        def errors_for(result, filename):
            return [v for v in _v7(result)
                    if filename in v.get("reason", "")]

        # 1. Out-of-scope attributable damage is excluded by the scope.
        outside = run("goal-FIX-902-broken.json", task_ref="FIX-902")
        self.assertEqual(errors_for(outside, "goal-FIX-902-broken.json"), [],
                         outside["violations"])
        self.assertEqual(_v7(outside), [], outside["violations"])

        # 2. In-scope attributable damage still fails with the ERROR marker.
        inside = run("goal-FIX-901-broken.json", task_ref="FIX-901")
        inside_errors = errors_for(inside, "goal-FIX-901-broken.json")
        self.assertEqual(len(inside_errors), 1, inside["violations"])
        self.assertIn("没有结论", inside_errors[0]["reason"])
        self.assertEqual(inside["verdict"], "FAIL", inside["reason"])

        # 3. Unattributable inputs keep an explicit no-conclusion error:
        #    unparseable JSON and a JSON object with no task attribution.
        unparseable = run("goal-unparseable.json", raw="{not json")
        unparseable_errors = errors_for(unparseable, "goal-unparseable.json")
        self.assertEqual(len(unparseable_errors), 1, unparseable["violations"])
        self.assertIn("没有结论", unparseable_errors[0]["reason"])

        anonymous = run("goal-anonymous-broken.json", task_ref=None)
        anonymous_errors = errors_for(anonymous, "goal-anonymous-broken.json")
        self.assertEqual(len(anonymous_errors), 1, anonymous["violations"])
        self.assertIn("没有结论", anonymous_errors[0]["reason"])

        # 4. Unscoped (daily) keeps full judgment: FIX-902's damage is reported.
        unscoped = run("goal-FIX-902-broken.json", task_ref="FIX-902",
                       scope=None)
        unscoped_errors = errors_for(unscoped, "goal-FIX-902-broken.json")
        self.assertEqual(len(unscoped_errors), 1, unscoped["violations"])
        self.assertIn("没有结论", unscoped_errors[0]["reason"])


if __name__ == "__main__":
    unittest.main()
