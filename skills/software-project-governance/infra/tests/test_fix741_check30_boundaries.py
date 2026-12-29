"""FIX-741 — Check 30 V7 known-boundary disposition (red-then-green guards).

0.103.4 signoff/CHANGELOG (FIX-690) listed seven known boundaries of the
review-fuse check (Check 30 V7).  FIX-741 evaluates each one:

  TIGHTENED
    1. Parked re-entry verification was narrower than the registration
       entry: DEC rows now go through the shared ``verify_user_decision``
       (including the goal/task scope or continue-direction content rule),
       EVD rows use the shared hot+archived lookup, and every newly cited
       DEC/EVD must verify (the entry rejects a batch with any bad id).
    2. Naive timestamps are interpreted with the event-date local rules and
       DST folds/gaps fail closed instead of using the read-time host offset.
    3. An unreadable artifact whose parsed ``task_ref`` is known is
       attributed to that task instead of reporting a global empty task id.
    4. DEC new-information content scope is checked (same rule as the entry).
    5. Task-level V7d demands the parking record as soon as the third counted
       switch row exists and the window has reached a limit — matching the
       writer that appends the parking row in the same write as the third
       path row (a recorded park + new-information re-entry keeps the normal
       new-limit window).
    6. Identical V7 violations from multiple RUNNING goals of one task are
       deduplicated (distinct lines/findings stay reported).

  ACCEPTED (documented with reason and detection boundary in
  ``checks/review_domain.py``'s FIX-741 boundary block)
    - Boundary 1 residual: V7d only audits re-entry records still present in
      ``line_paths`` / ``transition_history`` (archived or history-pruned
      segments are skipped), and handoff trigger binding / path_id uniqueness
      remain entry-only checks; the registration entry remains the write
      gate (V7b still validates fields and idea dedupe).
    - Boundary 2 residual: ordering still needs the park/switch entries in
      ``transition_history`` (truncated to the last 100 entries) and a
      parseable ledger timestamp; unprovable order reports no violation.
    - Boundary 3 residual: unparseable/unattributed goal artifacts cannot be
      attributed and still report an explicit 「没有结论」 global ERROR.
    - Boundary 4 residual: the prose of a cited EVD row is not semantically
      judged — row-id existence is the mechanical boundary, so a
      coordinator-written evidence row can unpark a line.
    - Boundary 5 residual: the goal-level line parks only when the new path
      reaches a limit again (or the fourth registration is refused); three
      accepted switches alone are legal until then.
    - Boundary 7: a BLOCKED goal without a handoff whose review line ends in
      a BLOCKED round is outside V7 (V7 judges RUNNING goals; a BLOCKED goal
      is stopped until an authorized resume returns it to RUNNING).
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

def _project():
    root = Path(tempfile.mkdtemp(prefix="fix741-v7-"))
    gov = root / ".governance"
    gov.mkdir()
    return root, gov


def _write_reviews(gov, rows, *, now=None):
    """Write ``review_recorded`` events: rows are (task, round, verdict, gate)."""
    from authority_ledger import LedgerWriter
    writer = LedgerWriter(gov, actor="review_record", now_fn=now)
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


def _path_state(**overrides):
    state = {"line_paths": {}, "line_path_history": {}, "line_pending": {},
             "line_parked": {}, "line_switch_index": {}}
    state.update(overrides)
    return state


def _write_artifact(gov, *, goal="goal-1", task_ref="T1", path_state=None,
                    history=None, state="RUNNING", revision=3):
    data = {
        "goal_id": goal, "task_ref": task_ref, "state": state,
        "revision": revision,
        "path_state": path_state or _path_state(),
        "transition_history": list(history or []),
    }
    base = gov / "goal-bridge"
    base.mkdir(parents=True, exist_ok=True)
    (base / "{0}.json".format(goal)).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _line_record(path_id, trigger_review, *, switch_type="narrow-step",
                 idea="try a smaller step", unresolved="finding A",
                 trigger_id="tid", recorded_at="2026-06-15T10:00:00",
                 stagnation_evidence=""):
    return {
        "path_id": path_id, "trigger_review": trigger_review,
        "trigger_id": trigger_id, "switch_type": switch_type,
        "idea": idea, "unresolved_findings": unresolved,
        "recorded_at": recorded_at,
        "stagnation_evidence": stagnation_evidence,
    }


def _task_row(evd, task, kind="换路径", *, trigger_id="tid",
              trigger_review="REVIEW-T1-R3", switch_type="narrow-step",
              line="record_only", unresolved="finding A",
              date="2026-06-15", description="desc", machine_tail=""):
    marker = ("path-switch evidence: trigger_id={0}; trigger_review={1}; "
              "switch_type={2}; line={3}; unresolved_findings={4}".format(
                  trigger_id, trigger_review, switch_type, line, unresolved))
    return ("| {0} | {1} | {2} | {3} | 事实依据 {4}{5} | - | coordinator "
            "| {6} | G6 | 已登记 |\n".format(
                evd, task, kind, description, marker, machine_tail, date))


def _patch_path_effective(day):
    from checks import review_fuse
    return mock.patch.object(review_fuse, "PATH_RECORD_EFFECTIVE_DATE", day)


def _decision_log(gov, *, dec_id, decider, content):
    (gov / "decision-log.md").write_text(
        "# 当前项目决策记录\n\n"
        "| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| {0} | 2026-12-19 | {1} | {2} | 事实依据 |\n".format(
            dec_id, decider, content),
        encoding="utf-8")


def _face(gov):
    from checks import review_domain
    return review_domain._review_limit_path_face(gov)


def _reentry_state(evidence_text):
    prior = _line_record(
        "path-1", "REVIEW-T1-R0", stagnation_evidence="EVD-1 cited")
    reentry = _line_record(
        "path-2", "REVIEW-T1-R0", switch_type="probe-prototype",
        idea="probe first", trigger_id="tid-new",
        stagnation_evidence=evidence_text)
    history = [
        {"trigger": "line_review_parked", "line_key": "T1:G6",
         "at": "2026-12-10T10:00:00+00:00", "trigger_id": "tid"},
        {"trigger": "line_path_switch", "line_key": "T1:G6",
         "at": "2026-12-10T12:00:00+00:00", "trigger_id": "tid-new",
         "trigger_review": "REVIEW-T1-R0"},
    ]
    return _path_state(line_paths={"T1:G6": [prior, reentry]}), history


class Boundary1And4NewInformationTests(unittest.TestCase):
    """Boundary 1/4 — re-entry verification matches the entry verifiers."""

    def test_dec_content_must_name_goal_task_or_continue_direction(self):
        root, gov = _project()
        _decision_log(gov, dec_id="DEC-880", decider="用户",
                      content="同意另一个版本的时间安排")
        path_state, history = _reentry_state("DEC-880 cited")
        _write_artifact(gov, path_state=path_state, history=history)
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = _face(gov)
        new_info = [v for v in violations
                    if "没有新的 DEC/EVD" in v["reason"]]
        self.assertEqual(len(new_info), 1, violations)
        self.assertIn("DEC-880", new_info[0]["reason"])
        self.assertIn("does not name this goal/task",
                      new_info[0]["reason"])

    def test_dec_with_matching_scope_passes(self):
        root, gov = _project()
        _decision_log(gov, dec_id="DEC-881", decider="用户",
                      content="继续 goal-1 的路线，允许重新登记")
        path_state, history = _reentry_state("DEC-881 cited")
        _write_artifact(gov, path_state=path_state, history=history)
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if v["rule"] == "V7"], [], violations)

    def test_every_new_id_must_verify(self):
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            "| EVD-900 | T1 | 实现 | new fact | 事实依据 | - | coordinator "
            "| 2026-12-10 | G6 | 已登记 |\n", encoding="utf-8")
        path_state, history = _reentry_state("EVD-900 and EVD-901 cited")
        _write_artifact(gov, path_state=path_state, history=history)
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = _face(gov)
        new_info = [v for v in violations
                    if "没有新的 DEC/EVD" in v["reason"]]
        self.assertEqual(len(new_info), 1, violations)
        self.assertIn("EVD-901", new_info[0]["reason"])

    def test_accepted_evidence_prose_is_not_judged(self):
        # Accepted boundary 4: a real coordinator-written EVD row unlocks the
        # line even when its prose says nothing about the line/task.
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            "| EVD-902 | T-UNRELATED | 记录 | unrelated prose | 事实依据 | - "
            "| coordinator | 2026-12-10 | G6 | 已登记 |\n", encoding="utf-8")
        path_state, history = _reentry_state("EVD-902 cited")
        _write_artifact(gov, path_state=path_state, history=history)
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if v["rule"] == "V7"], [], violations)


class Boundary2TimezoneTests(unittest.TestCase):
    """Boundary 2 — event-date local rules + DST fail-closed."""

    def _fixed_offset(self, hours, minutes=0):
        offset = timedelta(hours=hours, minutes=minutes)

        def helper(value):
            wall = value.replace(tzinfo=None, fold=0)
            return (wall.replace(
                tzinfo=timezone(offset)).astimezone(timezone.utc),)
        return helper

    def test_naive_timestamp_uses_event_date_local_rules(self):
        from checks import review_domain
        import goal_bridge as gb
        # A synthetic +13:45 event-date offset cannot coincide with the test
        # host's own offset, so the read-time-offset implementation is red.
        with mock.patch.object(
                gb, "_goal_local_naive_instants",
                self._fixed_offset(13, 45), create=True):
            stamp = review_domain._review_timestamp("2026-07-01T12:00:00")
        self.assertEqual(
            datetime(2026, 6, 30, 22, 15, tzinfo=timezone.utc), stamp)

    def test_dst_fold_and_gap_cannot_prove_order(self):
        from checks import review_domain
        import goal_bridge as gb
        fold = (datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
                datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc))
        with mock.patch.object(gb, "_goal_local_naive_instants",
                               lambda value: fold, create=True):
            self.assertIsNone(
                review_domain._review_timestamp("2026-11-01T01:30:00"))
        with mock.patch.object(gb, "_goal_local_naive_instants",
                               lambda value: (), create=True):
            self.assertIsNone(
                review_domain._review_timestamp("2026-03-08T02:30:00"))

    def test_ambiguous_park_time_does_not_report_a_bypass(self):
        root, gov = _project()
        _write_reviews(
            gov, [("T1", 0, "NEEDS_CHANGE", "G6")],
            now=lambda: datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc))
        _write_artifact(gov, path_state=_path_state(
            line_parked={"T1:G6": {
                "trigger_id": "tid",
                "parked_at": "2026-11-01T01:30:00",
                "handoff": {"handoff_id": "h1",
                            "trigger_review": "REVIEW-T1-R0"}}}),
            history=[
                {"trigger": "line_review_parked", "line_key": "T1:G6",
                 "at": "2026-11-01T01:30:00", "trigger_id": "tid"}])
        fold = (datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
                datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc))
        import goal_bridge as gb
        with _patch_path_effective(None), mock.patch.object(
                gb, "_goal_local_naive_instants",
                lambda value: fold, create=True):
            violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if "停放之后" in v["reason"]], [],
            violations)


class Boundary3UnreadableArtifactTests(unittest.TestCase):
    """Boundary 3 — known task_ref attribution; unattributable stays global."""

    def test_attributable_unreadable_artifact_gets_its_task_id(self):
        root, gov = _project()
        base = gov / "goal-bridge"
        base.mkdir(parents=True)
        (base / "broken.json").write_text(json.dumps({
            "task_ref": "T1", "state": "RUNNING",
            "path_state": {"line_paths": []}}), encoding="utf-8")
        violations, _disclosures, _suppressed = _face(gov)
        errors = [v for v in violations if "broken.json" in v["reason"]]
        self.assertEqual(len(errors), 1, violations)
        self.assertEqual("T1", errors[0]["task_id"])
        self.assertIn("没有结论", errors[0]["reason"])

    def test_unparseable_artifact_stays_global_no_conclusion(self):
        root, gov = _project()
        base = gov / "goal-bridge"
        base.mkdir(parents=True)
        (base / "unparseable.json").write_text("{not json", encoding="utf-8")
        violations, _disclosures, _suppressed = _face(gov)
        errors = [v for v in violations if "unparseable.json" in v["reason"]]
        self.assertEqual(len(errors), 1, violations)
        self.assertEqual("", errors[0]["task_id"])
        self.assertIn("没有结论", errors[0]["reason"])


class Boundary5ParkTimingTests(unittest.TestCase):
    """Boundary 5 — task-level park timing matches the same-write writer."""

    def test_task_line_third_switch_requires_a_park_row(self):
        root, gov = _project()
        # R3/R7/R11 are the limit rounds of the three path segments; R12 is
        # the first review of the third new path.
        _write_reviews(
            gov, [("T1", rnd, "NEEDS_CHANGE", "G6")
                  for rnd in range(13)])
        rows = (
            ("EVD-1", "REVIEW-T1-R3", "narrow-step", "one"),
            ("EVD-2", "REVIEW-T1-R7", "probe-prototype", "two"),
            ("EVD-3", "REVIEW-T1-R11", "research-precedent", "three"),
        )
        (gov / "evidence-log.md").write_text(
            "".join(_task_row(evd, "T1", trigger_review=review,
                              switch_type=switch, description=desc)
                    for evd, review, switch, desc in rows),
            encoding="utf-8")
        with _patch_path_effective(datetime(2026, 1, 1).date()):
            violations, _disclosures, _suppressed = _face(gov)
        counted = [v for v in violations if "次换路径" in v["reason"]]
        self.assertEqual(len(counted), 1, violations)

    def test_task_line_park_and_new_info_reentry_stays_silent(self):
        # A recorded park + new-information re-entry is legal (the writer
        # does not append a second parking row); V7d must not demand one
        # until a new limit.
        root, gov = _project()
        _write_reviews(
            gov, [("T1", rnd, "NEEDS_CHANGE", "G6")
                  for rnd in range(13)])
        tail = (" （机器写入：governance-store evidence-append "
                "op-{0}；schema v1）")
        op_park = "a" * 32
        op_reenter = "b" * 32
        text = "".join((
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R3",
                      switch_type="narrow-step", description="one"),
            _task_row("EVD-2", "T1", trigger_review="REVIEW-T1-R7",
                      switch_type="probe-prototype", description="two"),
            _task_row("EVD-3", "T1", trigger_review="REVIEW-T1-R11",
                      switch_type="research-precedent", description="three",
                      machine_tail=tail.format(op_park)),
            "| EVD-4 | T1 | 换路径-停放 | parked | 事实依据"
            + tail.format(op_park) + " | - | coordinator | 2026-06-15 | "
            "G6 | 已停放 |\n",
            _task_row("EVD-5", "T1", trigger_review="REVIEW-T1-R11",
                      switch_type="swap-actor-or-tool",
                      description="引用新证据 EVD-999 再登记",
                      date="2026-06-16",
                      machine_tail=tail.format(op_reenter)),
            "| EVD-999 | T1 | 证据 | new fact | 事实依据 | - | coordinator "
            "| 2026-06-16 | G6 | 已登记 |\n",
        ))
        (gov / "evidence-log.md").write_text(text, encoding="utf-8")
        with _patch_path_effective(datetime(2026, 1, 1).date()):
            violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if v["rule"] == "V7"], [], violations)

    def test_goal_line_three_switches_remain_legal_until_next_limit(self):
        # Accepted boundary 5: the goal bridge parks only when the new path
        # reaches a limit again (or the 4th registration is refused).
        root, gov = _project()
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [
                _line_record("path-1", "REVIEW-T1-R0"),
                _line_record("path-2", "REVIEW-T1-R1",
                             switch_type="probe-prototype",
                             idea="probe first"),
                _line_record("path-3", "REVIEW-T1-R2",
                             switch_type="research-precedent",
                             idea="look up precedent")]},
            line_switch_index={"T1:G6": 3}))
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if v["rule"] == "V7"], [], violations)


class Boundary6DuplicateGapTests(unittest.TestCase):
    """Boundary 6 — two running goals of one task do not duplicate a gap."""

    def test_duplicate_gap_from_two_running_goals_is_reported_once(self):
        root, gov = _project()
        _write_reviews(
            gov, [("T1", rnd, "NEEDS_CHANGE", "G6")
                  for rnd in range(4)])
        for goal in ("goal-a", "goal-b"):
            _write_artifact(gov, goal=goal, task_ref="T1",
                            path_state=_path_state(
                                line_pending={"T1:G6": {
                                    "trigger_id": "tid",
                                    "trigger_review": "REVIEW-T1-R3"}}))
        violations, _disclosures, _suppressed = _face(gov)
        gaps = [v for v in violations if "到限轮 REVIEW-T1-R3" in v["reason"]]
        self.assertEqual(len(gaps), 1, violations)

    def test_distinct_line_gaps_are_not_deduplicated(self):
        root, gov = _project()
        rows = []
        for gate in ("G6", "G7"):
            rows.extend(("T1", rnd, "NEEDS_CHANGE", gate)
                        for rnd in range(4))
        _write_reviews(gov, rows)
        _write_artifact(gov, goal="goal-g6", task_ref="T1",
                        path_state=_path_state(
                            line_pending={"T1:G6": {
                                "trigger_id": "tid-g6",
                                "trigger_review": "REVIEW-T1-R3"}}))
        _write_artifact(gov, goal="goal-g7", task_ref="T1",
                        path_state=_path_state(
                            line_pending={"T1:G7": {
                                "trigger_id": "tid-g7",
                                "trigger_review": "REVIEW-T1-R3"}}))
        violations, _disclosures, _suppressed = _face(gov)
        gaps = [v for v in violations if "到限轮 REVIEW-T1-R3" in v["reason"]]
        self.assertEqual(len(gaps), 2, violations)


class Boundary7BlockedGoalTests(unittest.TestCase):
    """Boundary 7 — accepted: BLOCKED goals are outside V7."""

    def test_blocked_goal_line_ending_in_blocked_is_silent(self):
        root, gov = _project()
        _write_reviews(gov, [("T1", 0, "BLOCKED", "G6")])
        _write_artifact(gov, state="BLOCKED", path_state=_path_state())
        violations, _disclosures, _suppressed = _face(gov)
        self.assertEqual(
            [v for v in violations if v["rule"] == "V7"], [], violations)

    def test_running_goal_with_same_blocked_line_is_judged(self):
        root, gov = _project()
        _write_reviews(gov, [("T1", 0, "BLOCKED", "G6")])
        _write_artifact(gov, state="RUNNING", path_state=_path_state())
        violations, _disclosures, _suppressed = _face(gov)
        self.assertTrue(any("到限轮 REVIEW-T1-R0" in v["reason"]
                            for v in violations), violations)


if __name__ == "__main__":
    unittest.main()
