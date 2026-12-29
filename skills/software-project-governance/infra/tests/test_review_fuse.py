"""FIX-690 K2 — review-segment counting, the V6 view and Check 30's V7 face.

RED-FIRST rewrite: every case that only asserted the retired escalation
face was deleted — V3/V3E, the F-02 acceptance chain, `_check_recovery`
(4a-4g), the accepted-degraded chain and the row-13 stock disclosures no
longer exist (DEC-592 item (1)「不问了，自动换做法并告诉我」, DEC-638,
DEC-640, 原则 P11; design redo-k2.r5 §2.4/§3.9/§4).  The deleted groups and
their exact count are listed in the K2 implementation receipt.  What stays
here guards LIVE behavior only:

  * registry limit loading and the pending ``PATH_RECORD_EFFECTIVE_DATE``;
  * per-segment NEEDS_CHANGE counting (V6's input) and the V6 view/gate;
  * the V7a-V7d path face over goal-bridge line state and task-level
    evidence rows, including the ERROR「没有结论」shape;
  * the single K-05 line attribution (V7d reads it through the bridge);
  * the Check 30 section output shape and the lazy-import guard.

Fixture conventions: the fixture path of ``check_review_closure`` reads no
live originals unless ``limit_face_dir`` names a ``.governance`` directory
(the V7 face then reads ``goal-bridge/`` + ``evidence-log.md`` + the
authority ledger under its parent).  Ledger timestamps are written through
``LedgerWriter(..., now_fn=...)`` so the V7d ordering case is deterministic.
"""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import verify_workflow as vw  # noqa: E402
import health_review_sections  # noqa: E402

# Fixed fixture day.  Deliberately a literal: no case may depend on where
# the removed FIX-657 effective-date constant sat.
LATE = "2026-12-11"
TS = "2026-12-11T08:%02d:00+00:00"


def _entry(task, rnd, conclusion, *, gate=None, unit=None, awaiting_user=None,
           chain=None, date=None, ledger_min=0, ts=None, registered_round=None):
    entry = {
        "id": f"REVIEW-{task}-R{rnd}",
        "task_ref": task,
        "conclusion": conclusion,
        "date": date or LATE,
        "ledger_ts": ts or (TS % (ledger_min,)),
        "filename": f"review-{task}-R{rnd}.md",
    }
    if registered_round is not None:
        entry["registered_round"] = registered_round
    if gate is not None:
        entry["gate"] = gate
    if unit is not None:
        entry["unit"] = unit
    if awaiting_user is not None:
        entry["awaiting_user"] = awaiting_user
    if chain is not None:
        entry["chain"] = chain
    return entry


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
        }
        if gate:
            payload["loop_binding"] = {
                "unit": task, "gate": gate, "iteration": 0, "attempt": rnd}
        batch.append(("review_recorded", payload))
    if batch:
        writer.transact(batch)


def _project():
    """A temp project root with ``.governance`` (the ledger root)."""
    root = Path(tempfile.mkdtemp(prefix="fix690-k2-"))
    gov = root / ".governance"
    gov.mkdir()
    return root, gov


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
                 trigger_id="tid", recorded_at="2026-06-15T10:00:00"):
    return {
        "path_id": path_id, "trigger_review": trigger_review,
        "trigger_id": trigger_id, "switch_type": switch_type,
        "idea": idea, "unresolved_findings": unresolved,
        "recorded_at": recorded_at, "stagnation_evidence": "",
    }


def _task_row(evd, task, kind="换路径", *, trigger_id="tid",
              trigger_review="REVIEW-T1-R3", switch_type="narrow-step",
              line="record_only", unresolved="finding A", date="2026-06-15",
              description="desc", marker_in="basis", machine_tail=""):
    """One task-level evidence row.

    K5 口径（1）: the real writer appends the machine segment to the END of
    the 事实依据 (basis) cell — ``marker_in="basis"`` reproduces that
    literal shape.  ``machine_tail`` is K5's optional 「（机器写入：…）」
    tail after the marker (R-1).  ``marker_in="description"`` is the design
    §3.8 older position, kept for the compatibility case.
    """
    marker = ("path-switch evidence: trigger_id={0}; trigger_review={1}; "
              "switch_type={2}; line={3}; unresolved_findings={4}".format(
                  trigger_id, trigger_review, switch_type, line, unresolved))
    if marker_in == "basis":
        return ("| {0} | {1} | {2} | {3} | 事实依据 {4}{5} | - | coordinator "
                "| {6} | G6 | 已登记 |\n".format(
                    evd, task, kind, description, marker, machine_tail, date))
    return ("| {0} | {1} | {2} | {3} {4} | 事实依据 | - | coordinator | {5} "
            "| G6 | 已登记 |\n".format(
                evd, task, kind, description, marker, date))


def _real_goal(gov, *, goal="goal-1", task="T1"):
    """A real RUNNING goal artifact carrying ``task_ref`` (no line keys yet).

    ``record_execution`` alone cannot set a task on an unbound artifact
    (the bridge refuses a task_ref without the delivery contract), so the
    task is attached through the real ``write_checkpoint`` entry — the
    artifact and every later line write still go through the bridge.
    """
    import goal_bridge as gb
    result = gb.record_execution(goal, rounds=1, task_ref=task,
                                 governance_dir=gov)
    assert not result.get("error"), result
    checkpoint = gb.write_checkpoint(goal, task_ref=task,
                                     governance_dir=gov)
    assert not checkpoint.get("error"), checkpoint
    return gb, goal


def _real_trigger(gb, gov, task, round_n, *, gate="G6"):
    return gb.note_review_segment_limit(
        task, gate=gate, round_n=round_n,
        trigger_review="REVIEW-{0}-R{1}".format(task, round_n),
        governance_dir=gov)


def _real_register(gb, gov, goal, task, path_id, *, switch_type,
                   idea, marker, line=None):
    line = line or "{0}:G6".format(task)
    return gb.record_path_switch(
        goal, path_id=path_id, switch_type=switch_type, idea=idea,
        stagnation_evidence="observed the same failing step " + marker,
        unresolved_findings="The reviewed step is still failing",
        line_key=line, governance_dir=gov)


def _seeded_limit_line(rows=4, gate="G6", task="T1"):
    """Review rows R0..R{rows-1}, all NEEDS_CHANGE on one line."""
    return [(task, rnd, "NEEDS_CHANGE", gate) for rnd in range(rows)]


def _patch_path_effective(day):
    from checks import review_fuse
    return mock.patch.object(review_fuse, "PATH_RECORD_EFFECTIVE_DATE", day)


def _frozen_today(day=LATE):
    """Freeze Check 30's ``date.today()`` at ``day`` for one test body."""
    from checks import review_domain
    year, month, dom = (int(part) for part in str(day).split("-"))

    class _FrozenDate(date):
        @classmethod
        def today(cls):
            return cls(year, month, dom)

    return mock.patch.object(review_domain, "date", _FrozenDate)


class FuseUnitTests(unittest.TestCase):
    def test_registry_fallback_without_key(self):
        from checks import review_fuse
        limit, warns = review_fuse.load_segment_fuse_limit(
            plugin_home=Path(tempfile.mkdtemp()))
        self.assertEqual(limit, 3)
        self.assertTrue(warns, warns)

    def test_path_record_effective_date_is_pending_or_a_day(self):
        # N-13: the release day is known only at candidate freeze.  The
        # constant must stay ``None`` OR a YYYY-MM-DD date — filling it in
        # at the freeze must not turn this guard red.
        # KI1 item 8 (K2R R-5): the old assertions also pinned the TODO text
        # in the source, so the freeze patch that filled the date and
        # rewrote the comment turned the guard red.  Only the value shape is
        # pinned now; the comment is free to change with the freeze.
        from checks import review_fuse
        value = review_fuse.PATH_RECORD_EFFECTIVE_DATE
        self.assertTrue(value is None or isinstance(value, date),
                        value)

    def test_decider_is_user_requires_a_leading_user_cell(self):
        # R5 note 3: a coordination-persona row that merely CONTAINS 用户 is
        # not a user decision; the three real ledger spellings all start
        # with 用户.
        from checks import review_fuse
        for decider in ("用户", "用户（Q-0001）",
                        "用户（2026-12-18 对话原话）"):
            with self.subTest(decider=decider):
                self.assertTrue(review_fuse._decider_is_user(
                    {"decider": decider}))
        for decider in ("协调者（按照用户经对话裁决委托……）", "协调者",
                        "Code Reviewer", ""):
            with self.subTest(decider=decider):
                self.assertFalse(review_fuse._decider_is_user(
                    {"decider": decider}))

    def test_decider_is_user_prefers_the_bridge_function(self):
        # K2R2 must fix 1: after the K5 merge there is exactly one judgment
        # — ``goal_bridge.decider_is_user(decider_cell)``, which receives
        # the DECIDER CELL (a string), never the whole decision row.  The
        # replacement below fails on a non-string and proves both the call
        # shape and the preference over the local fallback.
        import goal_bridge
        from checks import review_fuse
        seen = []

        def shared(cell):
            self.assertIsInstance(cell, str)
            seen.append(cell)
            return cell.strip().startswith("用户")

        with mock.patch.object(goal_bridge, "decider_is_user", shared,
                               create=True):
            self.assertTrue(review_fuse._decider_is_user(
                {"decider": "用户（Q-0001）"}))
            self.assertFalse(review_fuse._decider_is_user(
                {"decider": "协调者（按照用户经对话裁决委托……）"}))
            self.assertTrue(review_fuse._decider_is_user("用户"))
        self.assertEqual(["用户（Q-0001）",
                          "协调者（按照用户经对话裁决委托……）", "用户"], seen)

    def test_section30_output_shape(self):
        fake = {"verdict": "FAIL", "reason": "x", "tasks_checked": 1,
                "violations": [{"rule": "V7", "task_id": "T", "reason": "v"}],
                "warnings": [{"rule": "V6", "task_id": "T", "reason": "w"}],
                "disclosures": [
                    {"task": "T", "line": "G6",
                     "category": "path_record_history",
                     "receipts": ["path-1"], "level": "ADVISORY",
                     "decision": "", "non_user_decisions": [], "sheets": [],
                     "note": "historical segment, not judged"}],
                "stats": {"lines": 1}}
        calls = []
        buf = io.StringIO()
        with mock.patch.object(
                health_review_sections, "emit_health_issue",
                lambda num, level, text: calls.append((num, level, text))):
            with redirect_stdout(buf):
                count = health_review_sections.section_30_review_closure(
                    lambda: fake)
        out = buf.getvalue()
        self.assertEqual(count, 1)
        self.assertEqual([call[1] for call in calls],
                         ["FAIL", "WARN", "ADVISORY"])
        self.assertIn("[V7]", out)
        self.assertIn("[V6]", out)
        self.assertEqual(out.count("[ADVISORY]"), 1, out)
        content = [stripped for stripped in
                   (line.strip("│ ") for line in out.splitlines())
                   if stripped]
        self.assertTrue(content[1].startswith("stats:"), content[:3])


class SegmentCountingTests(unittest.TestCase):
    """FIX-664 B02 counters, now without the escalation walk."""

    def test_walk_line_records_entering_counts_and_open_segment_final(self):
        from checks import review_fuse
        task = "FIX-970"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "NEEDS_CHANGE", gate="G6")]
        out = review_fuse.evaluate_fuse({task: entries}, max_rounds=3)
        self.assertEqual(out.segment_nc["G6"], {0: 0, 1: 1})
        self.assertEqual(out.segment_final["G6"], 2)

    def test_pass_terminal_closes_the_segment_instrumentation(self):
        from checks import review_fuse
        task = "FIX-971"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 2, "APPROVED", gate="G6"),
                   _entry(task, 3, "NEEDS_CHANGE", gate="G6")]
        out = review_fuse.evaluate_fuse({task: entries}, max_rounds=3)
        self.assertEqual(out.segment_nc["G6"], {0: 0, 1: 1, 2: 2, 3: 0})
        self.assertEqual(out.segment_final["G6"], 1)

    def test_blocked_round_closes_the_segment(self):
        # Design §2.3/§3.7: a BLOCKED round needs a path switch, so it ends
        # the current segment.  The segment after it starts at zero.
        from checks import review_fuse
        task = "FIX-973"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 2, "BLOCKED", gate="G6"),
                   _entry(task, 3, "NEEDS_CHANGE", gate="G6")]
        out = review_fuse.evaluate_fuse({task: entries}, max_rounds=3)
        self.assertEqual(out.segment_nc["G6"][3], 0)
        self.assertEqual(out.stats["limit_hits"], 1)  # the BLOCKED round

    def test_segment_rework_state_reads_the_gate_line_from_the_ledger(self):
        import tempfile
        from authority_ledger import LedgerWriter
        from checks import review_fuse
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gov = root / ".governance"
            gov.mkdir()
            writer = LedgerWriter(gov, actor="review_record")
            for round_n, verdict in enumerate(("NEEDS_CHANGE", "NEEDS_CHANGE")):
                writer.transact([("review_recorded", {
                    "review_id": f"REVIEW-FIX-972-R{round_n}",
                    "task_id": "FIX-972", "round": round_n,
                    "verdict": verdict, "reviewer": "Code Reviewer",
                    "report_path": "report.md", "report_sha256": "0" * 64,
                    "commit": "git:unavailable", "worktree": "clean",
                    "bindings": [], "scope": "full",
                    "loop_binding": {"unit": "FIX-972", "gate": "G6",
                                     "iteration": 0, "attempt": round_n}})])
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 0), 0)
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 1), 1)
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 2), 2)

    def test_v6_view_includes_the_limit_round(self):
        # K2R must fix 2: the retired V3 no longer reports the at-limit
        # round, so the V6 view carries it too — a line whose best-effort
        # trigger hook left no marker is still seen by V6 (which stands
        # down only for a valid path exit).
        from checks import review_fuse
        below = [_entry("FIX-974", n, "NEEDS_CHANGE", gate="G6")
                 for n in range(3)]
        out = review_fuse.evaluate_fuse({"FIX-974": below}, max_rounds=3)
        self.assertEqual(out.v6_view["FIX-974"],
                         {"latest_round": 2, "count": 3})
        at_limit = below + [_entry("FIX-974", 3, "NEEDS_CHANGE", gate="G6")]
        out2 = review_fuse.evaluate_fuse({"FIX-974": at_limit}, max_rounds=3)
        self.assertEqual(out2.v6_view["FIX-974"],
                         {"latest_round": 3, "count": 4})

    def test_over_limit_pass_is_an_ordinary_pass(self):
        # DEC-592 item 1: the over-limit APPROVED_WITH_NOTES / APPROVED is a
        # pass terminal — no V3E, and the segment restarts.
        from checks import review_fuse
        entries = [_entry("FIX-975", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(4)]
        entries.append(_entry("FIX-975", 4, "APPROVED_WITH_NOTES", gate="G6"))
        out = review_fuse.evaluate_fuse({"FIX-975": entries}, max_rounds=3)
        self.assertEqual(out.segment_nc["G6"][4], 4)
        self.assertEqual(out.segment_final["G6"], 0)
        self.assertEqual(out.violations, [])
        self.assertEqual(out.warnings, [])


class Check30NoEscalationTests(unittest.TestCase):
    """The retired escalation face (V3/V3E) is never reported again."""

    def test_check30_never_reports_v3_or_v3e(self):
        entries = [_entry("FIX-980", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(5)]
        with _frozen_today(LATE):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={})
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E", "V3U")], [],
                         res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E")], [], res["warnings"])

    def test_v1_blocked_terminal_defers_to_v7a(self):
        # Design §3.9: BLOCKED is not a violation by itself any more — the
        # three-way exit judgment is V7a.  No goal line here, so V7 is
        # silent and so is V1.
        entries = [_entry("FIX-981", 0, "BLOCKED", gate="G6")]
        res = vw.check_review_closure(
            review_sequence=entries, plan_tracker_completed={})
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] == "V1"], [], res["violations"])
        self.assertEqual(res["verdict"], "PASS", res["reason"])

    def test_v6_stale_needs_change_reports_without_an_effective_gate(self):
        # V6 is not behind any path-record date gate: a stale NEEDS_CHANGE
        # on the last round is reported.
        entries = [_entry("FIX-982", 0, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-05",
                          ts="2026-12-05T08:00:00+00:00")]
        with _frozen_today(LATE):
            res = vw.check_review_closure(
                review_sequence=entries,
                plan_tracker_completed={"FIX-982": True})
        v6 = [v for v in res["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertTrue(v6[0]["reason"].startswith(
            "R0=NEEDS_CHANGE not revisited within"), v6[0]["reason"])

    def test_v6_stands_down_with_a_path_record(self):
        # Design §3.9: a valid path record records the exit — V6 stays
        # silent (V7b discloses the historical record only).
        root, gov = _project()
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1", "REVIEW-T1-R0")]}))
        entries = [_entry("T1", 0, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-05",
                          ts="2026-12-05T08:00:00+00:00")]
        with _frozen_today(LATE), _patch_path_effective(None):
            res = vw.check_review_closure(
                review_sequence=entries, plan_tracker_completed={},
                limit_face_dir=gov)
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] == "V6"], [], res["violations"])


class V7PathFaceTests(unittest.TestCase):
    """V7a-V7d over goal-bridge line state (design §3.9)."""

    def _face(self, gov):
        from checks import review_domain
        return review_domain._review_limit_path_face(gov)

    def test_v7a_fails_without_review_path_or_park(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_pending={"T1:G6": {"trigger_id": "tid",
                                    "trigger_review": "REVIEW-T1-R3"}}))
        violations, _disclosures, _suppressed = self._face(gov)
        reasons = [v["reason"] for v in violations if v["rule"] == "V7"]
        self.assertEqual(len(reasons), 1, reasons)
        self.assertIn("到限轮 REVIEW-T1-R3", reasons[0])
        self.assertIn("不问用户", reasons[0])

    def test_v7a_passes_with_the_next_review(self):
        root, gov = _project()
        rows = _seeded_limit_line(4) + [("T1", 4, "APPROVED", "G6")]
        _write_reviews(gov, rows)
        _write_artifact(gov, path_state=_path_state(
            line_pending={"T1:G6": {"trigger_id": "tid",
                                    "trigger_review": "REVIEW-T1-R3"}}))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_v7a_passes_with_a_valid_path_record(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1",
                                               "REVIEW-T1-R3")]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        # The record answers R3 (V7a), but V7c correctly reports that its
        # first review was not sent.
        self.assertEqual([v for v in violations
                          if "到限轮" in v["reason"]], [])
        self.assertEqual(len([v for v in violations
                              if "第一轮审查未送出" in v["reason"]]), 1,
                         violations)

    def test_v7a_passes_with_a_park_and_handoff(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_parked={"T1:G6": {"trigger_id": "tid", "parked_at": LATE,
                                   "handoff": {"handoff_id": "h1",
                                               "trigger_review": "REVIEW-T1-R3"}}}))
        violations, _disclosures, suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])
        self.assertIn("T1", suppressed)

    def test_v7b_reports_invalid_fields(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        record = _line_record("path-1", "REVIEW-T1-R3", trigger_id="",
                              switch_type="narrow-step", unresolved="")
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [record]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        text = " ".join(v["reason"] for v in violations)
        self.assertIn("trigger_id missing", text)
        self.assertIn("unresolved_findings", text)
        # FIX-723: an out-of-menu switch_type is rejected by the shared
        # declarative schema gate (the load boundary cannot load it either),
        # so Check 30 reports it as an unreadable artifact with the leaf
        # location instead of judging it as a line record.  Task-level
        # evidence rows keep their own menu check.
        root_bad, gov_bad = _project()
        _write_reviews(gov_bad, _seeded_limit_line(4))
        bad_record = _line_record("path-1", "REVIEW-T1-R3",
                                  switch_type="not-a-menu-id")
        _write_artifact(gov_bad, path_state=_path_state(
            line_paths={"T1:G6": [bad_record]}))
        with _patch_path_effective(date(2026, 1, 1)):
            bad_violations, _disclosures, _suppressed = self._face(gov_bad)
        bad_text = " ".join(v["reason"] for v in bad_violations)
        self.assertIn("goal artifact shape invalid", bad_text)
        self.assertIn("line_paths['T1:G6'][0].switch_type", bad_text)
        self.assertIn("没有结论", bad_text)

    def test_v7b_reports_a_trigger_that_is_not_the_limit_round(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1",
                                               "REVIEW-T1-R1")]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("does not name this line's limit round"
                            in v["reason"] for v in violations), violations)

    def test_v7b_historical_records_are_disclosed_not_judged(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        # No unresolved_findings — the pre-freeze historical shape.
        record = _line_record("path-1", "REVIEW-T1-R3", unresolved="")
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [record]}))
        with _patch_path_effective(None):
            violations, disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])
        self.assertEqual(len([d for d in disclosures
                              if d["category"] == "path_record_history"]), 1)

    def test_v7c_fails_when_the_first_review_was_not_sent(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1",
                                               "REVIEW-T1-R3")]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        v7c = [v for v in violations if "第一轮审查未送出" in v["reason"]]
        self.assertEqual(len(v7c), 1, violations)
        self.assertIn("补送第一轮审查", v7c[0]["reason"])

    def test_v7c_passes_when_the_first_review_exists(self):
        root, gov = _project()
        rows = _seeded_limit_line(4) + [("T1", 4, "NEEDS_CHANGE", "G6")]
        _write_reviews(gov, rows)
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1",
                                               "REVIEW-T1-R3")]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_v7d_three_switches_without_a_park_fail(self):
        # K2R must fix 1 / P11: three accepted switches are legal; the
        # bridge parks only when the line reaches a limit AGAIN (or the next
        # registration is refused).  The fixture therefore carries that
        # next limit round — the precondition V7d may demand a park under.
        root, gov = _project()
        # R3..R6 are the new path's rework rounds (R6 is its 4th NEEDS_CHANGE).
        _write_reviews(gov, _seeded_limit_line(7))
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
            violations, _disclosures, _suppressed = self._face(gov)
        v7d = [v for v in violations if "次换路径" in v["reason"]]
        self.assertEqual(len(v7d), 1, violations)
        self.assertIn("停放", v7d[0]["reason"])

    def test_v7d_three_accepted_switches_before_the_next_limit_pass(self):
        # K2R must fix 1 negative: after the third accepted switch the new
        # path has not reached a limit yet — no parking is due, no V7d.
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
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if "次换路径" in v["reason"]],
                         [], violations)

    def test_v7d_three_switches_with_a_park_pass(self):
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
            line_switch_index={"T1:G6": 3},
            line_parked={"T1:G6": {"trigger_id": "tid", "parked_at": LATE,
                                   "handoff": {"handoff_id": "h1"}}}))
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_v7d_reentry_without_new_information_fails(self):
        root, gov = _project()
        prior = dict(_line_record("path-1", "REVIEW-T1-R0"),
                     stagnation_evidence="EVD-1 cited")
        reentry = dict(_line_record("path-2", "REVIEW-T1-R0",
                                    switch_type="probe-prototype",
                                    idea="probe first", trigger_id="tid-new"),
                       stagnation_evidence="EVD-1 cited")
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [prior, reentry]}),
            history=[
                {"trigger": "line_review_parked", "line_key": "T1:G6",
                 "at": "2026-12-10T10:00:00+00:00", "trigger_id": "tid"},
                {"trigger": "line_path_switch", "line_key": "T1:G6",
                 "at": "2026-12-10T12:00:00+00:00",
                 "trigger_id": "tid-new"}])
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("没有新的 DEC/EVD" in v["reason"]
                            for v in violations), violations)

    def test_v7d_reentry_with_a_new_evidence_row_passes(self):
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            "| EVD-999 | T1 | 实现 | new fact | 事实依据 | - | coordinator "
            "| 2026-12-10 | G6 | 已登记 |\n", encoding="utf-8")
        prior = dict(_line_record("path-1", "REVIEW-T1-R0"),
                     stagnation_evidence="EVD-1 cited")
        reentry = dict(_line_record("path-2", "REVIEW-T1-R0",
                                    switch_type="probe-prototype",
                                    idea="probe first", trigger_id="tid-new"),
                       stagnation_evidence="EVD-999 cited")
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [prior, reentry]}),
            history=[
                {"trigger": "line_review_parked", "line_key": "T1:G6",
                 "at": "2026-12-10T10:00:00+00:00", "trigger_id": "tid"},
                {"trigger": "line_path_switch", "line_key": "T1:G6",
                 "at": "2026-12-10T12:00:00+00:00",
                 "trigger_id": "tid-new"}])
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_v7d_review_round_after_park_without_reentry_fails(self):
        # The parked-line guard should have refused the round; a recorded
        # round after the park is a bypass even when no re-registration
        # follows (design §3.9 V7d).
        root, gov = _project()
        _write_reviews(
            gov, [("T1", 0, "NEEDS_CHANGE", "G6")],
            now=lambda: datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc))
        _write_artifact(gov, path_state=_path_state(
            line_parked={"T1:G6": {
                "trigger_id": "tid",
                "parked_at": "2026-12-10T10:00:00+00:00",
                "handoff": {"handoff_id": "h1",
                            "trigger_review": "REVIEW-T1-R0"}}}),
            history=[
                {"trigger": "line_review_parked", "line_key": "T1:G6",
                 "at": "2026-12-10T10:00:00+00:00", "trigger_id": "tid"}])
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("停放之后" in v["reason"] for v in violations),
                        violations)

    def test_v7d_review_round_between_park_and_reentry_fails(self):
        root, gov = _project()
        _write_reviews(
            gov, [("T1", 0, "NEEDS_CHANGE", "G6")],
            now=lambda: datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc))
        prior = dict(_line_record("path-1", "REVIEW-T1-R0"),
                     stagnation_evidence="EVD-1 cited")
        reentry = dict(_line_record("path-2", "REVIEW-T1-R0",
                                    switch_type="probe-prototype",
                                    idea="probe first", trigger_id="tid-new"),
                       stagnation_evidence="EVD-999 cited")
        (gov / "evidence-log.md").write_text(
            "| EVD-999 | T1 | 实现 | new fact | 事实依据 | - | coordinator "
            "| 2026-12-10 | G6 | 已登记 |\n", encoding="utf-8")
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [prior, reentry]}),
            history=[
                {"trigger": "line_review_parked", "line_key": "T1:G6",
                 "at": "2026-12-10T10:00:00+00:00", "trigger_id": "tid"},
                {"trigger": "line_path_switch", "line_key": "T1:G6",
                 "at": "2026-12-10T12:00:00+00:00",
                 "trigger_id": "tid-new"}])
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("停放之后、再登记之前" in v["reason"]
                            for v in violations), violations)

    def test_unreadable_artifact_reports_error_no_conclusion(self):
        root, gov = _project()
        base = gov / "goal-bridge"
        base.mkdir(parents=True)
        (base / "broken.json").write_text("{not json", encoding="utf-8")
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual(len(violations), 1, violations)
        self.assertIn("[ERROR]", violations[0]["reason"])
        self.assertIn("没有结论", violations[0]["reason"])

    def test_face_judges_every_task(self):
        # Design §3.9: the daily run covers ALL tasks, not a release scope.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4, task="T1")
                       + _seeded_limit_line(4, task="T2"))
        for task in ("T1", "T2"):
            _write_artifact(gov, goal="goal-" + task, task_ref=task,
                            path_state=_path_state(
                                line_pending={task + ":G6": {
                                    "trigger_id": "tid",
                                    "trigger_review": "REVIEW-{0}-R3".format(task)}}))
        violations, _disclosures, _suppressed = self._face(gov)
        failed = {v["task_id"] for v in violations if "到限轮" in v["reason"]}
        self.assertEqual(failed, {"T1", "T2"}, violations)

    def test_v7d_reads_the_bridge_line_count(self):
        # Test 18: V7d uses the bridge's own per-line counter — a parked
        # line passes, an unparked one with the same counter fails.
        root, gov = _project()
        _write_artifact(gov, goal="goal-pass", task_ref="T1",
                        path_state=_path_state(
                            line_switch_index={"T1:G6": 3},
                            line_parked={"T1:G6": {
                                "trigger_id": "tid", "parked_at": LATE,
                                "handoff": {"handoff_id": "h1"}}}))
        _write_artifact(gov, goal="goal-fail", task_ref="T2",
                        path_state=_path_state(
                            line_switch_index={"T2:G6": 3},
                            line_pending={"T2:G6": {
                                "trigger_id": "tid",
                                "trigger_review": "REVIEW-T2-R3"}}))
        violations, _disclosures, _suppressed = self._face(gov)
        counted = {v["task_id"] for v in violations if "次换路径" in v["reason"]}
        self.assertEqual(counted, {"T2"}, violations)


class TaskLevelV7Tests(unittest.TestCase):
    """The task-level line (evidence rows, no goal artifact)."""

    def _face(self, gov):
        from checks import review_domain
        return review_domain._review_limit_path_face(gov)

    def test_task_row_without_machine_marker_fails(self):
        # Design §3.8 / test 9: a direct-written 换路径 row is not
        # recognized — without the marker it is a V7b failure.
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            "| EVD-1 | T1 | 换路径 | manual row | 事实依据 | - | coordinator "
            "| 2026-06-15 | G6 | 已登记 |\n", encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("missing machine marker" in v["reason"]
                            for v in violations), violations)

    def test_task_marker_stops_before_the_machine_tail(self):
        # K2R2 R-1: K5 appends its 「（机器写入：…）」 tail AFTER the marker;
        # the five fields must parse exactly and the tail must not leak
        # into any of them (old parser folded it into unresolved_findings).
        from checks import review_domain
        tail = "（机器写入：line=record_only，由 evidence-append 写入）"
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            _task_row("EVD-1", "T1", trigger_id="t-1",
                      trigger_review="REVIEW-T1-R3",
                      switch_type="narrow-step", unresolved="finding A",
                      machine_tail=tail),
            encoding="utf-8")
        rows, error = review_domain._task_level_path_rows(gov)
        self.assertIsNone(error)
        row = rows["T1"][0]
        fields, problems = review_domain._parse_switch_marker(
            *review_domain._row_marker_text(row))
        self.assertEqual([], problems)
        self.assertEqual("t-1", fields["trigger_id"])
        self.assertEqual("REVIEW-T1-R3", fields["trigger_review"])
        self.assertEqual("narrow-step", fields["switch_type"])
        self.assertEqual("record_only", fields["line"])
        self.assertEqual("finding A", fields["unresolved_findings"])
        for value in fields.values():
            self.assertNotIn("机器写入", value)

    def test_task_level_v7a_fails_after_a_new_limit(self):
        root, gov = _project()
        # R0-R3 are the first window; the row answers R3 and opens a new
        # window; R4-R7 burn that window down to the limit again with no
        # further path row.
        _write_reviews(gov, _seeded_limit_line(4, gate="G6")
                       + [("T1", rnd, "NEEDS_CHANGE", "G6")
                          for rnd in range(4, 8)])
        (gov / "evidence-log.md").write_text(
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R3"),
            encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("到限轮 REVIEW-T1-R7" in v["reason"]
                            for v in violations), violations)

    def test_task_level_count_three_rows_without_a_park_fails(self):
        # K2R must fix 1: the count needs the line's at-limit state — the
        # fourth NEEDS_CHANGE after the last registered row is that limit.
        root, gov = _project()
        # R3..R6: the new path's rounds after the third registration (R6 is
        # its 4th NEEDS_CHANGE — the at-limit state V7d demands a park in).
        _write_reviews(gov, _seeded_limit_line(7))
        rows = (("EVD-1", "REVIEW-T1-R0", "narrow-step", "one"),
                ("EVD-2", "REVIEW-T1-R1", "probe-prototype", "two"),
                ("EVD-3", "REVIEW-T1-R2", "research-precedent", "three"))
        (gov / "evidence-log.md").write_text(
            "".join(_task_row(evd, "T1", trigger_review=review,
                              switch_type=switch, description=desc)
                    for evd, review, switch, desc in rows),
            encoding="utf-8")
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("次换路径" in v["reason"] for v in violations),
                        violations)

    def test_task_level_three_rows_before_the_next_limit_pass(self):
        # K2R must fix 1 negative (task-level face): three accepted
        # registrations are legal; with the new path's rounds still below
        # the limit, no parking record is due and V7d stays silent.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(3))
        rows = (("EVD-1", "REVIEW-T1-R0", "narrow-step", "one"),
                ("EVD-2", "REVIEW-T1-R1", "probe-prototype", "two"),
                ("EVD-3", "REVIEW-T1-R2", "research-precedent", "three"))
        # The older description marker keeps this case about the COUNT
        # condition only (both read shapes parse it).
        (gov / "evidence-log.md").write_text(
            "".join(_task_row(evd, "T1", trigger_review=review,
                              switch_type=switch, description=desc,
                              marker_in="description")
                    for evd, review, switch, desc in rows),
            encoding="utf-8")
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if "次换路径" in v["reason"]],
                         [], violations)

    def test_task_level_parked_row_passes_the_count(self):
        root, gov = _project()
        rows = (("EVD-1", "REVIEW-T1-R0", "narrow-step", "one"),
                ("EVD-2", "REVIEW-T1-R1", "probe-prototype", "two"),
                ("EVD-3", "REVIEW-T1-R2", "research-precedent", "three"))
        text = "".join(_task_row(evd, "T1", trigger_review=review,
                                 switch_type=switch, description=desc)
                       for evd, review, switch, desc in rows)
        text += ("| EVD-4 | T1 | 换路径-停放 | parked | 事实依据 | - | "
                 "coordinator | 2026-06-16 | G6 | 已登记 |\n")
        (gov / "evidence-log.md").write_text(text, encoding="utf-8")
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if "次换路径" in v["reason"]],
                         [])


class K2RReviewFixesTests(unittest.TestCase):
    """K2R — must fixes 1-3 and review notes N-1/N-4/N-5/N-6/N-7/N-15."""

    def _face(self, gov):
        from checks import review_domain
        return review_domain._review_limit_path_face(gov)

    def test_v7a_judges_a_line_with_no_artifact_key(self):
        # Must fix 2: the limit hook is best-effort — a line the artifact
        # never heard of must still be judged.  Real artifact + real ledger.
        root, gov = _project()
        _real_goal(gov)
        _write_reviews(gov, _seeded_limit_line(4))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("到限轮 REVIEW-T1-R3" in v["reason"]
                            for v in violations), violations)

    def test_v7a_judges_an_unmarked_blocked_line(self):
        # Must fix 2: BLOCKED without awaiting_user is a limit round; with
        # no hook marker the coverage-derived line is the only judge.
        root, gov = _project()
        _real_goal(gov)
        rows = _seeded_limit_line(3) + [("T1", 3, "BLOCKED", "G6")]
        _write_reviews(gov, rows)
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("到限轮 REVIEW-T1-R3" in v["reason"]
                            for v in violations), violations)

    def test_non_running_artifact_is_not_judged(self):
        # Coordinator ruling on the K2 review: the hook writes markers only
        # for RUNNING goals, so a non-RUNNING goal is outside V7.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, state="PARKED", path_state=_path_state(
            line_pending={"T1:G6": {"trigger_id": "tid",
                                    "trigger_review": "REVIEW-T1-R3"}}))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_coverage_unavailable_reports_no_conclusion(self):
        # Must fix 2: an unreadable ledger is ERROR「没有结论」, not silence.
        root, gov = _project()
        _real_goal(gov)
        ledger = gov / "authority-ledger"
        ledger.mkdir()
        (ledger / "events.jsonl").write_text("{not json\n", encoding="utf-8")
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("[ERROR]" in v["reason"]
                            and "review ledger" in v["reason"]
                            for v in violations), violations)

    def test_task_marker_in_the_basis_cell_is_read(self):
        # Must fix 3 / K5 口径（1）: the real writer appends the machine
        # segment to the basis cell.  A valid row there is not "missing
        # marker"; the first review after R3 (R4) clears V7c.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(5))
        (gov / "evidence-log.md").write_text(
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R3"),
            encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_task_marker_in_the_description_cell_still_reads(self):
        # Compatibility with the design §3.8 older position.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(5))
        (gov / "evidence-log.md").write_text(
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R3",
                      marker_in="description"),
            encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_task_reentry_new_information_in_the_basis_cell(self):
        root, gov = _project()
        (gov / "evidence-log.md").write_text(
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R0",
                      description="first")
            + "| EVD-2 | T1 | 换路径-停放 | parked | 事实依据 | - | "
              "coordinator | 2026-06-16 | G6 | 已登记 |\n"
            + _task_row("EVD-3", "T1", trigger_review="REVIEW-T1-R0",
                        switch_type="probe-prototype", description="second")
              .replace("事实依据 path-switch",
                       "事实依据 cites EVD-1 and EVD-999; path-switch")
            + "| EVD-999 | T1 | 实现 | new fact | 事实依据 | - | coordinator "
              "| 2026-06-17 | G6 | 已登记 |\n",
            encoding="utf-8")
        with _patch_path_effective(None):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations
                          if "没有新的 DEC/EVD" in v["reason"]], [],
                         violations)

    def test_v7b_accepts_a_suffixed_reviewer_receipt_id(self):
        # N-4: the entry accepts the id OR the round number; a
        # reviewer-suffixed receipt id must not be misreported.
        from authority_ledger import LedgerWriter
        root, gov = _project()
        writer = LedgerWriter(gov, actor="review_record")
        batch = []
        for rnd, review_id in ((0, "REVIEW-T1-R0"), (1, "REVIEW-T1-R1"),
                               (2, "REVIEW-T1-R2"),
                               (3, "REVIEW-T1-R3-CODE-REVIEWER"),
                               (4, "REVIEW-T1-R4")):
            batch.append(("review_recorded", {
                "review_id": review_id, "task_id": "T1", "round": rnd,
                "verdict": "NEEDS_CHANGE", "reviewer": "Code Reviewer",
                "report_path": "report.md", "report_sha256": "0" * 64,
                "commit": "git:unavailable", "worktree": "clean",
                "bindings": [], "scope": "full",
                "loop_binding": {"unit": "T1", "gate": "G6",
                                 "iteration": 0, "attempt": rnd}}))
        writer.transact(batch)
        _write_artifact(gov, path_state=_path_state(
            line_paths={"T1:G6": [_line_record("path-1",
                                               "REVIEW-T1-R3")]}))
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [])

    def test_line_switch_index_must_be_an_integer(self):
        # N-6: a malformed count is ERROR「没有结论」, never an exception.
        root, gov = _project()
        _write_artifact(gov, path_state=_path_state(
            line_switch_index={"T1:G6": "3"}))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("[ERROR]" in v["reason"]
                            and "invalid line switch index" in v["reason"]
                            for v in violations), violations)

    def test_v6_does_not_stand_down_for_an_invalid_record(self):
        # N-7: "有效路径记录" — an invalid record keeps V6 alive; V7b
        # reports the record separately.  The task id must be parseable as
        # a review id (REVIEW-<task>-R<n>), hence FIX-982, not T1.
        root, gov = _project()
        _write_artifact(gov, task_ref="FIX-982", path_state=_path_state(
            line_paths={"FIX-982:G6": [
                _line_record("path-1", "REVIEW-FIX-982-R0",
                             trigger_id="", unresolved="")]}))
        entries = [_entry("FIX-982", 0, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-05",
                          ts="2026-12-05T08:00:00+00:00")]
        with _frozen_today(LATE), _patch_path_effective(date(2026, 1, 1)):
            res = vw.check_review_closure(
                review_sequence=entries,
                plan_tracker_completed={"FIX-982": True},
                limit_face_dir=gov)
        self.assertTrue(any(v["rule"] == "V6" for v in res["violations"]),
                        res["violations"])
        self.assertTrue(any("trigger_id missing" in v["reason"]
                            for v in res["violations"]), res["violations"])

    # ── N-15: real writes through the goal bridge ──────────────────────

    def test_real_three_switches_then_new_limit_requires_the_park(self):
        from goal_bridge import SWITCH_MENU
        types = [item["id"] for item in SWITCH_MENU]
        root, gov = _project()
        gb, goal = _real_goal(gov)
        for index in range(3):
            triggered = _real_trigger(gb, gov, "T1", index)
            self.assertFalse(triggered.get("error"), triggered)
            marker = "trigger_id={0} trigger_review={1}".format(
                triggered["trigger_id"], triggered["trigger_review"])
            registered = _real_register(
                gb, gov, goal, "T1", "line-path-{0}".format(index + 1),
                switch_type=types[index],
                idea="real attempt {0}".format(index + 1), marker=marker)
            self.assertFalse(registered.get("error"), registered)
        # The new path reaches its limit (R3..R6; R6 is its 4th NC) with
        # no further trigger: V7d must demand the parking record.
        _write_reviews(gov, _seeded_limit_line(7))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("次换路径" in v["reason"] for v in violations),
                        violations)
        # A fourth registration without new DEC/EVD information is the real
        # refusal route: the bridge parks the line and writes the handoff
        # itself (the limit hook only refreshes the pending marker).
        triggered = _real_trigger(gb, gov, "T1", 6)
        self.assertFalse(triggered.get("error"), triggered)
        marker = "trigger_id={0} trigger_review={1}".format(
            triggered["trigger_id"], triggered["trigger_review"])
        refused = _real_register(
            gb, gov, goal, "T1", "line-path-4",
            switch_type=types[0], idea="real attempt 4", marker=marker)
        self.assertTrue(refused.get("error"), refused)
        self.assertIn("已停放", str(refused.get("detail") or ""))
        self.assertTrue(refused.get("line_parked"), refused)
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations if "次换路径" in v["reason"]],
                         [], violations)
        self.assertEqual([v for v in violations if "到限轮" in v["reason"]],
                         [], violations)

    def test_real_unmarked_line_is_judged_by_v7a(self):
        # N-15 / must fix 2: the hook never ran (no marker), the line is
        # found from the ledger and V7a reports the missing exit.
        root, gov = _project()
        _real_goal(gov)
        _write_reviews(gov, _seeded_limit_line(4))
        violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("到限轮" in v["reason"] for v in violations),
                        violations)


class K2R3ReviewFixesTests(unittest.TestCase):
    """K2R3 must fix 1: a parked task-level line does not owe a first review.

    K5 writes the ``换路径-停放`` row in the same write as the third
    consecutive path row; ``line_parked_guard`` then refuses every new round
    for the task, so V7c (first review after each path) can never be
    satisfied for a path followed by a parking row.  The parking row is the
    recorded exit — V7c is silent for such paths, while V7b/V7d stay live
    and a NEW switch row after the park is judged as before.
    """

    def _face(self, gov):
        from checks import review_domain
        return review_domain._review_limit_path_face(gov)

    def _tail(self, op="op-1"):
        return (" （机器写入：governance-store evidence-append {0}；"
                "schema v1）".format(op))

    def _parked_rows(self):
        return "".join((
            _task_row("EVD-1", "T1", trigger_review="REVIEW-T1-R3",
                      switch_type="narrow-step", unresolved="finding A",
                      machine_tail=self._tail("op-1")),
            _task_row("EVD-2", "T1", trigger_review="REVIEW-T1-R7",
                      switch_type="probe-prototype", unresolved="finding B",
                      machine_tail=self._tail("op-2")),
            _task_row("EVD-3", "T1", trigger_review="REVIEW-T1-R11",
                      switch_type="research-precedent", unresolved="finding C",
                      machine_tail=self._tail("op-3")),
            "| EVD-4 | T1 | 换路径-停放 | line parked after three switches "
            "| 事实依据 （机器写入：governance-store evidence-append op-4；"
            "schema v1） | - | coordinator | 2026-06-15 | G6 | 已停放 |\n",
        ))

    def test_parked_task_line_does_not_require_a_first_review(self):
        # (a)/(b): with the effective date filled, the old judgment reported
        # V7c for the third path ("补送第一轮审查" — impossible after the
        # park); now the parking row is the exit and the clean fixture has
        # no V7 FAIL at all.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(12))
        (gov / "evidence-log.md").write_text(
            self._parked_rows(), encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertEqual([v for v in violations
                          if "补送第一轮审查" in v["reason"]], [], violations)
        self.assertEqual([v for v in violations if v["rule"] == "V7"], [],
                         violations)

    def test_parked_task_line_still_reports_v7b_field_problems(self):
        # (b): the exemption is V7c-only — a malformed pre-park row is still
        # reported by V7b.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(12))
        text = self._parked_rows().replace(
            "switch_type=probe-prototype", "switch_type=not-a-menu-type", 1)
        (gov / "evidence-log.md").write_text(text, encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        self.assertTrue(any("字段非法" in v["reason"] and "not-a-menu-type"
                            in v["reason"] for v in violations), violations)
        self.assertEqual([v for v in violations
                          if "补送第一轮审查" in v["reason"]], [], violations)

    def test_new_switch_after_a_park_still_requires_its_first_review(self):
        # (d): a re-registration after the parking row ends the parked
        # state; its own path still owes the first review, so V7c names the
        # new row (and only it).
        # KI1 item 8 (K2R3 T-1): the row's description cites EVD-9, so the
        # fixture carries that evidence row; without it the same fixture
        # also produced a V7d "没有新的 DEC/EVD" failure that read like a
        # fixture mistake.
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(16))
        text = self._parked_rows() + _task_row(
            "EVD-5", "T1", trigger_review="REVIEW-T1-R15",
            switch_type="narrow-step", unresolved="finding D",
            description="re-entry with EVD-9", machine_tail=self._tail("op-5")) + (
            "| EVD-9 | T1 | 证据 | new fact for the re-entry | 事实依据 "
            "| - | coordinator | 2026-06-15 | G6 | 已登记 |\n"
        )
        (gov / "evidence-log.md").write_text(text, encoding="utf-8")
        with _patch_path_effective(date(2026, 1, 1)):
            violations, _disclosures, _suppressed = self._face(gov)
        v7c = [v for v in violations if "补送第一轮审查" in v["reason"]]
        self.assertEqual(len(v7c), 1, violations)
        self.assertIn("EVD-5", v7c[0]["reason"])
        self.assertNotIn("EVD-3", v7c[0]["reason"])


class LimitFaceIntegrationTests(unittest.TestCase):
    """Check 30 wires the V7 face on the fixture directory too."""

    def test_check30_runs_v7_beside_the_sequence(self):
        root, gov = _project()
        _write_reviews(gov, _seeded_limit_line(4))
        _write_artifact(gov, path_state=_path_state(
            line_pending={"T1:G6": {"trigger_id": "tid",
                                    "trigger_review": "REVIEW-T1-R3"}}))
        entries = [_entry("T1", 0, "NEEDS_CHANGE", gate="G6")]
        res = vw.check_review_closure(
            review_sequence=entries, plan_tracker_completed={},
            limit_face_dir=gov)
        self.assertTrue(any(v["rule"] == "V7"
                            and "到限轮 REVIEW-T1-R3" in v["reason"]
                            for v in res["violations"]), res["violations"])

    def test_check30_reports_an_unreadable_artifact(self):
        root, gov = _project()
        base = gov / "goal-bridge"
        base.mkdir(parents=True)
        (base / "broken.json").write_text("{not json", encoding="utf-8")
        entries = [_entry("T1", 0, "APPROVED", gate="G6")]
        res = vw.check_review_closure(
            review_sequence=entries, plan_tracker_completed={},
            limit_face_dir=gov)
        self.assertTrue(any("[ERROR]" in v["reason"]
                            and "没有结论" in v["reason"]
                            for v in res["violations"]), res["violations"])


class LineReviewRoundsImportTests(unittest.TestCase):
    """K2R review R-7 (FIX-690 KI2): the bridge-side six-symbol signature pin.

    KI2-N2 (integration small batch 2 note 2): this pins the signatures of
    the six bridge symbols ``review_fuse.line_review_rounds`` resolves, plus
    the reader's own signature. It does NOT call ``line_review_rounds`` and
    does not read the reader's actual import set — a renamed parameter would
    only fail at runtime inside a V7d path that a fixture reaches late.
    """

    def test_imports_and_signatures_match_the_reader_calls(self):
        import inspect

        import goal_bridge as gb
        from checks import review_fuse

        params = inspect.signature(review_fuse.line_review_rounds).parameters
        self.assertEqual(list(params), ["task_id", "gate", "governance_dir"])
        self.assertEqual(params["governance_dir"].kind,
                         inspect.Parameter.KEYWORD_ONLY)

        expected = {
            "_review_event_bound_gate": ["payload"],
            "_review_event_observed_unit": ["payload"],
            "_review_event_line_key": ["payload", "unit_views"],
            "_review_round_number": ["value"],
            "_runtime_unit_gate_views": ["governance_dir"],
            "line_key_for": ["task_id", "gate"],
        }
        for name, names in expected.items():
            with self.subTest(name=name):
                self.assertEqual(
                    list(inspect.signature(getattr(gb, name)).parameters),
                    names)

        path_window = inspect.signature(gb.review_path_window)
        self.assertEqual(list(path_window.parameters)[:2],
                         ["task_id", "gate"])
        for name in ("governance_dir", "line_paths", "before_round",
                     "max_rounds"):
            with self.subTest(keyword=name):
                self.assertIn(name, path_window.parameters)
                self.assertEqual(path_window.parameters[name].kind,
                                 inspect.Parameter.KEYWORD_ONLY)

        # The reader's call shapes bind against these signatures.
        self.assertEqual(gb.line_key_for("T1", "G6"), "T1:G6")
        self.assertEqual(gb._review_round_number("REVIEW-T1-R3"), 3)
        self.assertEqual(
            gb._review_event_bound_gate({"loop_binding": {"gate": "G6"}}),
            "G6")
        self.assertEqual(
            gb._review_event_observed_unit({"observed_loop": {"unit": "T1"}}),
            "T1")
        self.assertEqual(
            gb._review_event_line_key(
                {"task_id": "T1", "loop_binding": {"gate": "G6"}}, {}),
            "T1:G6")


class LazyImportTests(unittest.TestCase):
    def test_lazy_import_guard_subprocess(self):
        # import verify_workflow 之后 sys.modules 没有 checks.review_fuse；
        # 第一次调用 Check 30 之后有。
        script = (
            "import sys\n"
            "sys.path.insert(0, '.')\n"
            "import verify_workflow\n"
            "assert 'checks.review_fuse' not in sys.modules, "
            "'cold start already imports checks.review_fuse'\n"
            "try:\n"
            "    verify_workflow.check_review_closure(review_sequence=[])\n"
            "except ImportError:\n"
            "    print('LAZY-RED: ImportError at Check 30')\n"
            "    raise SystemExit(0)\n"
            "assert 'checks.review_fuse' in sys.modules, "
            "'not imported after Check 30'\n"
            "print('LAZY-GREEN')\n")
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", script],
            cwd=str(_INFRA_DIR), capture_output=True, text=True,
            encoding="utf-8", timeout=120)
        self.assertIn("LAZY-GREEN", proc.stdout, proc.stdout + proc.stderr)
        self.assertNotIn("LAZY-RED", proc.stdout)


class ProjectionTests(unittest.TestCase):
    def test_k2_projection_consistency(self):
        plugin_root = _INFRA_DIR.parent
        registry = json.loads((plugin_root / "core" /
                               "loop-engineering-registry.json")
                              .read_text(encoding="utf-8"))
        reg_value = registry["review_segment_fuse"]["max_rework_rounds"]
        transitions = json.loads(
            (plugin_root / "infra" / "fixtures" / "m0" /
             "task_transitions.json").read_text(encoding="utf-8"))
        from checks.review_domain import REVIEW_MAX_ROUNDS
        from checks import review_fuse
        import contracts
        self.assertEqual(reg_value, 3)
        self.assertEqual(reg_value, REVIEW_MAX_ROUNDS)
        self.assertEqual(reg_value, contracts.REVIEW_CIRCUIT_BREAKER_ROUNDS)
        self.assertEqual(reg_value,
                         transitions["review_circuit_breaker_rounds"])
        self.assertEqual(reg_value, review_fuse.FUSE_FALLBACK_LIMIT)


if __name__ == "__main__":
    unittest.main()
