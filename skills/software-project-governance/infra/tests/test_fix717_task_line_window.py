"""FIX-717 — task-level path window, command shapes, status face, aliases.

Design: .governance/materials/FIX-717/design/fix717-design.v2.md plus
addenda 1–5 (addendum 5 highest priority).  Every fixture runs in a temp
directory and uses the real entry points (loop_workflow.start,
review_record.write_review_record, governance_store.evidence_append and the
verify_workflow CLI).
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import goal_bridge as gb  # noqa: E402
import governance_store as gs  # noqa: E402
import loop_workflow  # noqa: E402
import review_record  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402

# DEC-213③ / FIX-361: the active version is derived, never literal-pinned.
_ACTIVE_VERSION = read_active_version() or "0.0.0"

TASK = "FIX-991"
GOAL_TEXT = ("目标对齐：任务级审查线的换路径登记、窗口重算与停放解停统一按任务"
             "校验，与项目过程自动、到限不停下问用户的目标一致。")
BASIS = "事实依据：本用例守护任务级审查线的窗口与停放"
DESC = "连续换法登记。" + GOAL_TEXT
NEW_INFO_DESC = "带新的用户裁决 DEC-950 再登记。" + GOAL_TEXT
DAY = "2026-12-27"

EVIDENCE_HEADER = (
    "# 当前项目证据记录\n\n"
    "| id | task | type | description | basis | artifacts | actor "
    "| date | gate | conclusion |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")


def _utc_tomorrow():
    # P11: _register() timestamps the review event with the current UTC
    # date and task_line_state only counts path rows dated after the newest
    # pass date, so parked rows must be dated strictly after today (UTC).
    # A literal 2026-12-28 became stale once UTC crossed that day.
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def _prepare_project(root):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text(EVIDENCE_HEADER, encoding="utf-8")
    (gov / "plan-tracker.md").write_text(
        "# Fixture\n\n### 优先级一览\n"
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| P0 | {0} | task line | — | 1.0 | ⏳ 待执行 |\n".format(TASK),
        encoding="utf-8")
    return gov


def _append_path(root, task=TASK, **overrides):
    payload = {
        "task_id": task, "evd_type": "换路径",
        "description": DESC, "basis": BASIS,
        "artifacts": "evidence-log.md", "actor": "coordinator",
        "date": DAY, "gate": "G6", "conclusion": "✅ 完成",
        "path_trigger_id": "t-1",
        "path_trigger_review": "REVIEW-{0}-R3".format(task),
        "path_switch_type": "narrow-step",
        "path_unresolved_findings": "The reviewed step is still failing",
        "path_line": "record_only",
    }
    payload.update(overrides)
    return gs.evidence_append(
        task_id=payload["task_id"], evd_type=payload["evd_type"],
        description=payload["description"], basis=payload["basis"],
        artifacts=payload["artifacts"], actor=payload["actor"],
        date=payload["date"], gate=payload["gate"],
        conclusion=payload["conclusion"],
        governance_dir=Path(root) / ".governance", repo_root=Path(root),
        path_trigger_id=payload["path_trigger_id"],
        path_trigger_review=payload["path_trigger_review"],
        path_switch_type=payload["path_switch_type"],
        path_unresolved_findings=payload["path_unresolved_findings"],
        path_line=payload["path_line"],
        operation_id=payload.get("operation_id") or None)


def _add_new_evd(root, task=TASK):
    result = gs.evidence_append(
        task_id=task, evd_type="披露",
        description="新的证据行用于解停。" + GOAL_TEXT, basis=BASIS,
        artifacts="evidence-log.md", actor="coordinator", date=DAY,
        gate="G6", conclusion="已登记",
        governance_dir=Path(root) / ".governance", repo_root=Path(root))
    assert not result.get("error"), result
    return result["row_id"]


def _seed_review_event(gov, task, round_n, verdict, gate="G6", unit=None):
    import authority_ledger
    from datetime import datetime, timezone
    unit = unit or task
    payload = {
        "review_id": "REVIEW-{0}-R{1}".format(task, round_n),
        "task_id": task, "round": round_n, "verdict": verdict,
        "reviewer": "Code Reviewer", "report_path": "report.md",
        "report_sha256": "0" * 64, "commit": "git:unavailable",
        "worktree": "clean", "bindings": [], "scope": "full",
        "loop_binding": {"unit": unit, "gate": gate,
                         "iteration": 0, "attempt": round_n},
    }
    authority_ledger.LedgerWriter(
        gov, actor="review_record",
        now_fn=lambda: datetime(2026, 12, 27, 12, 0, 0,
                                tzinfo=timezone.utc)).transact(
        [("review_recorded", payload)])


def _run_cli(root, *argv):
    return subprocess.run(
        [sys.executable, "-X", "utf8",
         str(_INFRA_DIR / "verify_workflow.py"),
         "--project-root", str(root), *argv],
        cwd=str(root), capture_output=True, encoding="utf-8")


def _guidance_command(guidance, kind):
    marker = ("evidence-append --type 换路径" if kind == "task"
              else "goal-bridge --action path-switch")
    start = guidance.index(marker)
    end = guidance.index("; do not stop", start)
    return shlex.split(guidance[start:end])


def _substitute(argv, substitutions):
    result = []
    for token in argv:
        for key, value in substitutions.items():
            token = token.replace(key, value)
        result.append(token)
    return result


def _run_task_guidance(root, guidance, *, task=TASK, review_id, switch_type,
                       trigger_id=None):
    substitutions = {
        "<change note; 目标对齐：<at least 30 chars>>": DESC,
        "<fact basis>": BASIS,
        "<artifacts>": "evidence-log.md",
        "<trigger-id>": trigger_id or review_id,
        "<menu-id>": switch_type,
        "<unresolved finding>": "The reviewed step is still failing",
        "<task-id>": task,
        "<REVIEW-{task}-R{n}>": review_id,
    }
    argv = _substitute(_guidance_command(guidance, "task"), substitutions)
    return _run_cli(root, *argv)


def _register(root, *, task_id=TASK, round_n, result="NEEDS_CHANGE",
              unit_id=TASK, gate_id="G2", reviewer="Requirement Reviewer",
              report_name=None, report_text=None, **overrides):
    report = Path(root) / (report_name or "observation-{0}.md".format(round_n))
    if report_text is None:
        report_text = ("Candidate observation {0}.\n"
                       "**审查结论**: **{1}**\n".format(round_n, result))
    report.write_text(report_text, encoding="utf-8")
    kwargs = dict(
        task_id=task_id, round_n=round_n, result=result,
        report_path=report.name, reviewer=reviewer, unit_id=unit_id,
        gate_id=gate_id, root=root, require_loop=True)
    kwargs.update(overrides)
    return review_record.write_review_record(**kwargs)


def _runtime_unit(root, unit_id):
    return loop_workflow._unit(
        loop_workflow._payload(loop_workflow.runtime_path(root)), unit_id)


def _loop_status(root, unit_id=None):
    argv = ["loop", "status", "--json"]
    if unit_id:
        argv += ["--unit", unit_id]
    proc = _run_cli(root, *argv)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def _evidence_rows(root, task=TASK):
    rows = []
    for raw in (Path(root) / ".governance" / "evidence-log.md").read_text(
            encoding="utf-8").splitlines():
        if raw.strip().startswith("| EVD-"):
            rows.append(gs._split_row(raw))
    return rows


def _append_raw_evidence(root, task, evd_type, description, basis):
    path = Path(root) / ".governance" / "evidence-log.md"
    rows = [raw for raw in path.read_text(encoding="utf-8").splitlines()
            if raw.strip().startswith("| EVD-")]
    next_id = len(rows) + 1
    row = ("| EVD-{0} | {1} | {2} | {3} | {4} | - | coordinator | {5} | "
           "G6 | 已登记 |\n").format(next_id, task, evd_type, description,
                                     basis, DAY)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(row)
    return "EVD-{0}".format(next_id)


def _default_path_state():
    return {
        "current_path_id": "path-1",
        "paths": [{"path_id": "path-1", "switch_type": None, "idea": "",
                   "accepted_results": 0, "work_rounds": 0,
                   "budget_lines": {}, "budget_triggered": {},
                   "path_start_usage": {}, "ended_reason": None}],
        "switch_pending": False, "pending_switch": None,
        "parked": False, "consecutive_empty_paths": 0,
        "path_has_accepted": False, "empty_segment_path_ids": [],
        "refusals": 0, "refusal_history": [],
        "line_pending": {}, "line_parked": {}, "line_paths": {},
        "line_switch_index": {},
    }


def _write_goal_artifact(root, goal_id="goal-fix717", task_ref=TASK,
                         state="RUNNING", path_state=None, **extra):
    artifact = {
        "schema_version": 1, "goal_id": goal_id, "task_ref": task_ref,
        "state": state, "revision": 1, "rules_version": _ACTIVE_VERSION,
        "budget_config": {}, "budget_consumption": {}, "scope_ruling": {},
        "unauthorized_attempts": [], "obligations": [],
        "checkpoint_materialized": False, "transition_history": [],
        "path_state": _default_path_state(),
    }
    if path_state:
        artifact["path_state"].update(path_state)
    artifact.update(extra)
    path = Path(root) / ".governance" / "goal-bridge" / (goal_id + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path, artifact


def _seed_review_event_on(gov, task, round_n, verdict, *, gate="G6",
                          unit=None, day="2026-12-27"):
    import authority_ledger
    from datetime import datetime, timezone
    unit = unit or task
    payload = {
        "review_id": "REVIEW-{0}-R{1}".format(task, round_n),
        "task_id": task, "round": round_n, "verdict": verdict,
        "reviewer": "Code Reviewer", "report_path": "report.md",
        "report_sha256": "0" * 64, "commit": "git:unavailable",
        "worktree": "clean", "bindings": [], "scope": "full",
        "loop_binding": {"unit": unit, "gate": gate,
                         "iteration": 0, "attempt": round_n},
    }
    stamp = datetime.fromisoformat(day + "T12:00:00+00:00").astimezone(
        timezone.utc)
    authority_ledger.LedgerWriter(
        gov, actor="review_record", now_fn=lambda: stamp).transact(
        [("review_recorded", payload)])


def _status_text(root, goal_id="goal-fix717"):
    proc = _run_cli(root, "goal-bridge", "--action", "status",
                    "--goal", goal_id, "--text")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def _line_value(text, prefix):
    for line in text.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    return None


def _goal_command_argv(command, *, path_id="path-2", idea="Narrow the failing step",
                       extra_evidence=None):
    argv = shlex.split(command)
    argv = _substitute(argv, {
        "<path-id>": path_id, "<menu-id>": "narrow-step",
        "<idea>": idea, "<unresolved finding>": "Still failing",
    })
    if extra_evidence:
        for index, token in enumerate(argv):
            if index and argv[index - 1] == "--stagnation-evidence":
                argv[index] = token + " " + extra_evidence
    return argv


class Fix717TestCase(unittest.TestCase):
    def setUp(self):
        # P11: these fixtures are dated 2026-12-27 (DAY).  Pin the
        # historical path-record cut-off to that same fixture day so the
        # task-line judgment cases stay judged after the release-day
        # constant moved to 2026-12-28 at candidate re-freeze C4 (K2 design
        # line 64, addendum G-11, release checklist step 2).
        from datetime import date as _date
        from checks import review_fuse
        patcher = mock.patch.object(
            review_fuse, "PATH_RECORD_EFFECTIVE_DATE", _date(2026, 12, 27))
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gov = _prepare_project(self.root)


class ReplayCSequenceTests(Fix717TestCase):
    """Design §6 item 1 / addendum 1 A6: the complete replay C sequence."""

    def test_full_sequence_two_recoveries_then_park(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        baseline_events = 0
        log_path = self.gov / "loop-event-log.jsonl"
        if log_path.is_file():
            baseline_events = len([
                line for line in log_path.read_text(encoding="utf-8").splitlines()
                if line.strip()])
        question_before = {
            str(p.relative_to(self.gov)): p.read_bytes()
            for p in self.gov.rglob("*question*") if p.is_file()}
        summaries = {}
        resume_event_deltas = []
        guidance_rounds = []
        switch_types = [item["id"] for item in gb.SWITCH_MENU]
        switch_count = 0

        def register(round_n):
            summary = _register(self.root, round_n=round_n)
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
            guidance = summary.get("next_round_guidance")
            if guidance and "the limit is reached" in guidance:
                guidance_rounds.append(round_n)
            return summary

        def do_switch(round_n):
            nonlocal switch_count
            summary = summaries[round_n]
            guidance = summary["next_round_guidance"]
            review_id = "REVIEW-{0}-R{1}".format(TASK, round_n)
            proc = _run_task_guidance(
                self.root, guidance, review_id=review_id,
                switch_type=switch_types[switch_count])
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            switch_count += 1
            return json.loads(proc.stdout)

        def resume(n):
            evidence = self.root / "resolution-{0}.md".format(n)
            evidence.write_text("resolution {0}\n".format(n), encoding="utf-8")
            before = len(log_path.read_text(encoding="utf-8").splitlines()) \
                if log_path.is_file() else 0
            result = loop_workflow.resume(
                self.root, TASK, evidence.name, "coordinator")
            after_lines = (log_path.read_text(encoding="utf-8").splitlines()
                           if log_path.is_file() else [])
            resume_event_deltas.append(
                [json.loads(line) for line in after_lines[before:]
                 if line.strip()])
            return result

        for round_n in (0, 1, 2):
            register(round_n)
        register(3)
        self.assertIn(3, guidance_rounds)
        self.assertIn("NEEDS_CHANGE 4 in the review path window",
                      summaries[3]["next_round_guidance"])
        self.assertEqual("ok", summaries[3]["path_window"]["state"])
        self.assertEqual(4, summaries[3]["path_window"]["nc"])
        switched = do_switch(3)
        self.assertEqual(1, switched["task_line"]["count"])
        resumed = resume(1)
        self.assertEqual("active", resumed["runtime_status"])
        self.assertEqual(0, resumed["loop_state"]["loop_count"])
        self.assertFalse(resumed["loop_state"]["fuse"]["tripped"])
        register(4)
        self.assertEqual({"line": "task", "state": "ok", "nc": 1,
                          "limit": 3, "switches": 1},
                         {k: summaries[4]["path_window"][k]
                          for k in ("line", "state", "nc", "limit",
                                    "switches")})
        self.assertNotIn("next_round_guidance", summaries[4])
        for round_n in (5, 6, 7):
            register(round_n)
        self.assertIn(7, guidance_rounds)
        self.assertIn("NEEDS_CHANGE 4 in the review path window",
                      summaries[7]["next_round_guidance"])
        switched = do_switch(7)
        self.assertEqual(2, switched["task_line"]["count"])
        resumed = resume(2)
        self.assertEqual("active", resumed["runtime_status"])
        register(8)
        self.assertEqual(1, summaries[8]["path_window"]["nc"])
        self.assertEqual(2, summaries[8]["path_window"]["switches"])
        for round_n in (9, 10, 11):
            register(round_n)
        self.assertIn(11, guidance_rounds)
        switched = do_switch(11)
        self.assertTrue(switched["task_line"]["parked"])
        state = gb.task_line_state(self.gov, TASK)
        self.assertTrue(state["parked_row"])
        parked_unit = _runtime_unit(self.root, TASK)
        self.assertEqual("blocked", parked_unit["runtime_status"])
        log_path = self.gov / "loop-event-log.jsonl"
        ledger_path = self.gov / "authority-ledger" / "events.jsonl"
        evidence_path = self.gov / "evidence-log.md"
        log_before_refusal = log_path.read_bytes()
        ledger_before_refusal = ledger_path.read_bytes()
        evidence_before_refusal = evidence_path.read_bytes()
        events = [json.loads(line) for line in log_before_refusal.decode(
            "utf-8").splitlines() if line.strip()]
        before_third_refusal = len(events)
        refused = _register(self.root, round_n=12, record_only=True,
                            gate_id=None)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        self.assertEqual([3, 7, 11], guidance_rounds)
        question_after = {
            str(p.relative_to(self.gov)): p.read_bytes()
            for p in self.gov.rglob("*question*") if p.is_file()}
        self.assertEqual(question_before, question_after)
        # Two recovery events only (phase_enter plan after the start baseline),
        # each delta carrying exactly one phase_enter -> plan for this unit.
        self.assertEqual(2, len(resume_event_deltas))
        for delta in resume_event_deltas:
            phase_events = [event for event in delta
                            if event.get("event_type") == "phase_enter"]
            self.assertEqual(1, len(phase_events), delta)
            self.assertEqual("plan", phase_events[0].get("to_phase"))
            self.assertEqual(TASK, phase_events[0].get("unit_id"))
            self.assertTrue(all(event.get("unit_id") == TASK
                                for event in delta), delta)
        log_after = log_path.read_bytes()
        self.assertEqual(log_before_refusal, log_after)
        self.assertEqual(ledger_before_refusal, ledger_path.read_bytes())
        self.assertEqual(evidence_before_refusal, evidence_path.read_bytes())
        events_after = [json.loads(line) for line in log_after.decode(
            "utf-8").splitlines() if line.strip()]
        self.assertEqual(before_third_refusal, len(events_after))
        self.assertEqual(events, events_after)
        resumes = [event for event in events_after[baseline_events:]
                   if event.get("event_type") == "phase_enter"
                   and event.get("to_phase") == "plan"]
        self.assertEqual(2, len(resumes))
        self.assertFalse((self.gov / "review-FIX-991-R12.md").exists())


class WindowReplayTests(Fix717TestCase):
    """Design §6 items 2–4 and addendum 2 B2 / addendum 3 C4."""

    def _path_rows(self):
        rows, error = gb.task_line_rows(self.gov, TASK)
        self.assertIsNone(error)
        return rows

    def test_verified_records_accept_r3_r7_r11_and_reject_duplicates(self):
        for round_n in range(12):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE")
        for n, round_n in enumerate((3, 7, 11), 1):
            result = _append_path(
                self.root, n=n, path_trigger_id="t-{0}".format(n),
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, round_n),
                path_switch_type=["narrow-step", "probe-prototype",
                                  "research-precedent"][n - 1])
            self.assertFalse(result.get("error"), result)
            if n == 3:
                self.assertTrue(result["task_line"]["parked"])
        # Duplicate trigger round and a foreign-task trigger round are direct
        # writes (writer would accept the shape); the shared verifier rejects.
        _append_raw_evidence(
            self.root, TASK, "换路径",
            "重复触发轮行。" + GOAL_TEXT,
            BASIS + " path-switch evidence: trigger_id=dup; "
                    "trigger_review=REVIEW-{0}-R3; switch_type=swap-actor-or-tool; "
                    "line=record_only; unresolved_findings=duplicate".format(TASK))
        _append_raw_evidence(
            self.root, TASK, "换路径",
            "别的任务触发轮。" + GOAL_TEXT,
            BASIS + " path-switch evidence: trigger_id=other; "
                    "trigger_review=REVIEW-FIX-992-R4; switch_type=replan-from-goal; "
                    "line=record_only; unresolved_findings=foreign")
        accepted, rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        self.assertEqual(
            ["REVIEW-{0}-R{1}".format(TASK, n) for n in (3, 7, 11)],
            [item["trigger_review"] for item in accepted])
        reasons = {item["evd_id"]: item["reason"] for item in rejected}
        self.assertEqual(2, len(reasons))
        self.assertTrue(any("重复" in reason for reason in reasons.values()),
                        reasons)
        self.assertTrue(any("任务" in reason for reason in reasons.values()),
                        reasons)

    def test_history_goal_and_unmarked_rows_are_not_boundaries(self):
        historical = _append_path(
            self.root, n=1, date="2026-12-19",
            path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(historical.get("error"), historical)
        goal_row = _append_path(
            self.root, n=2, path_trigger_review="REVIEW-{0}-R7".format(TASK),
            path_switch_type="probe-prototype", path_line="goal=goal-x")
        self.assertFalse(goal_row.get("error"), goal_row)
        _append_raw_evidence(
            self.root, TASK, "换路径", "没有标记的直接写入。" + GOAL_TEXT,
            BASIS + " direct write without marker")
        accepted, rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        self.assertEqual([], accepted)
        self.assertEqual(1, len(rejected))
        self.assertEqual("field", rejected[0]["category"])
        self.assertIn("marker", rejected[0]["reason"].lower())

    def test_before_round_excludes_current_and_later_rows(self):
        _append_path(self.root, n=1, path_trigger_review="REVIEW-{0}-R3".format(TASK))
        accepted, rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=3, before_round=3)
        self.assertEqual([], accepted)
        self.assertEqual([], rejected)

    def test_no_conclusion_raises_value_error(self):
        (self.gov / "authority-ledger").mkdir(parents=True, exist_ok=True)
        (self.gov / "authority-ledger" / "events.jsonl").write_text(
            "{not json}\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            gb.verified_task_line_path_records(
                self.gov, TASK, rows=None, max_rounds=3, before_round=None)

    def test_v7_reports_rejected_rows_and_task_part_mismatch(self):
        from checks import review_domain
        for round_n in range(4):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE")
        _append_path(self.root, n=1, path_trigger_review="REVIEW-{0}-R3".format(TASK))
        _append_raw_evidence(
            self.root, TASK, "换路径",
            "别的任务触发轮。" + GOAL_TEXT,
            BASIS + " path-switch evidence: trigger_id=other; "
                    "trigger_review=REVIEW-FIX-992-R3; switch_type=probe-prototype; "
                    "line=record_only; unresolved_findings=foreign")
        _append_raw_evidence(
            self.root, TASK, "换路径",
            "重复触发轮。" + GOAL_TEXT,
            BASIS + " path-switch evidence: trigger_id=dup; "
                    "trigger_review=REVIEW-{0}-R3; switch_type=swap-actor-or-tool; "
                    "line=record_only; unresolved_findings=dup".format(TASK))
        violations, disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        text = "\n".join(item["reason"] for item in violations)
        self.assertIn("任务级路径行", text)
        self.assertIn("任务部分不同", text)
        self.assertIn("没有通过核验", text)


class PathWindowOutputTests(Fix717TestCase):
    """Design 4.1 path_window contract and addendum 1 A7 note 2."""

    def test_path_window_ok_and_replay_are_stable(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        first = _register(self.root, round_n=0)
        self.assertNotIn("error", first, first)
        face = first["path_window"]
        self.assertEqual("task", face["line"])
        self.assertEqual("ok", face["state"])
        self.assertEqual(1, face["nc"])
        self.assertEqual(3, face["limit"])
        self.assertEqual(0, face["switches"])
        replay = _register(self.root, round_n=0)
        self.assertEqual(face, replay["path_window"])

    def test_task_window_counts_across_gates_for_same_task(self):
        loop_workflow.start(self.root, unit_id=TASK + "-a", task=TASK,
                            tier="setup", gate="G2",
                            goal="Gate two work",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id=TASK + "-b", task=TASK,
                            tier="setup", gate="G1",
                            goal="Gate one work",
                            acceptance="The specified behavior is observed")
        first = _register(
            self.root, task_id=TASK, round_n=0, unit_id=TASK + "-a",
            gate_id="G2", reviewer="Requirement Reviewer")
        self.assertNotIn("error", first, first)
        self.assertEqual("task", first["path_window"]["line"])
        self.assertEqual(1, first["path_window"]["nc"])
        second = _register(
            self.root, task_id=TASK, round_n=1, unit_id=TASK + "-b",
            gate_id="G1", reviewer="Requirement Reviewer")
        self.assertNotIn("error", second, second)
        self.assertEqual("task", second["path_window"]["line"])
        self.assertEqual(2, second["path_window"]["nc"])

    def test_third_input_path_window_is_not_applicable_alias(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m", tier="inner",
                            goal="Alias unit", acceptance="observed")
        summary = _register(
            self.root, task_id="FIX-690.c3m", round_n=0,
            unit_id="FIX-690.c3m", gate_id=None, record_only=True,
            reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        face = summary["path_window"]
        self.assertEqual("alias:FIX-690.c3m", face["line"])
        self.assertEqual("not_applicable", face["state"])
        self.assertIsNone(face["nc"])
        self.assertIsNone(face["limit"])
        self.assertIsNone(face["switches"])
        self.assertTrue(face.get("reason"))


class ParkingIsolationTests(Fix717TestCase):
    """Addendum 3 C1 / addendum 4 D3-D6 / addendum 5 E1-E4."""

    def _park_task_line(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        state = gb.task_line_state(self.gov, TASK)
        self.assertTrue(state["parked_row"])
        return state["parked_row"]

    def test_goal_line_row_does_not_unpark_task_line(self):
        self._park_task_line()
        new_evd = _add_new_evd(self.root)
        goal_row = _append_path(
            self.root, n=4, path_switch_type="swap-actor-or-tool",
            path_trigger_review="REVIEW-{0}-R12".format(TASK),
            path_line="goal=goal-x",
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(goal_row.get("error"), goal_row)
        state = gb.task_line_state(self.gov, TASK)
        self.assertTrue(state["parked_row"])
        self.assertEqual(state["parked_row"], gb.task_line_parked_row(self.gov, TASK))
        refused = review_record.line_parked_guard(TASK, "G6", 12, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        self.assertEqual("line_parked", refused["details"]["cause_key"])

    def test_unmarked_direct_row_does_not_unpark_task_line(self):
        self._park_task_line()
        _append_raw_evidence(
            self.root, TASK, "换路径", "没有标记的直接写入。" + GOAL_TEXT,
            BASIS + " direct write")
        self.assertTrue(gb.task_line_parked_row(self.gov, TASK))
        refused = review_record.line_parked_guard(TASK, "G6", 12, governance_dir=self.gov)
        self.assertEqual("line_parked", refused["details"]["cause_key"])

    def test_invalid_marker_rows_do_not_unpark_with_or_without_bridge(self):
        self._park_task_line()
        for trigger in ("REVIEW-{0}-R12".format(TASK),):
            _append_raw_evidence(
                self.root, TASK, "换路径", "换法类型不在菜单。" + GOAL_TEXT,
                BASIS + " path-switch evidence: trigger_id=bad-1; "
                        "trigger_review={0}; switch_type=not-a-menu-id; "
                        "line=record_only; unresolved_findings=bad".format(trigger))
            _append_raw_evidence(
                self.root, TASK, "换路径", "触发号首字符不合法。" + GOAL_TEXT,
                BASIS + " path-switch evidence: trigger_id=-bad-trigger; "
                        "trigger_review={0}; switch_type=swap-actor-or-tool; "
                        "line=record_only; unresolved_findings=bad".format(trigger))
        for bridge in (gb, types.SimpleNamespace()):
            with mock.patch.dict(sys.modules, {"goal_bridge": bridge}):
                state = gb.task_line_state(self.gov, TASK)
                self.assertTrue(state["parked_row"], state)
                self.assertEqual(state["parked_row"],
                                 review_record._task_line_parked_row(self.gov, TASK))
                refused = review_record.line_parked_guard(
                    TASK, "G6", 12, governance_dir=self.gov)
                self.assertIsNotNone(refused, refused)
                self.assertEqual("line_parked", refused["details"]["cause_key"])

    def test_formal_recovery_row_unparks_in_both_bridge_environments(self):
        self._park_task_line()
        new_evd = _add_new_evd(self.root)
        for bridge in (gb, types.SimpleNamespace()):
            with mock.patch.dict(sys.modules, {"goal_bridge": bridge}):
                refused = review_record.line_parked_guard(
                    TASK, "G6", 10, governance_dir=self.gov)
                self.assertIsNotNone(refused)
                self.assertEqual("line_parked",
                                 refused["details"]["cause_key"])
        # Formal recovery uses the parked handoff's original trigger round R9.
        result = _append_path(
            self.root, n=4, path_switch_type="swap-actor-or-tool",
            path_trigger_review="REVIEW-{0}-R9".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(result.get("error"), result)
        for bridge in (gb, types.SimpleNamespace()):
            with mock.patch.dict(sys.modules, {"goal_bridge": bridge}):
                self.assertIsNone(review_record._task_line_parked_row(
                    self.gov, TASK))
                self.assertIsNone(review_record.line_parked_guard(
                    TASK, "G6", 10, governance_dir=self.gov))

    def test_parking_handoff_uses_same_op_and_adjacent_rows(self):
        parked_row = self._park_task_line()
        handoff = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(handoff and handoff.get("ok"), handoff)
        self.assertEqual(parked_row, handoff["parked_row"])
        self.assertEqual("REVIEW-{0}-R9".format(TASK),
                         handoff["trigger_review"])
        # Insert an unrelated same-task path row between main and parking:
        # the abnormal fixture must have no conclusion, not a fake trigger.
        rows = _evidence_rows(self.root)
        main_row = next(cells for cells in rows
                        if cells[2] == "换路径" and cells[0] == handoff["main_row"])
        parking = next(cells for cells in rows if cells[2] == "换路径-停放")
        (self.gov / "evidence-log.md").write_text(
            EVIDENCE_HEADER
            + "| {0} | {1} | {2} | {3} | {4} | {5} | {6} | {7} | {8} | {9} |\n".format(*main_row)
            + "| EVD-900 | {0} | 换路径 | inserted | 事实依据 | - | coordinator | {1} | G6 | 已登记 |\n".format(TASK, DAY)
            + "| {0} | {1} | {2} | {3} | {4} | {5} | {6} | {7} | {8} | {9} |\n".format(*parking),
            encoding="utf-8")
        broken = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(broken)
        self.assertFalse(broken["ok"])
        self.assertIsNone(broken["trigger_review"])
        self.assertTrue(broken.get("diagnostic"))

    def test_unverifiable_handoff_refusal_is_diagnostic_first_template_raw(self):
        from governance_readers import TASK_PATH_SWITCH_COMMAND
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "| EVD-800 | {0} | 换路径 | Earlier switch row | 事实依据 | - "
            "| coordinator | 2026-11-01 | G6 | 已登记 |\n"
            "| EVD-801 | {0} | 换路径-停放 | Line parked | 事实依据 | - "
            "| coordinator | 2026-11-02 | G6 | 已停放 |\n".format(TASK),
            encoding="utf-8")
        refused = review_record.line_parked_guard(
            TASK, "G6", 9, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        text = refused["error"]
        self.assertIn("EVD-801", text)
        self.assertIn("EVD-800", text)
        self.assertIn(TASK_PATH_SWITCH_COMMAND, text)
        self.assertIn("以下仅为参数格式示例，当前不可执行", text)
        self.assertLess(text.index("EVD-801"),
                        text.index("以下仅为参数格式示例"))
        self.assertNotIn("REVIEW-{task}-R{n} ", text.replace(
            TASK_PATH_SWITCH_COMMAND, ""))
        for placeholder in ("<task-id>", "<trigger-id>",
                            "<REVIEW-{task}-R{n}>", "<menu-id>",
                            "<unresolved finding>"):
            self.assertIn(placeholder, text)

    def test_reverse_archive_distribution_handoff_has_no_conclusion(self):
        # Addendum 4 D5 / addendum 5 E4: the formal archive entry does not
        # produce parking-in-archive/main-in-hot; an isolated abnormal fixture
        # must yield an integrity diagnostic, never a fabricated trigger or a
        # command with real substituted values.
        from governance_readers import TASK_PATH_SWITCH_COMMAND
        parked_row = self._park_task_line()
        handoff_before = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(handoff_before and handoff_before.get("ok"))
        main_row = handoff_before["main_row"]
        hot = self.gov / "evidence-log.md"
        lines = hot.read_text(encoding="utf-8").splitlines()
        parking_line = next(line for line in lines
                            if line.strip().startswith("| {0} |".format(parked_row)))
        kept = [line for line in lines if line != parking_line]
        hot.write_text("\n".join(kept) + "\n", encoding="utf-8")
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True, exist_ok=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            parking_line + "\n", encoding="utf-8")
        self.assertEqual(parked_row, gb.task_line_parked_row(self.gov, TASK))
        self.assertEqual(parked_row,
                         gb.task_line_state(self.gov, TASK)["parked_row"])
        handoff = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(handoff)
        self.assertFalse(handoff["ok"], handoff)
        self.assertIsNone(handoff["trigger_review"])
        self.assertTrue(handoff.get("diagnostic"))
        refused = review_record.line_parked_guard(
            TASK, "G6", 9, governance_dir=self.gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("line_parked", refused["details"]["cause_key"])
        text = refused["error"]
        self.assertIn(TASK_PATH_SWITCH_COMMAND, text)
        self.assertIn("以下仅为参数格式示例，当前不可执行", text)
        self.assertNotIn("REVIEW-{0}-R9".format(TASK), text.replace(
            TASK_PATH_SWITCH_COMMAND, ""))
        self.assertNotIn(main_row, text.split("以下仅为参数格式示例")[0]
                         .replace(parked_row, ""))

    def test_archived_formal_rows_handoff_still_resolves(self):
        # Formal archive command: move completed task rows into the archive.
        from unittest import mock as _mock
        import archive
        parked_row = self._park_task_line()
        (self.gov / "plan-tracker.md").write_text(
            "# Fixture\n\n### 优先级一览\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| P0 | {0} | task line | — | 1.0.0 | TBD | 已完成 |\n".format(TASK),
            encoding="utf-8")
        with _mock.patch.object(archive, "ROOT", self.root), \
                _mock.patch.object(archive, "PLUGIN_ROOT", self.root):
            result = archive.migrate_by_version(
                "1.0.0", "1.0.0", dry_run=False, migrate_evidence=True)
        self.assertTrue(result.get("success"), result)
        self.assertGreaterEqual(result.get("evidence_archived", 0), 2, result)
        state = gb.task_line_state(self.gov, TASK)
        self.assertTrue(state["parked_row"])
        handoff = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(handoff and handoff.get("ok"), handoff)
        self.assertEqual(parked_row, handoff["parked_row"])
        self.assertEqual("REVIEW-{0}-R9".format(TASK), handoff["trigger_review"])
        # Formal archive moved both rows to the cold volume; the hot ledger no
        # longer holds them and the task-filtered read still resolves them.
        hot_text = (self.gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn(parked_row, hot_text)
        archive_files = list((self.gov / "archive" / "evidence").glob("*.md"))
        self.assertTrue(archive_files)
        archived_text = "\n".join(
            path.read_text(encoding="utf-8") for path in archive_files)
        self.assertIn(parked_row, archived_text)
        self.assertIn(handoff["main_row"], archived_text)
        rows, error = gb.task_line_rows(self.gov, TASK)
        self.assertIsNone(error)
        self.assertTrue(rows)


class StatusSurfaceTests(Fix717TestCase):
    """Design 4.2 / addendum 1 A3 / addendum 2 B3 / addendum 5 E2."""

    def _park_and_start(self, *, tier="setup", gate="G2"):
        loop_workflow.start(self.root, unit_id=TASK, tier=tier, gate=gate,
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)

    def test_active_unit_parked_task_line_hides_rework_and_gives_guidance(self):
        self._park_and_start()
        status = _loop_status(self.root, TASK)
        unit = status["units"][0] if "units" in status else status
        review_line = unit["review_line"]
        self.assertEqual("parked", review_line["task"]["state"])
        self.assertTrue(review_line["task"]["parked_row"])
        action = unit["next_action"]
        self.assertIn("parked", action[:100].lower())
        self.assertIn("new information", action[:100].lower())
        self.assertNotIn("Rework the recorded finding", action)
        self.assertNotIn("run loop resume", action)
        self.assertIn("evidence-append --type 换路径", action)

    def test_blocked_fuse_parked_line_offers_conditional_resume_only(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        # Drive the loop into a fuse-tripped blocked state first.
        for round_n in range(4):
            summary = _register(self.root, round_n=round_n, gate_id="G2",
                                unit_id=TASK)
            self.assertNotIn("error", summary, summary)
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        unit = _runtime_unit(self.root, TASK)
        self.assertEqual("blocked", unit["runtime_status"])
        self.assertTrue(unit["loop_state"]["fuse"]["tripped"])
        status = _loop_status(self.root, TASK)
        action = status["next_action"] if "next_action" in status else status["units"][0]["next_action"]
        self.assertIn("parked", action[:100].lower())
        self.assertIn("loop resume", action)
        self.assertIn("新信息登记成功之后", action)
        self.assertNotIn("run loop resume", action[:100])

    def test_unverifiable_handoff_next_action_verifies_first_without_resume(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(self.root, round_n=round_n, gate_id="G2",
                                unit_id=TASK)
            self.assertNotIn("error", summary, summary)
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        # Drop the same-write main row: the parking handoff has no conclusion.
        ledger = self.gov / "evidence-log.md"
        kept = [line for line in ledger.read_text(encoding="utf-8").splitlines()
                if not line.strip().startswith("| EVD-3 |")]
        ledger.write_text("\n".join(kept) + "\n", encoding="utf-8")
        status = _loop_status(self.root, TASK)
        unit = status["units"][0] if "units" in status else status
        task_face = unit["review_line"]["task"]
        self.assertEqual("parked", task_face["state"])
        self.assertTrue(task_face.get("unverifiable"))
        self.assertNotIn("command", task_face)
        action = unit["next_action"]
        self.assertIn("parked", action[:100].lower())
        self.assertIn("verify first", action[:100].lower())
        self.assertNotIn("新信息登记成功之后再", action)
        self.assertNotIn("loop resume", action)

    def test_ledger_unreadable_shows_unverified_without_rework_action(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        ledger_dir = self.gov / "authority-ledger"
        ledger_dir.mkdir(parents=True, exist_ok=True)
        (ledger_dir / "events.jsonl").write_text(
            "{not json\n", encoding="utf-8")
        proc = _run_cli(self.root, "loop", "status", "--unit", TASK, "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        status = json.loads(proc.stdout)
        unit = status.get("units", [status])[0]
        self.assertEqual("unverified", unit["review_line"]["task"]["state"])
        self.assertNotIn("Rework the recorded finding", unit["next_action"])
        self.assertNotIn("run loop resume", unit["next_action"])

    def test_goal_line_parked_suppresses_actions_even_without_bridge(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "path_state": {
                "line_parked": {TASK + ":G2": {
                    "trigger_id": "park-token",
                    "parked_at": "2026-12-27T00:00:00",
                    "handoff": {"trigger_id": "park-token",
                                "trigger_review": "REVIEW-{0}-R3".format(TASK)}}},
                "line_paths": {}, "line_pending": {},
            },
        }), encoding="utf-8")
        for env in (None, "off"):
            patcher = (mock.patch.dict(os.environ, {"GOVERNANCE_GOAL_BRIDGE": env})
                       if env else mock.patch.dict(os.environ, {}, clear=False))
            with patcher:
                status = _loop_status(self.root, TASK)
                unit = status["units"][0] if "units" in status else status
                self.assertEqual("parked", unit["review_line"]["goal"]["state"])
                action = unit["next_action"]
                self.assertIn("parked", action[:100].lower())
                self.assertNotIn("Rework the recorded finding", action)

    def test_recovered_goal_marker_is_not_parked(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "path_state": {
                "line_parked": {TASK + ":G2": {
                    "trigger_id": "park-token",
                    "parked_at": "2026-12-27T00:00:00",
                    "handoff": {"trigger_id": "park-token",
                                "trigger_review": "REVIEW-{0}-R3".format(TASK)}}},
                "line_paths": {TASK + ":G2": [
                    {"path_id": "p1", "recorded_at": "2026-12-27T09:00:00"}]},
                "line_pending": {},
            },
        }), encoding="utf-8")
        status = _loop_status(self.root, TASK)
        unit = status["units"][0] if "units" in status else status
        self.assertNotEqual("parked",
                            unit["review_line"].get("goal", {}).get("state"))


    def test_parked_line_step_gate_resume_outputs_have_no_current_guidance(self):
        # Design 4.2 last paragraph: loop step / loop gate / loop resume do not
        # independently emit unconditional rework or immediate-resume guidance
        # while the line is parked; historical gate reasons stay historical.
        guidance_phrases = (
            "Rework the recorded finding and repeat its acceptance check.",
            "Fuse tripped: do not ask the user.",
        )
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        stepped = loop_workflow.step(self.root, TASK, "act")
        self.assertNotIn("next_action", stepped)
        for phrase in guidance_phrases:
            self.assertNotIn(phrase, json.dumps(stepped, ensure_ascii=False))

        # Blocked-by-fuse parked unit: resume and gate replay keep historical
        # reasons but add no current unconditional guidance.
        blocked_root = self.root / "blocked-parked"
        blocked_root.mkdir()
        blocked_gov = _prepare_project(blocked_root)
        loop_workflow.start(blocked_root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(blocked_root, round_n=round_n, gate_id="G2",
                                reviewer="Requirement Reviewer")
            self.assertNotIn("error", summary, summary)
        for n in (1, 2, 3):
            result = _append_path(
                blocked_root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        (blocked_root / "resolution.md").write_text(
            "resolution evidence\n", encoding="utf-8")
        resumed = loop_workflow.resume(
            blocked_root, TASK, "resolution.md", "coordinator")
        self.assertNotIn("next_action", resumed)
        for phrase in guidance_phrases:
            self.assertNotIn(phrase, json.dumps(resumed, ensure_ascii=False))
        gate_out = loop_workflow.gate_review(
            blocked_root, TASK, "G2", "REVIEW-{0}-R0".format(TASK))
        self.assertNotIn("next_action", gate_out)
        for phrase in guidance_phrases:
            self.assertNotIn(phrase, json.dumps(gate_out, ensure_ascii=False))
        # The gate reason remains the recorded historical fact (not rewritten).
        unit = loop_workflow._unit(
            loop_workflow._payload(loop_workflow.runtime_path(blocked_root)),
            TASK)
        self.assertEqual(unit["gate_history"][0].get("reason"),
                         gate_out.get("reason"))


class CommandShapeTests(Fix717TestCase):
    """Design 4.3 / addendum 1 A5 / addendum 2 B5 / addendum 5 E2."""

    def test_three_command_shapes_and_docs_are_aligned(self):
        from governance_readers import (GOAL_PATH_SWITCH_COMMAND,
                                        GOAL_WHOLE_PATH_SWITCH_COMMAND,
                                        TASK_PATH_SWITCH_COMMAND)
        self.assertIn("--goal <goal-id>", GOAL_WHOLE_PATH_SWITCH_COMMAND)
        self.assertIn("--unresolved-findings", GOAL_WHOLE_PATH_SWITCH_COMMAND)
        self.assertIn("--stagnation-evidence", GOAL_WHOLE_PATH_SWITCH_COMMAND)
        self.assertNotIn("--line-key", GOAL_WHOLE_PATH_SWITCH_COMMAND)
        self.assertNotIn("trigger_review", GOAL_WHOLE_PATH_SWITCH_COMMAND)
        protocol = (_INFRA_DIR.parent / "references" /
                    "behavior-protocol.md").read_text(encoding="utf-8")
        tools = (_INFRA_DIR / "TOOLS.md").read_text(encoding="utf-8")
        for command in (TASK_PATH_SWITCH_COMMAND, GOAL_PATH_SWITCH_COMMAND,
                        GOAL_WHOLE_PATH_SWITCH_COMMAND):
            self.assertIn(command, protocol)
            self.assertIn(command, tools)

    def test_whole_goal_command_works_through_real_entry(self):
        from governance_readers import GOAL_WHOLE_PATH_SWITCH_COMMAND
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {},
                           "path_start_usage": {}, "ended_reason": None}],
                "switch_pending": True,
                "pending_switch": {"trigger_id": "trig-1", "reason": "budget"},
                "parked": False, "consecutive_empty_paths": 0,
                "path_has_accepted": False, "empty_segment_path_ids": [],
                "refusals": 0, "refusal_history": [],
                "line_pending": {}, "line_parked": {}, "line_paths": {},
                "line_switch_index": {},
            },
        }), encoding="utf-8")
        command = (GOAL_WHOLE_PATH_SWITCH_COMMAND
                   .replace("<goal-id>", "goal-fix717")
                   .replace("<path-id>", "path-2")
                   .replace("<menu-id>", "narrow-step")
                   .replace("<idea>", "Narrow the failing step")
                   .replace("<unresolved finding>", "Still failing")
                   .replace("<trigger-id>", "trig-1"))
        proc = _run_cli(self.root, *shlex.split(command))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual("path-2", payload["current_path_id"])

    def test_status_text_prints_whole_command_only_when_pending(self):
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        base = {
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {},
                           "path_start_usage": {}, "ended_reason": None}],
                "switch_pending": False, "pending_switch": None,
                "parked": False, "consecutive_empty_paths": 0,
                "path_has_accepted": False, "empty_segment_path_ids": [],
                "refusals": 0, "refusal_history": [],
                "line_pending": {}, "line_parked": {}, "line_paths": {},
                "line_switch_index": {},
            },
        }
        artifact.write_text(json.dumps(base), encoding="utf-8")
        proc = _run_cli(self.root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717", "--text")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("--action path-switch", proc.stdout)
        base["path_state"]["switch_pending"] = True
        base["path_state"]["pending_switch"] = {"trigger_id": "trig-1"}
        artifact.write_text(json.dumps(base), encoding="utf-8")
        proc = _run_cli(self.root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717", "--text")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("--action path-switch --goal goal-fix717",
                      proc.stdout)
        self.assertIn("--unresolved-findings", proc.stdout)
        self.assertIn("trigger_id=trig-1", proc.stdout)

    def test_path_switch_error_uses_whole_command_without_line_key(self):
        from governance_readers import GOAL_WHOLE_PATH_SWITCH_COMMAND
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {},
                           "path_start_usage": {}, "ended_reason": None}],
                "switch_pending": True,
                "pending_switch": {"trigger_id": "trig-1"},
                "parked": False, "consecutive_empty_paths": 0,
                "path_has_accepted": False, "empty_segment_path_ids": [],
                "refusals": 0, "refusal_history": [],
                "line_pending": {}, "line_parked": {}, "line_paths": {},
                "line_switch_index": {},
            },
        }), encoding="utf-8")
        err = gb._path_switch_error(json.loads(artifact.read_text(encoding="utf-8")))
        self.assertIn(GOAL_WHOLE_PATH_SWITCH_COMMAND.replace(
            "<goal-id>", "goal-fix717").replace("<trigger-id>", "trig-1"),
            err["detail"])
        self.assertNotIn("--line-key", err["detail"])

    def test_goal_and_task_parked_guard_texts_use_real_handoff_values(self):
        from governance_readers import (GOAL_PATH_SWITCH_COMMAND,
                                        TASK_PATH_SWITCH_COMMAND)
        # Goal line parked with a same-write handoff.
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "path_state": {
                "line_parked": {TASK + ":G6": {
                    "trigger_id": "park-token",
                    "parked_at": "2026-12-27T00:00:00",
                    "handoff": {"trigger_id": "park-token",
                                "trigger_review": "REVIEW-{0}-R2".format(TASK)}}},
                "line_paths": {}, "line_pending": {},
            },
        }), encoding="utf-8")
        refused = review_record.line_parked_guard(
            TASK, "G6", 3, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        self.assertEqual("line_parked", refused["details"]["cause_key"])
        expected = (GOAL_PATH_SWITCH_COMMAND
                    .replace("<goal-id>", "goal-fix717")
                    .replace("<task>:<gate>", TASK + ":G6")
                    .replace("<trigger-id>", "park-token")
                    .replace("<REVIEW-{task}-R{n}>", "REVIEW-{0}-R2".format(TASK)))
        self.assertIn(expected, refused["error"])
        self.assertIn("Register new information first", refused["error"])

        # Task line parked with the same-write main/parking handoff.
        task_root = self.root / "task-parked"
        task_root.mkdir()
        task_gov = _prepare_project(task_root)
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                task_root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        refused = review_record.line_parked_guard(
            TASK, "G6", 9, governance_dir=task_gov)
        self.assertIsNotNone(refused)
        self.assertEqual("line_parked", refused["details"]["cause_key"])
        expected_task = (TASK_PATH_SWITCH_COMMAND
                         .replace("<task-id>", TASK)
                         .replace("<REVIEW-{task}-R{n}>",
                                  "REVIEW-{0}-R9".format(TASK)))
        self.assertIn(expected_task, refused["error"])
        self.assertIn("Register new information first", refused["error"])

    def test_status_text_goal_line_pending_and_parked_commands(self):
        from governance_readers import (GOAL_PATH_SWITCH_COMMAND,
                                        GOAL_WHOLE_PATH_SWITCH_COMMAND)
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        base = {
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {},
                           "path_start_usage": {}, "ended_reason": None}],
                "switch_pending": False, "pending_switch": None,
                "parked": False, "consecutive_empty_paths": 0,
                "path_has_accepted": False, "empty_segment_path_ids": [],
                "refusals": 0, "refusal_history": [],
                "line_pending": {TASK + ":G2": {
                    "trigger_id": "line-token",
                    "trigger_review": "REVIEW-{0}-R4".format(TASK)}},
                "line_parked": {TASK + ":G6": {
                    "trigger_id": "park-token",
                    "parked_at": "2026-12-27T00:00:00",
                    "handoff": {"trigger_id": "park-token",
                                "trigger_review": "REVIEW-{0}-R3".format(TASK)}}},
                "line_paths": {}, "line_switch_index": {},
            },
        }
        artifact.write_text(json.dumps(base), encoding="utf-8")
        for round_n in range(5):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE",
                               gate="G2")
        proc = _run_cli(self.root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717", "--text")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        # The ledger's current limit round R4 matches the persisted marker:
        # the command carries the real trigger id and round.
        expected_pending = (GOAL_PATH_SWITCH_COMMAND
                            .replace("<goal-id>", "goal-fix717")
                            .replace("<task>:<gate>", TASK + ":G2")
                            .replace("<trigger-id>", "line-token")
                            .replace("<REVIEW-{task}-R{n}>",
                                     "REVIEW-{0}-R4".format(TASK)))
        expected_parked = (GOAL_PATH_SWITCH_COMMAND
                           .replace("<goal-id>", "goal-fix717")
                           .replace("<task>:<gate>", TASK + ":G6")
                           .replace("<trigger-id>", "park-token")
                           .replace("<REVIEW-{task}-R{n}>",
                                    "REVIEW-{0}-R3".format(TASK)))
        self.assertIn("line_pending_command=" + TASK + ":G2=" + expected_pending,
                      proc.stdout)
        self.assertIn("line_parked_command=" + TASK + ":G6=" + expected_parked,
                      proc.stdout)
        self.assertNotIn("--line-key <task>:<gate>", proc.stdout)
        # A parked entry without the handoff trigger round has no conclusion:
        # print the verification path, never a command with an empty round.
        base["path_state"]["line_parked"] = {
            TASK + ":G6": {"trigger_id": "park-token",
                           "parked_at": "2026-12-27T00:00:00",
                           "handoff": {}}}
        artifact.write_text(json.dumps(base), encoding="utf-8")
        proc = _run_cli(self.root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717", "--text")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("line_parked_verify=goal-bridge --action status --goal goal-fix717",
                      proc.stdout)
        self.assertNotIn("line_parked_command=", proc.stdout)

    def test_goal_parked_error_uses_whole_command(self):
        from governance_readers import GOAL_WHOLE_PATH_SWITCH_COMMAND
        artifact = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps({
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": "PARKED", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False, "transition_history": [],
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None,
                           "idea": "", "accepted_results": 0,
                           "work_rounds": 0, "budget_lines": {},
                           "budget_triggered": {},
                           "path_start_usage": {}, "ended_reason": None}],
                "switch_pending": False, "pending_switch": None,
                "parked": True,
                "handoff": {"trigger_id": "trig-park"},
                "consecutive_empty_paths": 3, "path_has_accepted": False,
                "empty_segment_path_ids": [], "refusals": 0,
                "refusal_history": [], "line_pending": {}, "line_parked": {},
                "line_paths": {}, "line_switch_index": {},
            },
        }), encoding="utf-8")
        err = gb._goal_parked_error(json.loads(artifact.read_text(encoding="utf-8")))
        expected = (GOAL_WHOLE_PATH_SWITCH_COMMAND
                    .replace("<goal-id>", "goal-fix717")
                    .replace("<trigger-id>", "trig-park"))
        self.assertIn(expected, err["detail"])
        self.assertIn("--stagnation-evidence", err["detail"])


class AliasIdentityTests(Fix717TestCase):
    """Design 4.4 / addendum 1 A4 / addendum 3 C2 / addendum 4 D1 / E3."""

    def _alias_project(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m", task="FIX-690",
                            tier="inner", gate="G6", goal="Alias unit",
                            acceptance="The specified behavior is observed")

    def test_alias_uses_canonical_task_identity(self):
        self._alias_project()
        summary = _register(
            self.root, task_id="FIX-690.c3m", round_n=0, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("REVIEW-FIX-690-R0", summary["review_id"])
        self.assertEqual("FIX-690", summary["task_id"])
        self.assertEqual("FIX-690.c3m", summary["line"]["unit"])
        self.assertTrue((self.gov / "review-FIX-690-R0.md").is_file())
        events = [event for event in
                  __import__("authority_ledger").LedgerWriter(self.gov).events
                  if event.get("kind") == "review_recorded"]
        self.assertEqual("FIX-690", events[-1]["payload"]["task_id"])
        self.assertEqual("FIX-690.c3m",
                         events[-1]["payload"]["loop_binding"]["unit"])

    def test_old_alias_receipt_retry_replays_and_conflict_refuses(self):
        # Old alias-era receipt: unit's task_id was the dotted id.
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        old = _register(self.root, task_id="FIX-690.c3m", round_n=3,
                        gate_id="G6", unit_id="FIX-690.c3m",
                        reviewer="Code Reviewer")
        self.assertNotIn("error", old, old)
        self.assertEqual("REVIEW-FIX-690.c3m-R3", old["review_id"])
        runtime = loop_workflow.runtime_path(self.root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        data["flow_units"][0]["task_id"] = "FIX-690"
        runtime.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        # Original retry under the alias resolves to canonical task and replays
        # the original alias registration without new events.
        ledger_before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        replay = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="observation-3.md",
            report_text="Candidate observation 3.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", replay, replay)
        self.assertEqual("REVIEW-FIX-690.c3m-R3", replay["review_id"])
        self.assertEqual(ledger_before,
                         (self.gov / "authority-ledger" / "events.jsonl").read_bytes())
        self.assertFalse((self.gov / "review-FIX-690-R3.md").exists())
        # Changed report bytes conflict with the original alias receipt.
        changed = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="observation-3-changed.md",
            report_text="Candidate changed.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertIn("error", changed, changed)
        self.assertEqual("loop_gate_pending", changed.get("code"), changed)
        self.assertFalse((self.gov / "review-FIX-690-R3.md").exists())

    def test_canonical_receipt_priority_over_alias_receipt(self):
        # Build the coexistence fixture: a canonical receipt and an old
        # alias-era receipt for the same unit, round and reviewer.
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        canonical = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="canonical-report.md",
            report_text="Canonical report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", canonical, canonical)
        self.assertEqual("REVIEW-FIX-690-R3", canonical["review_id"])
        runtime = loop_workflow.runtime_path(self.root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        data["flow_units"][0]["task_id"] = "FIX-690.c3m"
        runtime.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        old = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="alias-report.md",
            report_text="Alias report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", old, old)
        self.assertEqual("REVIEW-FIX-690.c3m-R3", old["review_id"])
        data["flow_units"][0]["task_id"] = "FIX-690"
        runtime.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        # Canonical receipt priority: the alias request is handled by the
        # canonical receipt (replay or conflict), never by the alias lookup.
        replay = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="canonical-report.md",
            report_text="Canonical report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", replay, replay)
        self.assertEqual("REVIEW-FIX-690-R3", replay["review_id"])
        self.assertEqual(before,
                         (self.gov / "authority-ledger" / "events.jsonl").read_bytes())
        conflict = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="alias-report.md",
            report_text="Alias report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertIn("error", conflict, conflict)
        self.assertEqual("loop_gate_pending", conflict.get("code"), conflict)
        self.assertEqual(before,
                         (self.gov / "authority-ledger" / "events.jsonl").read_bytes())

    def test_same_round_different_reviewer_is_independent(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        old = _register(self.root, task_id="FIX-690.c3m", round_n=3,
                        gate_id="G6", unit_id="FIX-690.c3m",
                        reviewer="Code Reviewer")
        self.assertNotIn("error", old, old)
        runtime = loop_workflow.runtime_path(self.root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        data["flow_units"][0]["task_id"] = "FIX-690"
        runtime.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        other = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Security Reviewer",
            report_name="other-report.md",
            report_text="Other reviewer.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", other, other)
        self.assertTrue(other["review_id"].startswith("REVIEW-FIX-690-R3"))
        self.assertNotEqual("REVIEW-FIX-690.c3m-R3", other["review_id"])
        self.assertTrue((self.gov / "review-FIX-690.c3m-R3.md").is_file())

    def test_new_round_reusing_old_report_is_not_replayed(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        old = _register(self.root, task_id="FIX-690.c3m", round_n=3,
                        gate_id="G6", unit_id="FIX-690.c3m",
                        reviewer="Code Reviewer")
        self.assertNotIn("error", old, old)
        runtime = loop_workflow.runtime_path(self.root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        data["flow_units"][0]["task_id"] = "FIX-690"
        runtime.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        new_round = _register(
            self.root, task_id="FIX-690", round_n=4, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="observation-3.md",
            report_text="Candidate observation 3.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", new_round, new_round)
        self.assertEqual("REVIEW-FIX-690-R4", new_round["review_id"])
        self.assertNotEqual(old["review_id"], new_round["review_id"])

    def test_shape_predicate_is_one_definition(self):
        self.assertTrue(hasattr(gs, "is_task_id"))
        self.assertTrue(gs.is_task_id("FIX-717"))
        self.assertFalse(gs.is_task_id("FIX-690.c3m"))
        source = (_INFRA_DIR / "review_record.py").read_text(encoding="utf-8")
        self.assertNotIn("_TASK_ID_RE = re.compile", source)
        loop_source = (_INFRA_DIR / "loop_workflow.py").read_text(encoding="utf-8")
        self.assertNotIn("TASK_ID = re.compile", loop_source)

    def test_third_input_limit_guidance_has_no_invalid_task_command(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(
                self.root, task_id="FIX-690.c3m", round_n=round_n,
                gate_id="G6", unit_id="FIX-690.c3m",
                reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
        guidance = summary.get("next_round_guidance") or ""
        self.assertIn("PREFIX-NNN", guidance)
        self.assertNotIn("evidence-append --type 换路径 --task FIX-690.c3m",
                         guidance)
        self.assertIn("goal", guidance.lower())


class SharedValidationCompatTests(Fix717TestCase):
    """R7 note 1 / E1: one field validation, one regex, one menu."""

    def test_formal_writer_normal_and_fallback_read_use_one_validation(self):
        import task_line_events as tle
        self.assertIs(gb.validate_path_record_fields,
                      tle.validate_path_record_fields)
        calls = []
        original = tle.validate_path_record_fields

        def spy(**kwargs):
            calls.append(kwargs)
            return original(**kwargs)

        with mock.patch.object(gb, "validate_path_record_fields", spy),                 mock.patch.object(tle, "validate_path_record_fields", spy):
            # Formal writer (governance_store lazy import from goal_bridge).
            result = _append_path(self.root, n=1)
            self.assertFalse(result.get("error"), result)
            self.assertTrue(calls, "formal writer did not use the shared validator")
            # Normal read (task_line_events classification).
            calls.clear()
            state = gb.task_line_state(self.gov, TASK)
            self.assertTrue(state.get("ok"), state)
            self.assertEqual(1, state["count"])
            self.assertTrue(calls, "normal read did not use the shared validator")
            # Bridge-unavailable fallback read (review_record -> task_line_events).
            calls.clear()
            with mock.patch.dict(sys.modules,
                                 {"goal_bridge": types.SimpleNamespace()}):
                self.assertIsNone(review_record._task_line_parked_row(
                    self.gov, TASK))
            self.assertTrue(calls, "fallback read did not use the shared validator")
        # No second validator, regex or menu definition in the other modules.
        for name in ("goal_bridge.py", "governance_store.py", "review_record.py"):
            source = (_INFRA_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn("def validate_path_record_fields", source, name)
            self.assertNotIn("SWITCH_MENU = (", source, name)
            self.assertNotIn("_PATH_TRIGGER_ID_RE = re.compile", source, name)

    def test_goal_bridge_reexports_the_same_objects(self):
        import task_line_events as tle
        self.assertIs(gb.validate_path_record_fields,
                      tle.validate_path_record_fields)
        self.assertIs(gb.parse_path_switch_marker,
                      tle.parse_path_switch_marker)
        self.assertIs(gb.render_path_switch_marker,
                      tle.render_path_switch_marker)
        self.assertIs(gb.SWITCH_MENU, tle.SWITCH_MENU)
        self.assertIs(gb._SWITCH_IDS, tle._SWITCH_IDS)
        self.assertIs(gb._PATH_TRIGGER_ID_RE, tle._PATH_TRIGGER_ID_RE)
        self.assertIs(gb._REVIEW_ROUND_RE, tle._REVIEW_ROUND_RE)
        self.assertIs(gb._GOAL_ID_RE, tle._GOAL_ID_RE)
        self.assertIs(gb._PATH_SWITCH_MARKER_RE, tle._PATH_SWITCH_MARKER_RE)
        self.assertIs(gb._normalized_idea, tle._normalized_idea)
        self.assertIs(gb._validate_unresolved_findings,
                      tle._validate_unresolved_findings)
        for name in ("task_line_rows", "task_line_events",
                     "task_line_parked_row", "task_line_parking_handoff"):
            self.assertTrue(hasattr(gb, name), name)
            self.assertTrue(hasattr(tle, name), name)


class Round0WindowAndCheck30Tests(Fix717TestCase):
    """Review round 0 M-01, M-02, M-07 counterexamples."""

    def test_m01_unverified_main_row_unpark_is_not_a_boundary_or_reset(self):
        from checks import review_domain
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in (0, 1, 2, 3):
            _seed_review_event_on(self.gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        _seed_review_event_on(self.gov, TASK, 4, "APPROVED", gate="G6",
                              day="2026-12-25")
        for round_n in (5, 6, 7, 8):
            _seed_review_event_on(self.gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        types = [item["id"] for item in gb.SWITCH_MENU]
        first = _append_path(self.root, n=1, path_switch_type=types[0],
                             path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(first.get("error"), first)
        second = _append_path(self.root, n=2, path_switch_type=types[1],
                              path_trigger_review="REVIEW-{0}-R6".format(TASK))
        self.assertFalse(second.get("error"), second)
        third = _append_path(self.root, n=3, path_switch_type=types[2],
                             path_trigger_review="REVIEW-{0}-R7".format(TASK))
        self.assertFalse(third.get("error"), third)
        self.assertTrue(third["task_line"]["parked"], third)
        new_evd = _add_new_evd(self.root)
        recovery = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R7".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(recovery.get("error"), recovery)
        unpark_id = recovery["row_id"]
        accepted, rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        boundaries = [item for item in accepted
                      if item.get("kind") == "boundary"]
        self.assertEqual(
            ["REVIEW-{0}-R3".format(TASK)],
            [item["trigger_review"] for item in boundaries])
        self.assertNotIn(unpark_id, [item["evd_id"] for item in accepted])
        self.assertIn(unpark_id, [item["evd_id"] for item in rejected])
        face, _window = review_record._path_window_output(
            evidence_dir=self.gov, task_id=TASK, raw_task_id=TASK,
            task_contract="task", line_gate="G6", round_n=8,
            result_norm="NEEDS_CHANGE", limit=3)
        self.assertEqual("ok", face["state"])
        self.assertEqual(4, face["nc"], face)
        # V7 consumes the same boundary list: the rejected unpark row is
        # reported, and it never becomes a reset boundary.
        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        self.assertTrue(
            [item for item in violations if unpark_id in item.get("reason", "")],
            violations)

    def test_m01_cross_task_and_future_main_rows_cannot_unpark(self):
        cases = [
            ("cross-task", "REVIEW-FIX-992-R6",
             ["NEEDS_CHANGE"] * 9),
            ("future", "REVIEW-{0}-R9".format(TASK),
             ["NEEDS_CHANGE"] * 6),
        ]
        for name, main_trigger, verdicts in cases:
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                for round_n, verdict in enumerate(verdicts):
                    _seed_review_event_on(gov, TASK, round_n, verdict,
                                          gate="G6", day="2026-12-25")
                types = [item["id"] for item in gb.SWITCH_MENU]
                first = _append_path(root, n=1, path_switch_type=types[0],
                                     path_trigger_review="REVIEW-{0}-R3".format(TASK))
                self.assertFalse(first.get("error"), first)
                second = _append_path(root, n=2, path_switch_type=types[1],
                                      path_trigger_review="REVIEW-{0}-R4".format(TASK))
                self.assertFalse(second.get("error"), second)
                third = _append_path(root, n=3, path_switch_type=types[2],
                                     path_trigger_review=main_trigger)
                self.assertFalse(third.get("error"), third)
                self.assertTrue(third["task_line"]["parked"], third)
                new_evd = _add_new_evd(root)
                trigger_round = "R9" if name == "future" else "R6"
                recovery = _append_path(
                    root, n=4, path_switch_type=types[3],
                    path_trigger_review="REVIEW-{0}-{1}".format(TASK, trigger_round),
                    description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
                self.assertFalse(recovery.get("error"), recovery)
                accepted, rejected = gb.verified_task_line_path_records(
                    gov, TASK, rows=None, max_rounds=None, before_round=None)
                self.assertNotIn(recovery["row_id"],
                                 [item["evd_id"] for item in accepted], accepted)
                self.assertIn(recovery["row_id"],
                              [item["evd_id"] for item in rejected], rejected)

    def test_m02_cold_rejected_row_is_not_a_new_hot_violation(self):
        from checks import review_domain
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "| EVD-800 | {0} | 换路径 | 冷卷错误任务行 | {1} path-switch evidence: "
            "trigger_id=cold; trigger_review=REVIEW-FIX-992-R3; "
            "switch_type=probe-prototype; line=record_only; "
            "unresolved_findings=foreign | - | coordinator | {2} | G6 | 已登记 |\n"
            .format(TASK, BASIS, DAY), encoding="utf-8")
        for round_n in range(5):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        hot = _append_path(self.root, n=1, path_switch_type="narrow-step",
                           path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(hot.get("error"), hot)
        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        self.assertFalse(
            [item for item in violations if "EVD-800" in item.get("reason", "")],
            violations)

    def test_m02_hot_shared_field_reject_is_reported(self):
        from checks import review_domain
        for round_n in range(5):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        bad_id = _append_raw_evidence(
            self.root, TASK, "换路径", "触发号非法。" + GOAL_TEXT,
            BASIS + " path-switch evidence: trigger_id=-bad-trigger; "
                    "trigger_review=REVIEW-{0}-R3; switch_type=probe-prototype; "
                    "line=record_only; unresolved_findings=bad".format(TASK))
        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        self.assertTrue(
            [item for item in violations
             if bad_id in item.get("reason", "")
             and ("字段非法" in item.get("reason", "")
                  or "trigger_id" in item.get("reason", ""))],
            violations)

    def test_m02_fully_archived_path_rows_still_enter_check30(self):
        from checks import review_domain
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True)
        (archive / "v0.1.0~v0.2.0.md").write_text(
            "| EVD-800 | {0} | 换路径 | 归档边界行 | {1} path-switch evidence: "
            "trigger_id=cold-ok; trigger_review=REVIEW-{0}-R3; "
            "switch_type=narrow-step; line=record_only; "
            "unresolved_findings=still failing | - | coordinator | {2} | G6 | 已登记 |\n"
            .format(TASK, BASIS, DAY), encoding="utf-8")
        for round_n in range(8):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        self.assertTrue(
            [item for item in violations
             if item.get("task_id") == TASK
             and ("R7" in item.get("reason", "")
                  or "到限轮" in item.get("reason", ""))],
            violations)

    def test_m07_non_needs_change_results_have_zero_nc(self):
        _seed_review_event(self.gov, TASK, 0, "NEEDS_CHANGE", gate="G6")
        for result_norm in ("APPROVED", "APPROVED_WITH_NOTES", "BLOCKED"):
            with self.subTest(result=result_norm):
                face, _window = review_record._path_window_output(
                    evidence_dir=self.gov, task_id=TASK, raw_task_id=TASK,
                    task_contract="task", line_gate="G6", round_n=1,
                    result_norm=result_norm, limit=3)
                self.assertEqual("ok", face["state"], face)
                self.assertEqual(0, face["nc"], face)
                self.assertEqual(3, face["limit"], face)
                self.assertEqual(0, face["switches"], face)

    def test_m07_replay_stable_after_task_and_goal_state_changes(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(self.root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
        first_face = summary["path_window"]
        self.assertEqual("ok", first_face["state"])
        self.assertEqual(4, first_face["nc"], first_face)
        switched = _append_path(self.root, n=1,
                                path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(switched.get("error"), switched)
        replay = _register(self.root, round_n=3, gate_id="G6", unit_id=TASK,
                           reviewer="Code Reviewer",
                           report_name="observation-3.md")
        self.assertNotIn("error", replay, replay)
        self.assertEqual(first_face, replay["path_window"])
        # Goal-line state change after first registration.
        goal_root = self.root / "goal-line"
        goal_root.mkdir()
        goal_gov = _prepare_project(goal_root)
        loop_workflow.start(goal_root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        _write_goal_artifact(goal_root, goal_id="goal-fix717", task_ref=TASK)
        summaries = {}
        for round_n in range(4):
            summary = _register(goal_root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
        goal_first = summaries[3]["path_window"]
        self.assertEqual("ok", goal_first["state"])
        artifact_path = goal_gov / "goal-bridge" / "goal-fix717.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        artifact["path_state"]["line_paths"] = {
            TASK + ":G6": [{"path_id": "p1", "switch_type": "narrow-step",
                            "idea": "old idea",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK),
                            "recorded_at": "2026-12-27T09:00:00"}]}
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        goal_replay = _register(goal_root, round_n=3, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer",
                                report_name="observation-3.md")
        self.assertNotIn("error", goal_replay, goal_replay)
        self.assertEqual(goal_first, goal_replay["path_window"])

    def test_m07_non_ok_states_keep_null_numbers_and_reason(self):
        (self.gov / "authority-ledger").mkdir(parents=True, exist_ok=True)
        (self.gov / "authority-ledger" / "events.jsonl").write_text(
            "{not json}\n", encoding="utf-8")
        face, _window = review_record._path_window_output(
            evidence_dir=self.gov, task_id=TASK, raw_task_id=TASK,
            task_contract="task", line_gate="G6", round_n=1,
            result_norm="NEEDS_CHANGE", limit=3)
        self.assertEqual("no_conclusion", face["state"], face)
        for key in ("nc", "limit", "switches"):
            self.assertIsNone(face[key], face)
        self.assertTrue(face.get("reason"), face)
        face, _window = review_record._path_window_output(
            evidence_dir=self.gov, task_id=TASK, raw_task_id=TASK,
            task_contract="task", line_gate=None, round_n=1,
            result_norm="NEEDS_CHANGE", limit=3)
        self.assertEqual("not_judged", face["state"], face)
        for key in ("nc", "limit", "switches"):
            self.assertIsNone(face[key], face)
        self.assertTrue(face.get("reason"), face)


class Round0StatusCommandAliasTests(Fix717TestCase):
    """Review round 0 M-03, M-04, M-05, M-06, N-01, N-02 counterexamples."""

    # ── M-03 ───────────────────────────────────────────────────────────
    def test_m03_stale_marker_without_limit_prints_no_command(self):
        _write_goal_artifact(
            self.root, path_state={"line_pending": {TASK + ":G2": {
                "trigger_id": "line-token",
                "trigger_review": "REVIEW-{0}-R4".format(TASK)}}})
        text = _status_text(self.root)
        self.assertNotIn("line_pending_command=", text)
        self.assertNotIn("--action path-switch", text)
        self.assertIn("line_pending_verify=", text)

    def test_m03_ledger_only_limit_prints_command_and_runs(self):
        _write_goal_artifact(self.root, path_state={
            "line_pending": {}, "line_paths": {}})
        for round_n in range(4):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE", gate="G2")
        text = _status_text(self.root)
        command = _line_value(text, "line_pending_command={0}:G2=".format(TASK))
        self.assertTrue(command, text)
        self.assertNotIn("trigger_id=", command)
        self.assertIn("trigger_review=REVIEW-{0}-R3".format(TASK), command)
        proc = _run_cli(self.root, *_goal_command_argv(command))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual(1, payload["line_switch_index"])

    def test_m03_accepted_no_limit_and_unverified_ledger_print_no_command(self):
        cases = [
            ("accepted", [("NEEDS_CHANGE", "2026-12-27")] * 4
             + [("APPROVED", "2026-12-27")], None),
            ("no_limit", [("NEEDS_CHANGE", "2026-12-27")] * 3, None),
            ("unverified", [], "malformed"),
        ]
        for name, events, malformed in cases:
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                _write_goal_artifact(
                    root, path_state={"line_pending": {TASK + ":G2": {
                        "trigger_id": "line-token",
                        "trigger_review": "REVIEW-{0}-R3".format(TASK)}}})
                for index, (verdict, day) in enumerate(events):
                    _seed_review_event_on(gov, TASK, index, verdict,
                                          gate="G2", day=day)
                if malformed:
                    ledger_dir = gov / "authority-ledger"
                    ledger_dir.mkdir(parents=True, exist_ok=True)
                    (ledger_dir / "events.jsonl").write_text(
                        "{not json\n", encoding="utf-8")
                text = _status_text(root)
                self.assertNotIn("line_pending_command=", text)
                self.assertNotIn("--action path-switch", text)
                self.assertIn("line_pending_verify=", text)

    def test_m03_current_and_stale_markers_run_through_real_registration(self):
        cases = [
            ("current", "REVIEW-{0}-R3".format(TASK), "line-token", 4,
             "line-token"),
            ("stale", "REVIEW-{0}-R4".format(TASK), "line-token", 4, None),
        ]
        for name, marker_round, token, rounds, expected_token in cases:
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                _write_goal_artifact(
                    root, path_state={"line_pending": {TASK + ":G2": {
                        "trigger_id": token,
                        "trigger_review": marker_round}}})
                for round_n in range(rounds):
                    _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE",
                                       gate="G2")
                text = _status_text(root)
                command = _line_value(
                    text, "line_pending_command={0}:G2=".format(TASK))
                self.assertTrue(command, text)
                self.assertIn("trigger_review=REVIEW-{0}-R3".format(TASK),
                              command)
                if expected_token:
                    self.assertIn("trigger_id=" + expected_token, command)
                else:
                    self.assertNotIn("trigger_id=", command)
                proc = _run_cli(root, *_goal_command_argv(command))
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertNotIn("error", payload, payload)
                self.assertEqual(1, payload["line_switch_index"])

    # ── M-04 ───────────────────────────────────────────────────────────
    def test_m04_tree_tail_pending_status_prints_no_command(self):
        status = {
            "state": "RUNNING", "goal_id": "goal-fix717", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "zones": {},
            "tree_stop": {"status": "PENDING"},
            "progress_summary": {"switch_pending": True,
                                 "pending_trigger_id": "trig-1",
                                 "parked": False, "handoff": {}},
            "line_review": {
                "line_pending": {TASK + ":G2": {
                    "trigger_id": "line-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}},
                "line_parked": {TASK + ":G6": {
                    "trigger_id": "park-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}},
                "reconcile": {"lines": {
                    TASK + ":G2": {"result": "pending",
                                   "trigger_review": "REVIEW-{0}-R3".format(TASK),
                                   "trigger_id": "line-token",
                                   "marker_trigger_review": "REVIEW-{0}-R3".format(TASK)},
                    TASK + ":G6": {"result": "pending", "parked": True,
                                   "trigger_review": "REVIEW-{0}-R3".format(TASK),
                                   "marker_trigger_review": "REVIEW-{0}-R3".format(TASK)}}},
            },
        }
        text = gb.render_status_text(status)
        self.assertNotIn("--action path-switch", text)
        self.assertIn("tree", text.lower())

    def test_m04_tree_tail_pending_real_status_no_command(self):
        from delivery_acceptance import CONTRACT
        contract = {
            "schema_version": 1, "goal_id": "goal-fix717",
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (self.root / CONTRACT).write_text(json.dumps(contract),
                                          encoding="utf-8")
        (self.root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(
            "goal-fix717", intent="Keep the goal moving without parking.",
            governance_dir=self.gov)
        self.assertFalse(bound.get("error"), bound)
        artifact_path = self.gov / "goal-bridge" / "goal-fix717.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        if "path_state" not in artifact:
            artifact["path_state"] = _default_path_state()
        artifact["path_state"]["switch_pending"] = True
        artifact["path_state"]["pending_switch"] = {"trigger_id": "trig-1"}
        artifact["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "PENDING",
            "dimensions": ["tokens"],
            "observation": {"sessions": 1, "open_steps": 0,
                            "missing_sessions": 0, "missing_usage": 0,
                            "flush_failures": 0},
        }
        artifact["native_dsh"] = {"session_id": "unit-session",
                                  "revision": 1, "profile_sha256": "0" * 64}
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        text = _status_text(self.root)
        self.assertNotIn("--action path-switch", text)
        self.assertIn("tree", text.lower())

    def test_m04_goal_non_running_suppresses_line_commands(self):
        _write_goal_artifact(
            self.root, state="PARKED",
            path_state={
                "parked": True,
                "handoff": {"trigger_id": "trig-park"},
                "line_pending": {TASK + ":G2": {
                    "trigger_id": "line-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}},
                "line_parked": {TASK + ":G6": {
                    "trigger_id": "park-token",
                    "parked_at": "2026-12-27T00:00:00",
                    "handoff": {"trigger_id": "park-token",
                                "trigger_review": "REVIEW-{0}-R3".format(TASK)}}},
            })
        text = _status_text(self.root)
        self.assertNotIn("line_pending_command=", text)
        self.assertNotIn("line_parked_command=", text)
        self.assertIn("path_switch_command=", text)
        self.assertIn("DEC-<n>", text)
        self.assertIn("stagnation-evidence", text)

    def test_m04_whole_goal_parked_status_guides_new_info_and_runs(self):
        _write_goal_artifact(
            self.root, state="PARKED",
            path_state={"parked": True,
                        "handoff": {"trigger_id": "trig-park"}})
        text = _status_text(self.root)
        command = _line_value(text, "path_switch_command=")
        self.assertTrue(command, text)
        lines = text.splitlines()
        command_index = next(i for i, line in enumerate(lines)
                             if line.startswith("path_switch_command="))
        guidance = "\n".join(lines[:command_index])
        self.assertIn("DEC-<n>", guidance)
        self.assertIn("EVD-<n>", guidance)
        self.assertIn("stagnation-evidence", guidance)
        # Without new information the command is refused.
        refused = _run_cli(self.root, *_goal_command_argv(command))
        payload = json.loads(refused.stdout)
        self.assertTrue(payload.get("error"), payload)
        self.assertIn("parked_recovery_requires_new_information",
                      payload.get("detail", ""))
        new_evd = _add_new_evd(self.root)
        accepted = _run_cli(
            self.root, *_goal_command_argv(command, extra_evidence=new_evd))
        self.assertEqual(0, accepted.returncode,
                         accepted.stdout + accepted.stderr)
        payload = json.loads(accepted.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual("RUNNING", payload["state"])

    def test_m04_goal_line_parked_status_and_guard_require_new_info_and_run(self):
        _write_goal_artifact(
            self.root, path_state={"line_parked": {TASK + ":G2": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        text = _status_text(self.root)
        command = _line_value(text, "line_parked_command={0}:G2=".format(TASK))
        self.assertTrue(command, text)
        lines = text.splitlines()
        command_index = next(i for i, line in enumerate(lines)
                             if line.startswith("line_parked_command="))
        guidance = "\n".join(lines[:command_index])
        self.assertIn("DEC-<n>", guidance)
        self.assertIn("EVD-<n>", guidance)
        self.assertIn("stagnation-evidence", guidance)
        refused_guard = review_record.line_parked_guard(
            TASK, "G2", 4, governance_dir=self.gov)
        self.assertIsNotNone(refused_guard)
        self.assertIn(command, refused_guard["error"])
        self.assertIn("--stagnation-evidence", refused_guard["error"])
        self.assertIn("DEC-<n>", refused_guard["error"])
        # Without new information the command is refused.
        refused = _run_cli(self.root, *_goal_command_argv(command))
        payload = json.loads(refused.stdout)
        self.assertTrue(payload.get("error"), payload)
        new_evd = _add_new_evd(self.root)
        accepted = _run_cli(
            self.root, *_goal_command_argv(command, extra_evidence=new_evd))
        self.assertEqual(0, accepted.returncode,
                         accepted.stdout + accepted.stderr)
        payload = json.loads(accepted.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual(1, payload["line_switch_index"])
        artifact = json.loads(
            (self.gov / "goal-bridge" / "goal-fix717.json").read_text(
                encoding="utf-8"))
        self.assertNotIn(TASK + ":G2", artifact["path_state"]["line_parked"])

    def test_m04_missing_trigger_facts_no_executable_command(self):
        # Goal line parked missing trigger_review.
        _write_goal_artifact(
            self.root, path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token"}}}})
        refused = review_record.line_parked_guard(
            TASK, "G6", 4, governance_dir=self.gov)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertIn("goal-bridge --action status --goal", refused["error"])
        # Missing trigger_id.
        _write_goal_artifact(
            self.root, path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        refused = review_record.line_parked_guard(
            TASK, "G6", 4, governance_dir=self.gov)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertIn("goal-bridge --action status --goal", refused["error"])
        # Whole goal parked without a trigger id.
        artifact = {
            "goal_id": "goal-fix717", "state": "PARKED", "revision": 1,
            "path_state": {"current_path_id": "path-1",
                           "parked": True, "handoff": {}},
        }
        err = gb._goal_parked_error(artifact)
        self.assertFalse(err.get("command"), err)
        self.assertNotIn("trigger_id=", err.get("detail", ""))
        # Whole goal switch pending without a trigger id.
        artifact["state"] = "RUNNING"
        artifact["path_state"] = {"current_path_id": "path-1",
                                  "switch_pending": True,
                                  "pending_switch": {}}
        err = gb._path_switch_error(artifact)
        self.assertFalse(err.get("command"), err)
        self.assertNotIn("--action path-switch", err.get("detail", ""))

    def test_m04_goal_line_parked_non_running_and_tree_pending_no_command(self):
        _write_goal_artifact(
            self.root, state="PARKED",
            path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        refused = review_record.line_parked_guard(
            TASK, "G6", 4, governance_dir=self.gov)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertIn("goal-bridge --action status --goal", refused["error"])
        _write_goal_artifact(
            self.root, path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}},
            tree_stop={"status": "PENDING"})
        refused = review_record.line_parked_guard(
            TASK, "G6", 4, governance_dir=self.gov)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertIn("goal-bridge --action status --goal", refused["error"])

    def test_m04_park_line_resume_condition_uses_real_values_and_field(self):
        artifact = {
            "goal_id": "goal-fix717", "task_ref": TASK, "state": "RUNNING",
            "revision": 1, "transition_history": [],
            "progress_watermark": {},
            "path_state": {
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None}],
                "line_paths": {}, "line_pending": {}, "line_parked": {},
                "line_switch_index": {}},
        }
        parked = gb._park_line(artifact, TASK + ":G6",
                               trigger_review="REVIEW-{0}-R3".format(TASK))
        handoff = parked["handoff"]
        text = handoff["resume_condition"]
        self.assertIn(handoff["trigger_id"], text)
        self.assertIn("REVIEW-{0}-R3".format(TASK), text)
        self.assertNotIn("<trigger-id>", text)
        self.assertNotIn("<REVIEW-{task}-R{n}>", text)
        self.assertIn("--stagnation-evidence", text)

    # ── M-05 ───────────────────────────────────────────────────────────
    def _alias_unit(self, unit_id, round_n=3, report_name="old-report.md",
                    report_text="Old alias report.\n**审查结论**: **NEEDS_CHANGE**\n"):
        loop_workflow.start(self.root, unit_id=unit_id, task=unit_id,
                            tier="inner", gate="G6", goal="Alias unit",
                            acceptance="The specified behavior is observed")
        old = _register(
            self.root, task_id=unit_id, round_n=round_n, gate_id="G6",
            unit_id=unit_id, reviewer="Code Reviewer",
            report_name=report_name, report_text=report_text)
        self.assertNotIn("error", old, old)
        return old

    def _retarget_runtime_unit(self, unit_id, task_id):
        runtime = loop_workflow.runtime_path(self.root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        for unit in data["flow_units"]:
            if unit["flow_unit_id"] == unit_id:
                unit["task_id"] = task_id
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")

    def test_m05_unique_alias_candidate_conflicts_with_explicit_other_unit(self):
        old = self._alias_unit("FIX-690.c3m")
        self.assertEqual("REVIEW-FIX-690.c3m-R3", old["review_id"])
        loop_workflow.start(self.root, unit_id="FIX-690.c3d", task="FIX-690",
                            tier="inner", gate="G6", goal="Other unit",
                            acceptance="The specified behavior is observed")
        self._retarget_runtime_unit("FIX-690.c3m", "FIX-690")
        ledger_before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        result = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3d", reviewer="Code Reviewer",
            report_name="old-report.md",
            report_text="Old alias report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertTrue(result.get("error"), result)
        self.assertEqual("loop_gate_pending", result.get("code"), result)
        self.assertIn("REVIEW-FIX-690.c3m-R3", result.get("error", ""))
        self.assertFalse((self.gov / "review-FIX-690-R3.md").exists())
        self.assertEqual(
            ledger_before,
            (self.gov / "authority-ledger" / "events.jsonl").read_bytes())

    def test_m05_alias_conflict_fields_isolated(self):
        cases = [
            ("gate", {"gate_id": "G1"}),
            ("result", {"result": "APPROVED"}),
            ("path-only", {"report_name": "renamed-report.md"}),
            ("bytes-only", {"report_name": "old-report.md",
                            "report_text": "Changed bytes.\n**审查结论**: **NEEDS_CHANGE**\n"}),
        ]
        for name, change in cases:
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                loop_workflow.start(root, unit_id="FIX-690.c3m",
                                    task="FIX-690.c3m", tier="inner",
                                    gate="G6", goal="Alias unit",
                                    acceptance="The specified behavior is observed")
                old = _register(
                    root, task_id="FIX-690.c3m", round_n=3, gate_id="G6",
                    unit_id="FIX-690.c3m", reviewer="Code Reviewer",
                    report_name="old-report.md",
                    report_text="Old alias report.\n**审查结论**: **NEEDS_CHANGE**\n")
                self.assertNotIn("error", old, old)
                runtime = loop_workflow.runtime_path(root)
                data = json.loads(runtime.read_text(encoding="utf-8"))
                data["flow_units"][0]["task_id"] = "FIX-690"
                runtime.write_text(json.dumps(data, ensure_ascii=False),
                                   encoding="utf-8")
                if name == "path-only":
                    (root / "renamed-report.md").write_text(
                        "Old alias report.\n**审查结论**: **NEEDS_CHANGE**\n",
                        encoding="utf-8")
                if name == "bytes-only":
                    (root / "old-report.md").write_text(
                        "Changed bytes.\n**审查结论**: **NEEDS_CHANGE**\n",
                        encoding="utf-8")
                ledger_before = (gov / "authority-ledger" / "events.jsonl").read_bytes()
                request = dict(
                    task_id="FIX-690", round_n=3, gate_id="G6",
                    unit_id="FIX-690.c3m", reviewer="Code Reviewer",
                    report_name="old-report.md",
                    report_text="Old alias report.\n**审查结论**: **NEEDS_CHANGE**\n")
                request.update(change)
                result = _register(root, **request)
                self.assertTrue(result.get("error"), result)
                self.assertEqual("loop_gate_pending", result.get("code"),
                                 result)
                self.assertFalse((gov / "review-FIX-690-R3.md").exists())
                self.assertEqual(
                    ledger_before,
                    (gov / "authority-ledger" / "events.jsonl").read_bytes())

    def test_m05_multiple_alias_candidates_disambiguate_and_no_fallthrough(self):
        loop_workflow.start(self.root, unit_id="FIX-690.a1",
                            task="FIX-690.a1", tier="inner", gate="G6",
                            goal="Alias A", acceptance="The specified behavior is observed")
        old_a = _register(
            self.root, task_id="FIX-690.a1", round_n=3, gate_id="G6",
            unit_id="FIX-690.a1", reviewer="Code Reviewer",
            report_name="a-report.md",
            report_text="A report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", old_a, old_a)
        loop_workflow.start(self.root, unit_id="FIX-690.b1",
                            task="FIX-690.b1", tier="inner", gate="G6",
                            goal="Alias B", acceptance="The specified behavior is observed")
        old_b = _register(
            self.root, task_id="FIX-690.b1", round_n=3, gate_id="G6",
            unit_id="FIX-690.b1", reviewer="Code Reviewer",
            report_name="b-report.md",
            report_text="B report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", old_b, old_b)
        self._retarget_runtime_unit("FIX-690.a1", "FIX-690")
        self._retarget_runtime_unit("FIX-690.b1", "FIX-690")
        loop_workflow.start(self.root, unit_id="FIX-690.c1", task="FIX-690",
                            tier="inner", gate="G6", goal="Fresh C",
                            acceptance="The specified behavior is observed")
        ambiguous = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id=None, reviewer="Code Reviewer",
            report_name="a-report.md",
            report_text="A report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertTrue(ambiguous.get("error"), ambiguous)
        self.assertEqual("loop_gate_pending", ambiguous.get("code"), ambiguous)
        self.assertIn("REVIEW-FIX-690.a1-R3", ambiguous.get("error", ""))
        self.assertIn("REVIEW-FIX-690.b1-R3", ambiguous.get("error", ""))
        ledger_before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        named = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.a1", reviewer="Code Reviewer",
            report_name="a-report.md",
            report_text="A report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", named, named)
        self.assertEqual("REVIEW-FIX-690.a1-R3", named["review_id"])
        self.assertEqual(
            ledger_before,
            (self.gov / "authority-ledger" / "events.jsonl").read_bytes())
        unmatched = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c1", reviewer="Code Reviewer",
            report_name="a-report.md",
            report_text="A report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertTrue(unmatched.get("error"), unmatched)
        self.assertFalse((self.gov / "review-FIX-690-R3.md").exists())
        self.assertEqual(
            ledger_before,
            (self.gov / "authority-ledger" / "events.jsonl").read_bytes())

    def test_m05_unbound_old_alias_receipt_refuses_new_fact(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Alias unit", acceptance="The specified behavior is observed")
        old = _register(
            self.root, task_id="FIX-690.c3m", round_n=3, gate_id=None,
            unit_id=None, reviewer="Code Reviewer", record_only=True,
            report_name="unbound-old.md",
            report_text="Unbound old.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", old, old)
        self._retarget_runtime_unit("FIX-690.c3m", "FIX-690")
        ledger_before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        result = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="unbound-old.md",
            report_text="Unbound old.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertTrue(result.get("error"), result)
        self.assertEqual("review_record_exists", result.get("code"), result)
        self.assertFalse((self.gov / "review-FIX-690-R3.md").exists())
        self.assertEqual(
            ledger_before,
            (self.gov / "authority-ledger" / "events.jsonl").read_bytes())

    # ── M-06 ───────────────────────────────────────────────────────────
    def test_m06_canonical_receipt_binding_ownership_changed_not_rewritten(self):
        loop_workflow.start(self.root, unit_id="FIX-690", task="FIX-690",
                            tier="inner", gate="G6", goal="Canonical unit",
                            acceptance="The specified behavior is observed")
        first = _register(
            self.root, task_id="FIX-690", round_n=0, gate_id="G6",
            unit_id="FIX-690", reviewer="Code Reviewer",
            report_name="canonical-report.md",
            report_text="Canonical report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", first, first)
        self._retarget_runtime_unit("FIX-690", "FIX-691")
        ledger_before = (self.gov / "authority-ledger" / "events.jsonl").read_bytes()
        retry = _register(
            self.root, task_id="FIX-690", round_n=0, gate_id="G6",
            unit_id="FIX-690", reviewer="Code Reviewer",
            report_name="canonical-report.md",
            report_text="Canonical report.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertTrue(retry.get("error"), retry)
        self.assertEqual("loop_gate_pending", retry.get("code"), retry)
        self.assertEqual(
            ledger_before,
            (self.gov / "authority-ledger" / "events.jsonl").read_bytes())

    def test_m06_same_named_legal_task_unit_is_not_alias_candidate(self):
        loop_workflow.start(self.root, unit_id="FIX-992", task="FIX-991",
                            tier="inner", gate="G6", goal="Same-named unit",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id="FIX-992-work", task="FIX-992",
                            tier="inner", gate="G6", goal="Task 992 work",
                            acceptance="The specified behavior is observed")
        real = _register(
            self.root, task_id="FIX-992", round_n=3, gate_id="G6",
            unit_id="FIX-992-work", reviewer="Code Reviewer",
            report_name="real-992.md",
            report_text="Real 992.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", real, real)
        self.assertEqual("REVIEW-FIX-992-R3", real["review_id"])
        result = _register(
            self.root, task_id="FIX-991", round_n=3, gate_id="G6",
            unit_id="FIX-992", reviewer="Code Reviewer",
            report_name="report-991.md",
            report_text="Task 991.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", result, result)
        self.assertEqual("REVIEW-FIX-991-R3", result["review_id"])
        self.assertTrue((self.gov / "review-FIX-991-R3.md").is_file())

    def test_m06_alias_candidate_binding_mismatch_is_ignored(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m", task="FIX-690",
                            tier="inner", gate="G6", goal="Alias unit",
                            acceptance="The specified behavior is observed")
        _seed_review_event(self.gov, "FIX-690.c3m", 3, "NEEDS_CHANGE",
                           gate="G6", unit="FIX-690.other")
        result = _register(
            self.root, task_id="FIX-690", round_n=3, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer",
            report_name="mismatch.md",
            report_text="Mismatch.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", result, result)
        self.assertEqual("REVIEW-FIX-690-R3", result["review_id"])

    # ── N-01 / N-02 ────────────────────────────────────────────────────
    def test_n01_conditional_resume_requires_blocked_runtime_status(self):
        import governance_readers
        unit = {
            "flow_unit_id": TASK, "runtime_status": "active",
            "blockers": [], "loop_state": {"fuse": {"tripped": True}},
            "gate_state": {"gate_id": "G6"},
        }
        self.assertEqual("", governance_readers._conditional_resume_sentence(
            unit, [], []))
        unit["runtime_status"] = "blocked"
        self.assertIn("loop resume",
                      governance_readers._conditional_resume_sentence(
                          unit, [], []))

    def test_n01_parked_unit_keeps_recovery_gaps_and_decoration(self):
        import governance_readers
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, 3 * n))
            self.assertFalse(result.get("error"), result)
        with mock.patch(
                "loop_revalidation.recovery",
                return_value=({"c1": "FAIL"},
                              "Recheck c1 on the current product at its registered entrypoint. Record independent evidence.")):
            status = governance_readers.loop_state(self.root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual({"c1": "FAIL"}, unit.get("criterion_gaps"), unit)
        self.assertIn("Recheck c1", unit.get("next_action_note") or "", unit)
        self.assertIn("parked", unit["next_action"][:100].lower())

    def test_n01_multi_task_status_reads_ledger_once_per_task(self):
        import governance_readers
        import task_line_events as tle
        loop_workflow.start(self.root, unit_id=TASK + "-a", task=TASK,
                            tier="setup", gate="G2", goal="Unit A",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id=TASK + "-b", task=TASK,
                            tier="setup", gate="G2", goal="Unit B",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id="FIX-992-a", task="FIX-992",
                            tier="setup", gate="G2", goal="Unit C",
                            acceptance="The specified behavior is observed")
        calls = []
        original = tle.task_line_rows

        def spy(governance_dir, task_id):
            calls.append(task_id)
            return original(governance_dir, task_id)

        with mock.patch.object(tle, "task_line_rows", side_effect=spy):
            status = governance_readers.loop_state(self.root)
        self.assertEqual(3, len(status["units"]))
        self.assertEqual(sorted(set(calls)), sorted(calls))
        self.assertEqual([TASK, "FIX-992"], sorted(calls))

    def test_n02_short_form_correction_is_named_constant_and_guard_only(self):
        import governance_readers
        source = (_INFRA_DIR / "governance_readers.py").read_text(
            encoding="utf-8")
        self.assertIn("GOAL_PARKED_LEGACY_SHORT_FORM_CORRECTION", source)
        self.assertNotIn('.replace(" --goal <goal-id>", "")', source)
        self.assertNotIn('.split(" --path-id"', source)
        _write_goal_artifact(
            self.root, path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        refused = review_record.line_parked_guard(
            TASK, "G6", 4, governance_dir=self.gov)
        constant = getattr(
            governance_readers,
            "GOAL_PARKED_LEGACY_SHORT_FORM_CORRECTION", "")
        self.assertTrue(constant)
        self.assertIn(constant, refused["error"])
        text = _status_text(self.root)
        self.assertNotIn(constant, text)


class Round0CoverageTests(Fix717TestCase):
    """M-08 coverage gaps added in review round 0."""

    def _park_task_line(self, root=None, task=TASK, date=None):
        root = root or self.root
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            overrides = {"date": date} if date else {}
            result = _append_path(
                root, task=task, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(task, 3 * n),
                **overrides)
            self.assertFalse(result.get("error"), result)
        return gb.task_line_state(Path(root) / ".governance", task)["parked_row"]

    def test_m08_history_m2_override_order_future_and_cross_day(self):
        plugin_home = self.root / "plugin-home"
        (plugin_home / "core").mkdir(parents=True)
        (plugin_home / "core" / "loop-engineering-registry.json").write_text(
            json.dumps({"review_segment_fuse": {"max_rework_rounds": 2}}),
            encoding="utf-8")
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        summaries = {}
        for round_n in range(3):
            summary = _register(self.root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer",
                                plugin_home=plugin_home)
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
        self.assertEqual(2, summaries[2]["path_window"]["limit"])
        self.assertIn("the limit is reached",
                      summaries[2].get("next_round_guidance") or "")
        _append_path(self.root, n=1,
                     path_trigger_review="REVIEW-{0}-R2".format(TASK))
        accepted, _rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=2, before_round=None)
        self.assertEqual(["REVIEW-{0}-R2".format(TASK)],
                         [item["trigger_review"] for item in accepted])
        # Reverse order, full-history future round, before_round exclusion.
        other = self.root / "order"
        other.mkdir()
        gov = _prepare_project(other)
        for round_n in range(12):
            _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        _append_path(other, n=1, path_trigger_review="REVIEW-{0}-R7".format(TASK))
        _append_path(other, n=2, path_switch_type="probe-prototype",
                     path_trigger_review="REVIEW-{0}-R3".format(TASK))
        _append_path(other, n=3, path_switch_type="research-precedent",
                     path_trigger_review="REVIEW-{0}-R12".format(TASK))
        accepted, rejected = gb.verified_task_line_path_records(
            gov, TASK, rows=None, max_rounds=None, before_round=None)
        self.assertEqual(["REVIEW-{0}-R7".format(TASK)],
                         [item["trigger_review"] for item in accepted])
        reasons = {item["evd_id"]: item["reason"] for item in rejected}
        self.assertTrue(any("倒序" in reason for reason in reasons.values()),
                        reasons)
        self.assertTrue(any("将来" in reason for reason in reasons.values()),
                        reasons)
        accepted, rejected = gb.verified_task_line_path_records(
            gov, TASK, rows=None, max_rounds=None, before_round=9)
        self.assertNotIn("EVD-3", [item["evd_id"] for item in rejected])
        # Cross-day pass reset and same-day boundary readings.
        cross = self.root / "cross-day"
        cross.mkdir()
        cross_gov = _prepare_project(cross)
        for round_n in range(4):
            _seed_review_event_on(cross_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        _seed_review_event_on(cross_gov, TASK, 4, "APPROVED", gate="G6",
                              day="2026-12-26")
        for round_n in range(5, 9):
            _seed_review_event_on(cross_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-27")
        _seed_review_event_on(cross_gov, TASK, 9, "NEEDS_CHANGE",
                              gate="G6", day="2026-12-28")
        _append_path(cross, n=1, path_trigger_review="REVIEW-{0}-R3".format(TASK))
        _append_path(cross, n=2, path_switch_type="probe-prototype",
                     path_trigger_review="REVIEW-{0}-R8".format(TASK))
        accepted, _rejected = gb.verified_task_line_path_records(
            cross_gov, TASK, rows=None, max_rounds=None, before_round=None)
        self.assertEqual(
            ["REVIEW-{0}-R3".format(TASK), "REVIEW-{0}-R8".format(TASK)],
            [item["trigger_review"] for item in accepted])
        from checks import review_domain
        violations, _d, _s = review_domain._review_limit_path_face(
            cross_gov, task_ids=[TASK])
        self.assertEqual([], violations)
        same = self.root / "same-day"
        same.mkdir()
        same_gov = _prepare_project(same)
        for round_n in range(4):
            _seed_review_event_on(same_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-27")
        _seed_review_event_on(same_gov, TASK, 4, "APPROVED", gate="G6",
                              day="2026-12-27")
        for round_n in range(5, 9):
            _seed_review_event_on(same_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-27")
        _seed_review_event_on(same_gov, TASK, 9, "NEEDS_CHANGE",
                              gate="G6", day="2026-12-27")
        _append_path(same, n=1, path_trigger_review="REVIEW-{0}-R3".format(TASK))
        _append_path(same, n=2, path_switch_type="probe-prototype",
                     path_trigger_review="REVIEW-{0}-R8".format(TASK))
        state = gb.task_line_state(same_gov, TASK)
        self.assertEqual(0, state["count"], state)
        violations, _d, _s = review_domain._review_limit_path_face(
            same_gov, task_ids=[TASK])
        self.assertEqual([], violations)

    def test_m08_v7d_full_r11_park_unpark_r12_and_v7_pass(self):
        from checks import review_domain
        for round_n in range(13):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE",
                               gate="G6")
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n, round_n in enumerate((3, 7, 11), 1):
            result = _append_path(
                self.root, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(TASK, round_n))
            self.assertFalse(result.get("error"), result)
        self.assertTrue(result["task_line"]["parked"], result)
        no_new_info = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R11".format(TASK))
        self.assertTrue(no_new_info.get("error"), no_new_info)
        new_evd = _add_new_evd(self.root)
        recovery = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R11".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(recovery.get("error"), recovery)
        state = gb.task_line_state(self.gov, TASK)
        self.assertIsNone(state["parked_row"], state)
        accepted, _rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        boundaries = [item for item in accepted
                      if item.get("kind") == "boundary"]
        self.assertEqual(
            ["REVIEW-{0}-R{1}".format(TASK, n) for n in (3, 7, 11)],
            [item["trigger_review"] for item in boundaries])
        unparked = [item for item in accepted if item.get("kind") == "unpark"]
        self.assertEqual(["REVIEW-{0}-R11".format(TASK)],
                         [item["trigger_review"] for item in unparked])
        violations, _disclosures, _suppressed = (
            review_domain._review_limit_path_face(self.gov, task_ids=[TASK]))
        self.assertEqual([], violations)

    def test_m08_mixed_three_ledgers_registration_and_v7_compare(self):
        from checks import review_domain
        cases = {"goal-only": "goal", "task-only": "task", "mixed": "both"}
        for name, kind in cases.items():
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                for round_n in range(5):
                    _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE",
                                       gate="G6")
                if kind in ("task", "both"):
                    _append_path(root, n=1,
                                 path_trigger_review="REVIEW-{0}-R3".format(TASK))
                if kind in ("goal", "both"):
                    _append_path(
                        root, n=2, path_switch_type="probe-prototype",
                        path_trigger_review="REVIEW-{0}-R3".format(TASK),
                        path_line="goal=goal-x")
                face, _window = review_record._path_window_output(
                    evidence_dir=gov, task_id=TASK, raw_task_id=TASK,
                    task_contract="task", line_gate="G6", round_n=4,
                    result_norm="NEEDS_CHANGE", limit=3)
                expected_nc = 5 if kind == "goal" else 1
                self.assertEqual(expected_nc, face["nc"], (name, face))
                violations, _d, suppressed = (
                    review_domain._review_limit_path_face(gov,
                                                          task_ids=[TASK]))
                self.assertEqual([], violations, (name, violations))
                self.assertEqual(kind != "goal", TASK in suppressed,
                                 (name, suppressed))

    def test_m08_parking_handoff_isolated_op_id_and_archive_recovery(self):
        import re
        import archive
        parked_row = self._park_task_line()
        handoff = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(handoff and handoff.get("ok"), handoff)
        ledger = self.gov / "evidence-log.md"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        changed = []
        for line in lines:
            if line.strip().startswith("| {0} |".format(parked_row)):
                cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
                cells[4] = re.sub(
                    r"governance-store evidence-append op-[0-9a-f]{32}",
                    "governance-store evidence-append op-deadbeefdeadbeefdeadbeefdeadbeef",
                    cells[4])
                line = "| " + " | ".join(cells) + " |"
            changed.append(line)
        ledger.write_text("\n".join(changed) + "\n", encoding="utf-8")
        broken = gb.task_line_parking_handoff(self.gov, TASK)
        self.assertTrue(broken)
        self.assertFalse(broken["ok"], broken)
        self.assertIn("操作标识", broken.get("diagnostic", ""))
        # Normal distribution main archived / parking hot still resolves.
        normal = self.root / "main-archived"
        normal.mkdir()
        normal_gov = _prepare_project(normal)
        normal_parked = self._park_task_line(normal)
        normal_handoff = gb.task_line_parking_handoff(normal_gov, TASK)
        self.assertTrue(normal_handoff and normal_handoff["ok"])
        main_row = normal_handoff["main_row"]
        hot_lines = (normal_gov / "evidence-log.md").read_text(
            encoding="utf-8").splitlines()
        moved = [line for line in hot_lines
                 if line.strip().startswith("| EVD-")
                 and "| 换路径 |" in line]
        kept = [line for line in hot_lines if line not in moved]
        (normal_gov / "evidence-log.md").write_text(
            "\n".join(kept) + "\n", encoding="utf-8")
        arch = normal_gov / "archive" / "evidence"
        arch.mkdir(parents=True, exist_ok=True)
        (arch / "v0.1.0~v0.2.0.md").write_text(
            "\n".join(moved) + "\n", encoding="utf-8")
        resolved = gb.task_line_parking_handoff(normal_gov, TASK)
        self.assertTrue(resolved and resolved.get("ok"), resolved)
        self.assertEqual("REVIEW-{0}-R9".format(TASK),
                         resolved["trigger_review"])
        # Archived formal rows + new-information recovery in both environments.
        archived_root = self.root / "archived-recovery"
        archived_root.mkdir()
        archived_gov = _prepare_project(archived_root)
        archived_parked = self._park_task_line(archived_root)
        (archived_gov / "plan-tracker.md").write_text(
            "# Fixture\n\n### 优先级一览\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| P0 | {0} | task line | — | 1.0.0 | TBD | 已完成 |\n".format(TASK),
            encoding="utf-8")
        with mock.patch.object(archive, "ROOT", archived_root), \
                mock.patch.object(archive, "PLUGIN_ROOT", archived_root):
            archived = archive.migrate_by_version(
                "1.0.0", "1.0.0", dry_run=False, migrate_evidence=True)
        self.assertTrue(archived.get("success"), archived)
        self.assertNotIn(archived_parked,
                         (archived_gov / "evidence-log.md").read_text(
                             encoding="utf-8"))
        new_evd = "EVD-5"
        with (archived_gov / "evidence-log.md").open("a", encoding="utf-8") as fh:
            fh.write(
                "| {0} | {1} | 披露 | 新的证据行用于解停。{2} | {3} | - | "
                "coordinator | {4} | G6 | 已登记 |\n".format(
                    new_evd, TASK, GOAL_TEXT, BASIS, DAY))
        recovery = _append_path(
            archived_root, n=4, path_switch_type="swap-actor-or-tool",
            path_trigger_review="REVIEW-{0}-R9".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(recovery.get("error"), recovery)
        for bridge in (gb, types.SimpleNamespace()):
            with mock.patch.dict(sys.modules, {"goal_bridge": bridge}):
                self.assertIsNone(review_record._task_line_parked_row(
                    archived_gov, TASK))
                self.assertIsNone(review_record.line_parked_guard(
                    TASK, "G6", 12, governance_dir=archived_gov))

    def test_m08_status_surface_blockers_children_other_gate_and_bind(self):
        import governance_readers
        from governance_views import build_delivery_trust_snapshot
        # Dependency blocker.
        loop_workflow.start(self.root, unit_id="FIX-991-dep",
                            task="FIX-991-dep", tier="setup", gate="G2",
                            goal="Dependency", acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id=TASK, task=TASK, tier="setup",
                            gate="G2", goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed",
                            dependencies=("FIX-991-dep",))
        self._park_task_line()
        status = governance_readers.loop_state(self.root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("new information", unit["next_action"][:100].lower())
        self.assertIn("Resume after verifying dependencies",
                      unit["next_action"])
        self.assertIn("FIX-991-dep", unit["next_action"])
        self.assertNotIn("Rework the recorded finding", unit["next_action"])
        snapshot = build_delivery_trust_snapshot(self.root, TASK)
        self.assertIn("parked", snapshot["Next action"][:100].lower())
        # Blocking child.
        child_root = self.root / "child"
        child_root.mkdir()
        _prepare_project(child_root)
        loop_workflow.start(child_root, unit_id=TASK, task=TASK,
                            tier="inner", gate="G6", goal="Parent",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(child_root, unit_id="FIX-991-child", task=TASK,
                            tier="inner", gate="G6", parent=TASK,
                            goal="Child", acceptance="The specified behavior is observed")
        self._park_task_line(child_root)
        status = governance_readers.loop_state(child_root)
        parent = next(item for item in status["units"]
                      if item["flow_unit_id"] == TASK)
        self.assertIn("Wait for child work before G6", parent["next_action"])
        self.assertNotIn("Rework the recorded finding", parent["next_action"])
        # Other gate on the same task is not suppressed by a goal-line park.
        other_root = self.root / "other-gate"
        other_root.mkdir()
        other_gov = _prepare_project(other_root)
        loop_workflow.start(other_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Other gate",
                            acceptance="The specified behavior is observed")
        _write_goal_artifact(
            other_root, path_state={"line_parked": {TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {"trigger_id": "park-token",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        status = governance_readers.loop_state(other_root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        # Bind a goal after the task line is parked: task park still shown.
        bind_root = self.root / "bind-after"
        bind_root.mkdir()
        bind_gov = _prepare_project(bind_root)
        loop_workflow.start(bind_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Bind after",
                            acceptance="The specified behavior is observed")
        self._park_task_line(bind_root)
        _write_goal_artifact(bind_root, goal_id="goal-bind",
                             task_ref=TASK, state="RUNNING")
        status = governance_readers.loop_state(bind_root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual("parked", unit["review_line"]["task"]["state"])
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertNotIn("Rework the recorded finding", unit["next_action"])
        # Goal line non-RUNNING artifact still parks the unit.
        nonrun_root = self.root / "non-running"
        nonrun_root.mkdir()
        _prepare_project(nonrun_root)
        loop_workflow.start(nonrun_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Non-running",
                            acceptance="The specified behavior is observed")
        _write_goal_artifact(
            nonrun_root, goal_id="goal-nonrun", task_ref=TASK,
            state="PARKED",
            path_state={"parked": True,
                        "handoff": {"trigger_id": "trig-park"},
                        "line_parked": {TASK + ":G2": {
                            "trigger_id": "park-token",
                            "parked_at": "2026-12-27T00:00:00",
                            "handoff": {"trigger_id": "park-token",
                                        "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}})
        status = governance_readers.loop_state(nonrun_root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual("parked", unit["review_line"]["goal"]["state"])
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertNotIn("Rework the recorded finding", unit["next_action"])

    def test_m08_alias_three_switches_first_round_reset_and_dual_guard(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690", tier="inner", gate="G6",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        summaries = {}
        for round_n in range(4):
            summary = _register(
                self.root, task_id="FIX-690.c3m", round_n=round_n,
                gate_id="G6", unit_id="FIX-690.c3m",
                reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
            self.assertEqual("REVIEW-FIX-690-R{0}".format(round_n),
                             summary["review_id"])
            summaries[round_n] = summary
        self.assertIn("the limit is reached",
                      summaries[3].get("next_round_guidance") or "")
        _append_path(self.root, task="FIX-690", n=1,
                     path_trigger_review="REVIEW-FIX-690-R3")
        after = _register(
            self.root, task_id="FIX-690.c3m", round_n=4, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer")
        self.assertNotIn("error", after, after)
        self.assertEqual("REVIEW-FIX-690-R4", after["review_id"])
        self.assertEqual(1, after["path_window"]["nc"])
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n, round_n in ((2, 7), (3, 11)):
            result = _append_path(
                self.root, task="FIX-690", n=n,
                path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-FIX-690-R{0}".format(round_n))
            self.assertFalse(result.get("error"), result)
        self.assertTrue(result["task_line"]["parked"], result)
        for request_task in ("FIX-690.c3m", "FIX-690"):
            refused = _register(
                self.root, task_id=request_task, round_n=12, gate_id="G6",
                unit_id="FIX-690.c3m", reviewer="Code Reviewer",
                report_name="observation-12.md")
            self.assertTrue(refused.get("error"), refused)
            self.assertEqual("line_parked",
                             (refused.get("details") or {}).get("cause_key"),
                             refused)

    def test_m08_third_input_bind_intent_then_applicable_switch(self):
        from delivery_acceptance import CONTRACT
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Third input",
                            acceptance="The specified behavior is observed")
        summaries = {}
        for round_n in range(4):
            summary = _register(
                self.root, task_id="FIX-690.c3m", round_n=round_n,
                gate_id="G6", unit_id="FIX-690.c3m",
                reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
        guidance = summaries[3].get("next_round_guidance") or ""
        self.assertIn("PREFIX-NNN", guidance)
        self.assertNotIn("evidence-append --type 换路径 --task FIX-690.c3m",
                         guidance)
        contract = {
            "schema_version": 1, "goal_id": "goal-dotted",
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (self.root / CONTRACT).write_text(json.dumps(contract),
                                          encoding="utf-8")
        (self.root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(
            "goal-dotted", intent="Keep the dotted task moving.",
            governance_dir=self.gov)
        self.assertFalse(bound.get("error"), bound)
        artifact_path = self.gov / "goal-bridge" / "goal-dotted.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        if "path_state" not in artifact:
            artifact["path_state"] = _default_path_state()
        artifact["task_ref"] = "FIX-690.c3m"
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        summary = _register(
            self.root, task_id="FIX-690.c3m", round_n=4, gate_id="G6",
            unit_id="FIX-690.c3m", reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("alias:FIX-690.c3m", summary["path_window"]["line"])
        self.assertEqual("not_applicable", summary["path_window"]["state"])
        guidance = summary.get("next_round_guidance") or ""
        self.assertIn("goal-bridge --action path-switch", guidance)
        start = guidance.index("goal-bridge --action path-switch")
        end = len(guidance)
        for separator in (". Do not", "; do not", " Do not"):
            if separator in guidance[start:]:
                end = start + guidance[start:].index(separator)
                break
        command = guidance[start:end].strip()
        proc = _run_cli(self.root, *_goal_command_argv(command))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual(1, payload["line_switch_index"])


    def test_m08_whole_goal_refusal_output_command_runs(self):
        from delivery_acceptance import CONTRACT
        contract = {
            "schema_version": 1, "goal_id": "goal-fix717",
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (self.root / CONTRACT).write_text(json.dumps(contract),
                                          encoding="utf-8")
        (self.root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent("goal-fix717",
                               intent="Keep the goal moving.",
                               governance_dir=self.gov)
        self.assertNotIn("error", bound, bound)
        runtime = self.gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        data["flow_units"].append({
            "flow_unit_id": "goal-fix717-child",
            "parent_unit_id": "goal-fix717", "task_id": "goal-fix717",
            "runtime_status": "active", "gate_history": [],
            "gate_state": {"gate_id": "G9", "status": "pending",
                           "last_result": None},
            "loop_state": {"last_gate_result": None},
        })
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        self.assertNotIn("error", gb.record_execution(
            "goal-fix717", rounds=1, tokens=100, seconds=10,
            governance_dir=self.gov))
        triggered = gb.record_execution(
            "goal-fix717", rounds=2, tokens=1_500_000, seconds=20,
            governance_dir=self.gov)
        self.assertEqual("switch_required",
                         (triggered.get("path_review") or {}).get("result"),
                         triggered)
        err = gb.record_execution(
            "goal-fix717", rounds=3, tokens=1_500_000, seconds=21,
            governance_dir=self.gov)
        self.assertEqual("path_switch_required", err.get("code"), err)
        detail = err.get("detail") or ""
        start = detail.index("goal-bridge --action path-switch")
        end = detail.index(" 登记新路径", start)
        command = detail[start:end]
        proc = _run_cli(self.root, *_goal_command_argv(command))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual("path-2", payload["current_path_id"])

    def test_m08_third_input_unregistered_unit_round_succeeds(self):
        loop_workflow.start(self.root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Existing unit",
                            acceptance="The specified behavior is observed")
        summary = _register(
            self.root, task_id="FIX-690.zzz", round_n=0, gate_id=None,
            unit_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="unregistered.md",
            report_text="Unregistered.\n**审查结论**: **NEEDS_CHANGE**\n")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("REVIEW-FIX-690.zzz-R0", summary["review_id"])
        self.assertEqual("alias:FIX-690.zzz",
                         summary["path_window"]["line"])
        self.assertEqual("not_applicable",
                         summary["path_window"]["state"])

    def test_m08_status_surface_completed_withdrawn_and_issue_priority(self):
        import governance_readers
        # Completed unit: no current parked/rework guidance replaces the
        # completion sentence; the parked review-line fact stays visible.
        completed = self.root / "completed"
        completed.mkdir()
        completed_gov = _prepare_project(completed)
        loop_workflow.start(completed, unit_id=TASK, task=TASK,
                            tier="inner", gate="G6", goal="Completed",
                            acceptance="The specified behavior is observed")
        approved = _register(
            completed, round_n=0, result="APPROVED", gate_id="G6",
            unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", approved, approved)
        self._park_task_line(completed, date=_utc_tomorrow())
        status = governance_readers.loop_state(completed)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual("completed", unit["runtime_status"])
        self.assertEqual("parked", unit["review_line"]["task"]["state"])
        self.assertIn("complete", unit["next_action"].lower())
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        self.assertNotIn("Rework the recorded finding", unit["next_action"])
        # Withdrawn unit: same rule.
        withdrawn = self.root / "withdrawn"
        withdrawn.mkdir()
        _prepare_project(withdrawn)
        loop_workflow.start(withdrawn, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Withdrawn",
                            acceptance="The specified behavior is observed")
        self._park_task_line(withdrawn)
        runtime = loop_workflow.runtime_path(withdrawn)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        unit_state = data["flow_units"][0]
        unit_state["runtime_status"] = "withdrawn"
        unit_state["loop_state"]["active_loop"] = False
        unit_state["gate_state"]["status"] = "withdrawn"
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        status = governance_readers.loop_state(withdrawn)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual("withdrawn", unit["runtime_status"])
        self.assertEqual("parked", unit["review_line"]["task"]["state"])
        self.assertIn("Withdrawn", unit["next_action"])
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        # Evidence issue has priority over parked guidance.
        issue_root = self.root / "issue"
        issue_root.mkdir()
        _prepare_project(issue_root)
        loop_workflow.start(issue_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Issue",
                            acceptance="The specified behavior is observed")
        self._park_task_line(issue_root)
        runtime = loop_workflow.runtime_path(issue_root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        unit_state = data["flow_units"][0]
        unit_state["gate_state"]["status"] = "failed"
        unit_state["gate_state"]["last_result"] = "NEEDS_CHANGE"
        unit_state["loop_state"]["last_gate_result"] = "NEEDS_CHANGE"
        unit_state["gate_state"]["evidence_refs"] = [
            "review-FIX-991-R0.md"]
        unit_state["gate_history"] = [{
            "gate": "G2", "tier": "setup", "iteration": 0,
            "result": "NEEDS_CHANGE",
            "evidence_ref": "review-FIX-991-R0.md",
            "actor": "Requirement Reviewer", "cas_version": 0,
            "decision": "iterate"}]
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        status = governance_readers.loop_state(issue_root)
        self.assertEqual("invalid", status["state"])
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual("unverified", unit["runtime_status"])
        self.assertIn("restore or verify", unit["next_action"])
        self.assertNotIn("parked", unit["next_action"][:100].lower())


class Round1ReworkTests(Fix717TestCase):
    """Review round 1 rework: M1-01 applicability and M1-04 real entries."""

    def _full_line_parked(self, *, entry_trigger="park-token",
                          handoff_trigger="park-token",
                          handoff_review=None, extra=None):
        handoff = {"trigger_id": handoff_trigger}
        if handoff_review is not None:
            handoff["trigger_review"] = handoff_review
        entry = {"trigger_id": entry_trigger,
                 "parked_at": "2026-12-27T00:00:00",
                 "handoff": handoff}
        path_state = {"line_parked": {TASK + ":G2": entry}}
        if extra:
            path_state.update(extra)
        _write_goal_artifact(self.root, path_state=path_state)

    def _bound_goal(self, root, goal_id="goal-fix717", *, task_ref=None):
        from delivery_acceptance import CONTRACT
        root = Path(root)
        gov = root / ".governance"
        contract = {
            "schema_version": 1, "goal_id": goal_id,
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (root / CONTRACT).write_text(json.dumps(contract), encoding="utf-8")
        (root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(goal_id, intent="Keep the goal moving.",
                               governance_dir=gov)
        self.assertNotIn("error", bound, bound)
        runtime = gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        if len(data["flow_units"]) == 1:
            data["flow_units"].append({
                "flow_unit_id": goal_id + "-child",
                "parent_unit_id": goal_id,
                "task_id": goal_id, "runtime_status": "active",
                "gate_history": [],
                "gate_state": {"gate_id": "G9", "status": "pending",
                               "last_result": None},
                "loop_state": {"last_gate_result": None},
            })
            runtime.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
        if task_ref:
            recorded = gb.record_execution(
                goal_id, rounds=1, tokens=1, seconds=1,
                task_ref=task_ref, governance_dir=gov)
            self.assertNotIn("error", recorded, recorded)
        return gov / "goal-bridge" / (goal_id + ".json")

    def _drive_to_switch_pending(self, root, goal_id="goal-fix717"):
        self._bound_goal(root, goal_id)
        gov = Path(root) / ".governance"
        first = gb.record_execution(goal_id, rounds=1, tokens=100,
                                    seconds=10, governance_dir=gov)
        self.assertNotIn("error", first, first)
        triggered = gb.record_execution(goal_id, rounds=2, tokens=1_500_000,
                                        seconds=20, governance_dir=gov)
        self.assertNotIn("error", triggered, triggered)
        self.assertEqual("switch_required",
                         (triggered.get("path_review") or {}).get("result"),
                         triggered)
        return gov / "goal-bridge" / (goal_id + ".json")

    def _add_tree_stop_pending(self, artifact):
        artifact["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "PENDING",
            "dimensions": ["tokens"],
            "observation": {"sessions": 1, "open_steps": 0,
                            "missing_sessions": 0, "missing_usage": 0,
                            "flush_failures": 0},
        }
        artifact["native_dsh"] = {"session_id": "unit-session",
                                  "revision": 1, "profile_sha256": "0" * 64}

    def test_m1_01_parked_line_reconcile_no_conclusion_no_command(self):
        self._full_line_parked(
            handoff_review="REVIEW-{0}-R3".format(TASK))
        ledger_dir = self.gov / "authority-ledger"
        ledger_dir.mkdir(parents=True, exist_ok=True)
        (ledger_dir / "events.jsonl").write_text("{not json\n",
                                                 encoding="utf-8")
        text = _status_text(self.root)
        self.assertIn("line_parked_verify=goal-bridge --action status --goal goal-fix717",
                      text)
        self.assertNotIn("line_parked_command=", text)
        self.assertNotIn("--action path-switch", text)
        status = json.loads(_run_cli(
            self.root, "goal-bridge", "--action", "status",
            "--goal", "goal-fix717").stdout)
        self.assertIn("path_switch", status)
        line_judgment = status["path_switch"]["lines"][TASK + ":G2"]
        self.assertIsNone(line_judgment.get("command_kind"), line_judgment)
        self.assertIn("no_conclusion",
                      (line_judgment.get("verify_reason") or "").lower())
        refused = review_record.line_parked_guard(
            TASK, "G2", 4, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertIn("goal-bridge --action status --goal", refused["error"])

    def test_m1_01_parked_entry_handoff_conflict_no_command(self):
        self._full_line_parked(
            entry_trigger="entry-token", handoff_trigger="handoff-token",
            handoff_review="REVIEW-{0}-R3".format(TASK))
        text = _status_text(self.root)
        self.assertNotIn("line_parked_command=", text)
        self.assertIn("line_parked_verify=", text)
        self.assertNotIn("entry-token", text)
        self.assertNotIn("handoff-token", text)
        status = json.loads(_run_cli(
            self.root, "goal-bridge", "--action", "status",
            "--goal", "goal-fix717").stdout)
        line_judgment = status["path_switch"]["lines"][TASK + ":G2"]
        self.assertIsNone(line_judgment.get("command_kind"), line_judgment)
        self.assertIn("conflict",
                      (line_judgment.get("verify_reason") or "").lower())
        refused = review_record.line_parked_guard(
            TASK, "G2", 4, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertNotIn("entry-token", refused["error"])
        self.assertNotIn("handoff-token", refused["error"])

    def test_m1_01_parked_handoff_missing_round_cannot_borrow_pending(self):
        self._full_line_parked(
            entry_trigger="park-token", handoff_trigger="park-token",
            handoff_review=None,
            extra={"line_pending": {TASK + ":G2": {
                "trigger_id": "line-token",
                "trigger_review": "REVIEW-{0}-R3".format(TASK)}}})
        for round_n in range(4):
            _seed_review_event(self.gov, TASK, round_n, "NEEDS_CHANGE",
                               gate="G2")
        text = _status_text(self.root)
        self.assertNotIn("line_parked_command=", text)
        self.assertIn("line_parked_verify=", text)
        status = json.loads(_run_cli(
            self.root, "goal-bridge", "--action", "status",
            "--goal", "goal-fix717").stdout)
        line_judgment = status["path_switch"]["lines"][TASK + ":G2"]
        self.assertIsNone(line_judgment.get("command_kind"), line_judgment)
        self.assertIsNone(line_judgment.get("trigger_review"), line_judgment)
        self.assertNotIn("line-token", text)
        refused = review_record.line_parked_guard(
            TASK, "G2", 4, governance_dir=self.gov)
        self.assertIsNotNone(refused)
        self.assertNotIn("--action path-switch --goal", refused["error"])
        self.assertNotIn("park-token", refused["error"])

    def test_m1_01_record_refusal_tree_pending_priority_bound_states(self):
        cases = ("switch_pending", "parked", "line_parked")
        for case in cases:
            with self.subTest(case=case):
                root = self.root / case
                root.mkdir()
                _prepare_project(root)
                gov = Path(root) / ".governance"
                if case == "switch_pending":
                    artifact_path = self._drive_to_switch_pending(root)
                    artifact = json.loads(artifact_path.read_text(
                        encoding="utf-8"))
                    self._add_tree_stop_pending(artifact)
                    artifact_path.write_text(json.dumps(artifact),
                                             encoding="utf-8")
                    refused = gb.record_execution(
                        "goal-fix717", rounds=3, tokens=1_500_000,
                        seconds=21, governance_dir=gov)
                elif case == "parked":
                    artifact_path = self._bound_goal(root)
                    artifact = json.loads(artifact_path.read_text(
                        encoding="utf-8"))
                    artifact["state"] = "PARKED"
                    artifact.setdefault("path_state", _default_path_state())
                    artifact["path_state"].update({
                        "parked": True,
                        "handoff": {"trigger_id": "trig-park",
                                    "parked_at": "2026-12-27T00:00:00"},
                    })
                    self._add_tree_stop_pending(artifact)
                    artifact_path.write_text(json.dumps(artifact),
                                             encoding="utf-8")
                    refused = gb.record_execution(
                        "goal-fix717", rounds=2, tokens=100, seconds=10,
                        governance_dir=gov)
                else:
                    artifact_path = self._bound_goal(root, task_ref=TASK)
                    artifact = json.loads(artifact_path.read_text(
                        encoding="utf-8"))
                    artifact["path_state"]["line_parked"] = {
                        TASK + ":G6": {
                            "trigger_id": "park-token",
                            "parked_at": "2026-12-27T00:00:00",
                            "handoff": {
                                "trigger_id": "park-token",
                                "trigger_review":
                                    "REVIEW-{0}-R3".format(TASK)}}}
                    self._add_tree_stop_pending(artifact)
                    artifact_path.write_text(json.dumps(artifact),
                                             encoding="utf-8")
                    refused = gb.record_execution(
                        "goal-fix717", rounds=2, tokens=100, seconds=10,
                        task_ref=TASK, line_key=TASK + ":G6",
                        governance_dir=gov)
                self.assertTrue(refused.get("error"), refused)
                self.assertEqual(gb.CODE_TREE_TAIL_PENDING,
                                 refused.get("code"), refused)
                self.assertFalse(refused.get("command"), refused)
                self.assertNotIn("--action path-switch",
                                 refused.get("detail") or "")
                self.assertIn("tree", (refused.get("detail") or "").lower())

    def test_m1_01_whole_goal_pending_parked_legacy_and_stale_combo(self):
        cases = [
            ("pending", "RUNNING",
             {"switch_pending": True,
              "pending_switch": {"trigger_id": "trig-pending"}},
             "switch_pending", "trig-pending", False),
            ("parked", "PARKED",
             {"parked": True, "handoff": {"trigger_id": "trig-parked"}},
             "parked", "trig-parked", True),
            ("draining", "DRAINING", None,
             "legacy_recovery", "recovery:DRAINING:goal-fix717:3", True),
            ("checkpointed", "CHECKPOINTED", None,
             "legacy_recovery", "recovery:CHECKPOINTED:goal-fix717:3", True),
        ]
        for name, state, path_state, mode, token, new_info in cases:
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                _prepare_project(root)
                _write_goal_artifact(
                    root, state=state, path_state=path_state, revision=3)
                text = _status_text(root)
                self.assertIn("path_switch_command=", text)
                command = _line_value(text, "path_switch_command=")
                self.assertIn("trigger_id=" + token, command)
                if new_info:
                    self.assertIn("DEC-<n>", text)
                    self.assertIn("EVD-<n>", text)
                    self.assertIn("--stagnation-evidence", text)
                status = json.loads(_run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", "goal-fix717").stdout)
                whole = status["path_switch"]["whole"]
                self.assertEqual(mode, whole.get("mode"), whole)
                self.assertEqual(token, whole.get("trigger_id"), whole)
                self.assertEqual(new_info, whole.get("requires_new_info"),
                                 whole)
                self.assertEqual("whole_path_switch",
                                 whole.get("command_kind"), whole)
                if mode == "legacy_recovery":
                    self.assertIn("legacy_recovery_token=" + token, text)
                    new_evd = _add_new_evd(root)
                    proc = _run_cli(
                        root, *_goal_command_argv(
                            command, path_id="path-" + name,
                            idea="Recover " + name,
                            extra_evidence=new_evd))
                    self.assertEqual(0, proc.returncode,
                                     proc.stdout + proc.stderr)
                    payload = json.loads(proc.stdout)
                    self.assertNotIn("error", payload, payload)
                    self.assertEqual("RUNNING", payload["state"])
        stale_root = self.root / "stale-parked-flag"
        stale_root.mkdir()
        _prepare_project(stale_root)
        _write_goal_artifact(
            stale_root, state="RUNNING",
            path_state={"parked": True,
                        "handoff": {"trigger_id": "trig-stale"}})
        text = _status_text(stale_root)
        self.assertNotIn("path_switch_command=", text)
        self.assertNotIn("--action path-switch", text)

    def test_m1_04_third_input_formal_bind_and_record_then_limit_switch(self):
        from delivery_acceptance import CONTRACT
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690.c3m", tier="inner", gate="G6",
                            goal="Third input",
                            acceptance="The specified behavior is observed")
        contract = {
            "schema_version": 1, "goal_id": "goal-dotted",
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (self.root / CONTRACT).write_text(json.dumps(contract),
                                          encoding="utf-8")
        (self.root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent("goal-dotted",
                               intent="Keep the dotted task moving.",
                               governance_dir=self.gov)
        self.assertNotIn("error", bound, bound)
        recorded = gb.record_execution(
            "goal-dotted", rounds=1, tokens=1, seconds=1,
            task_ref="FIX-690.c3m", governance_dir=self.gov)
        self.assertNotIn("error", recorded, recorded)
        artifact = json.loads(
            (self.gov / "goal-bridge" / "goal-dotted.json").read_text(
                encoding="utf-8"))
        self.assertEqual("FIX-690.c3m", artifact.get("task_ref"))
        summaries = {}
        for round_n in range(4):
            summary = _register(
                self.root, task_id="FIX-690.c3m", round_n=round_n,
                gate_id="G6", unit_id="FIX-690.c3m",
                reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
        guidance = summaries[3].get("next_round_guidance") or ""
        self.assertIn("goal-bridge --action path-switch", guidance)
        self.assertIn("--line-key FIX-690.c3m:G6", guidance)
        self.assertNotIn("evidence-append --type 换路径 --task FIX-690.c3m",
                         guidance)
        start = guidance.index("goal-bridge --action path-switch")
        end = len(guidance)
        for separator in (". Do not", "; do not", " Do not"):
            if separator in guidance[start:]:
                end = start + guidance[start:].index(separator)
                break
        command = guidance[start:end].strip()
        proc = _run_cli(self.root, *_goal_command_argv(
            command, path_id="dotted-path-2",
            idea="Narrow the dotted task step"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual(1, payload["line_switch_index"])
        artifact_after = json.loads(
            (self.gov / "goal-bridge" / "goal-dotted.json").read_text(
                encoding="utf-8"))
        self.assertIn("FIX-690.c3m:G6",
                      artifact_after["path_state"]["line_paths"])

    def test_m1_04_real_replay_b_refusal_command_and_tree_pending_negative(self):
        self._drive_to_switch_pending(self.root)
        refused = gb.record_execution(
            "goal-fix717", rounds=3, tokens=1_500_000, seconds=21,
            governance_dir=self.gov)
        self.assertTrue(refused.get("error"), refused)
        self.assertEqual(gb.CODE_PATH_SWITCH_REQUIRED,
                         refused.get("code"), refused)
        detail = refused.get("detail") or ""
        start = detail.index("goal-bridge --action path-switch")
        end = detail.index(" 登记新路径", start)
        command = detail[start:end]
        self.assertNotIn("--line-key", command)
        proc = _run_cli(self.root, *_goal_command_argv(command))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual("path-2", payload["current_path_id"])
        tree_root = self.root / "tree-pending"
        tree_root.mkdir()
        _prepare_project(tree_root)
        tree_artifact = self._drive_to_switch_pending(tree_root)
        artifact = json.loads(tree_artifact.read_text(encoding="utf-8"))
        self._add_tree_stop_pending(artifact)
        tree_artifact.write_text(json.dumps(artifact), encoding="utf-8")
        refused_tree = gb.record_execution(
            "goal-fix717", rounds=3, tokens=1_500_000, seconds=21,
            governance_dir=Path(tree_root) / ".governance")
        self.assertTrue(refused_tree.get("error"), refused_tree)
        self.assertEqual(gb.CODE_TREE_TAIL_PENDING,
                         refused_tree.get("code"), refused_tree)
        self.assertFalse(refused_tree.get("command"), refused_tree)
        self.assertNotIn("--action path-switch",
                         refused_tree.get("detail") or "")
        text = _status_text(tree_root)
        self.assertNotIn("path_switch_command=", text)
        self.assertIn("tree_stop=PENDING", text)

    def test_m1_02_first_registration_persists_path_window_and_replays(self):
        # M2-03: counterexamples A and C each build their own project and
        # report independently through subTest, so A cannot hide C.
        def counterexample_a(root):
            _prepare_project(root)
            loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                                goal="Deliver " + TASK,
                                acceptance="The specified behavior is observed")
            summaries = {}
            for round_n in range(4):
                summary = _register(root, round_n=round_n, gate_id="G6",
                                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                summaries[round_n] = summary
            first = summaries[3]["path_window"]
            record_path = Path(summaries[3]["review_file"])
            record_text = record_path.read_text(encoding="utf-8")
            matches = [line for line in record_text.splitlines()
                       if line.startswith("- path_window: ")]
            self.assertEqual(1, len(matches), record_text)
            self.assertEqual(first, json.loads(
                matches[0][len("- path_window: "):]))
            gov = Path(root) / ".governance"
            ledger_path = gov / "authority-ledger" / "events.jsonl"
            ledger_before = ledger_path.read_bytes()
            record_before = record_path.read_bytes()
            # Counterexample A: bind a RUNNING goal to the task after the
            # first registration, then replay the same receipt.
            self._bound_goal(root, task_ref=TASK)
            replay = _register(root, round_n=3, gate_id="G6",
                               unit_id=TASK, reviewer="Code Reviewer",
                               report_name="observation-3.md")
            self.assertNotIn("error", replay, replay)
            self.assertEqual(first, replay["path_window"])
            self.assertNotIn("replay", replay["path_window"])
            self.assertEqual("task", replay["path_window"]["line"])
            self.assertEqual(ledger_before, ledger_path.read_bytes())
            self.assertEqual(record_before, record_path.read_bytes())

        def counterexample_c(root):
            _prepare_project(root)
            loop_workflow.start(root, unit_id=TASK, tier="inner",
                                gate="G6", goal="Deliver " + TASK,
                                acceptance="The specified behavior is observed")
            summaries = {}
            for round_n in range(4):
                summary = _register(root, round_n=round_n, gate_id="G6",
                                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                summaries[round_n] = summary
            first = summaries[3]["path_window"]
            self.assertEqual(3, first["limit"])
            plugin_home = root / "plugin-home"
            (plugin_home / "core").mkdir(parents=True)
            (plugin_home / "core" /
             "loop-engineering-registry.json").write_text(
                json.dumps({"review_segment_fuse": {
                    "max_rework_rounds": 2}}), encoding="utf-8")
            record = Path(summaries[3]["review_file"])
            record_before = record.read_bytes()
            gov = Path(root) / ".governance"
            ledger = gov / "authority-ledger" / "events.jsonl"
            ledger_before = ledger.read_bytes()
            replay = _register(
                root, round_n=3, gate_id="G6", unit_id=TASK,
                reviewer="Code Reviewer", report_name="observation-3.md",
                plugin_home=plugin_home)
            self.assertNotIn("error", replay, replay)
            self.assertEqual(first, replay["path_window"])
            self.assertNotIn("replay", replay["path_window"])
            self.assertEqual(record_before, record.read_bytes())
            self.assertEqual(ledger_before, ledger.read_bytes())

        for name, runner in (("A", counterexample_a),
                             ("C", counterexample_c)):
            with self.subTest(counterexample=name):
                root = self.root / ("counterexample-" + name.lower())
                root.mkdir()
                runner(root)

    def test_m1_02_archived_line_path_segment_replay_is_stored_verbatim(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        self._bound_goal(self.root, task_ref=TASK)
        summaries = {}
        for round_n in range(4):
            summary = _register(self.root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
        guidance = summaries[3].get("next_round_guidance") or ""
        self.assertIn("goal-bridge --action path-switch", guidance)
        start = guidance.index("goal-bridge --action path-switch")
        end = len(guidance)
        for separator in (". Do not", "; do not", " Do not"):
            if separator in guidance[start:]:
                end = start + guidance[start:].index(separator)
                break
        command = guidance[start:end].strip()
        proc = _run_cli(self.root, *_goal_command_argv(
            command, path_id="line-path-1",
            idea="Narrow the archived line step"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        switched = json.loads(proc.stdout)
        self.assertNotIn("error", switched, switched)
        self.assertEqual(1, switched["line_switch_index"])
        after = _register(self.root, round_n=4, gate_id="G6",
                          unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", after, after)
        first = after["path_window"]
        self.assertEqual("goal:G6", first["line"])
        self.assertEqual("ok", first["state"])
        self.assertEqual(1, first["nc"])
        self.assertEqual(1, first["switches"])
        self.assertEqual(3, first["limit"])
        passed = _register(self.root, round_n=5, result="APPROVED",
                           gate_id="G6", unit_id=TASK,
                           reviewer="Code Reviewer")
        self.assertNotIn("error", passed, passed)
        artifact = json.loads(
            (self.gov / "goal-bridge" / "goal-fix717.json").read_text(
                encoding="utf-8"))
        self.assertFalse(
            (artifact["path_state"].get("line_paths") or {}).get(
                TASK + ":G6"), artifact["path_state"])
        self.assertTrue(
            (artifact["path_state"].get("line_path_history") or {}).get(
                TASK + ":G6"), artifact["path_state"])
        record_path = Path(after["review_file"])
        record_before = record_path.read_bytes()
        ledger_path = self.gov / "authority-ledger" / "events.jsonl"
        ledger_before = ledger_path.read_bytes()
        replay = _register(self.root, round_n=4, gate_id="G6",
                           unit_id=TASK, reviewer="Code Reviewer",
                           report_name="observation-4.md")
        self.assertNotIn("error", replay, replay)
        self.assertEqual(first, replay["path_window"])
        self.assertNotIn("replay", replay["path_window"])
        self.assertEqual(record_before, record_path.read_bytes())
        self.assertEqual(ledger_before, ledger_path.read_bytes())

    def test_m1_02_old_receipt_without_field_is_marked_recomputed(self):
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(self.root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
        record_path = Path(summary["review_file"])
        text = record_path.read_text(encoding="utf-8")
        stripped = "\n".join(
            line for line in text.splitlines()
            if not line.startswith("- path_window: ")) + "\n"
        record_path.write_text(stripped, encoding="utf-8")
        # FIX-720: emulate the pre-FIX-720 ledger shape (no path_window
        # anchor copy) so this remains a genuinely legacy receipt.
        import authority_ledger as _al
        ledger_path = self.root / ".governance/authority-ledger/events.jsonl"
        events = [json.loads(line) for line in
                  ledger_path.read_text(encoding="utf-8").splitlines()
                  if line.strip()]
        for event in events:
            payload = event.get("payload")
            if (event.get("kind") == "review_recorded"
                    and isinstance(payload, dict)):
                payload.pop("path_window", None)
        previous = _al.GENESIS_HASH
        for event in events:
            event["prev_hash"] = previous
            event["hash"] = _al._event_hash(event)
            previous = event["hash"]
        ledger_path.write_text(
            "".join(_al._canonical_event(event) + "\n" for event in events),
            encoding="utf-8")
        snapshot = ledger_path.with_name("snapshot.json")
        if snapshot.exists():
            snapshot.unlink()
        before = record_path.read_bytes()
        plugin_home = self.root / "plugin-home"
        (plugin_home / "core").mkdir(parents=True)
        (plugin_home / "core" / "loop-engineering-registry.json").write_text(
            json.dumps({"review_segment_fuse": {"max_rework_rounds": 2}}),
            encoding="utf-8")
        replay = _register(self.root, round_n=3, gate_id="G6",
                           unit_id=TASK, reviewer="Code Reviewer",
                           report_name="observation-3.md",
                           plugin_home=plugin_home)
        self.assertNotIn("error", replay, replay)
        self.assertEqual("recomputed", replay["path_window"].get("replay"))
        self.assertEqual(2, replay["path_window"]["limit"])
        self.assertEqual("task", replay["path_window"]["line"])
        self.assertEqual(before, record_path.read_bytes())

    def test_m1_02_0_103_3_reader_reads_new_path_window_field(self):
        plugin_infra = os.environ.get("SPG_LEGACY_READER_INFRA", "").strip()
        if not plugin_infra:
            self.skipTest(
                "legacy 0.103.3 reader integration test skipped: "
                "SPG_LEGACY_READER_INFRA is not set")
        if not Path(plugin_infra).is_dir():
            self.skipTest(
                "legacy 0.103.3 reader integration test skipped: "
                "SPG_LEGACY_READER_INFRA is not a directory: {0}".format(
                    plugin_infra))
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        summary = _register(self.root, round_n=0, gate_id="G6",
                            unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        record_path = Path(summary["review_file"])
        record_text = record_path.read_text(encoding="utf-8")
        self.assertIn("- path_window: ", record_text)
        self.assertIn("**审查结论**: **NEEDS_CHANGE**", record_text)
        script = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "infra = Path(sys.argv[1]); root = Path(sys.argv[2])\n"
            "task, rnd, reviewer, report, unit, gate = "
            "sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6], "
            "sys.argv[7], sys.argv[8]\n"
            "sys.path.insert(0, str(infra))\n"
            "import review_record\n"
            "result = review_record.write_review_record("
            "task_id=task, round_n=rnd, result='NEEDS_CHANGE', "
            "report_path=report, reviewer=reviewer, unit_id=unit, "
            "gate_id=gate, root=str(root), require_loop=True)\n"
            "import loop_workflow\n"
            "state = loop_workflow._payload(loop_workflow.runtime_path(root))\n"
            "unit_obj = loop_workflow._unit(state, unit)\n"
            "name, binding, receipt = loop_workflow._review_receipt("
            "root, unit_obj, gate, 'REVIEW-%s-R%d' % (task, rnd))\n"
            "face = review_record.verify_review_trust("
            "root / '.governance' / name, repo_root=str(root))\n"
            "print(json.dumps({'result': result, "
            "'verdict': receipt.get('verdict'), "
            "'trust': face.get('verdict')}, ensure_ascii=False))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script, plugin_infra,
             str(self.root), TASK, "0", "Code Reviewer",
             "observation-0.md", TASK, "G6"],
            cwd=str(self.root), capture_output=True, encoding="utf-8")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload["result"], payload)
        self.assertEqual("NEEDS_CHANGE", payload["verdict"])
        self.assertEqual("CLEAN", payload["trust"])
        self.assertIn("**审查结论**: **NEEDS_CHANGE**",
                      record_path.read_text(encoding="utf-8"))

    def _park_task_line(self, root, task=TASK, date=None):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for n in (1, 2, 3):
            overrides = {"date": date} if date else {}
            result = _append_path(
                root, task=task, n=n, path_switch_type=types[n - 1],
                path_trigger_review="REVIEW-{0}-R{1}".format(task, 3 * n),
                **overrides)
            self.assertFalse(result.get("error"), result)
        return gb.task_line_state(Path(root) / ".governance",
                                  task)["parked_row"]

    def test_m1_03_m01_formal_review_record_and_check30_unpark_boundary(self):
        from checks import review_domain
        loop_workflow.start(self.root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        for round_n in (0, 1, 2, 3):
            _seed_review_event_on(self.gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        _seed_review_event_on(self.gov, TASK, 4, "APPROVED", gate="G6",
                              day="2026-12-25")
        for round_n in (5, 6, 7, 8):
            _seed_review_event_on(self.gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        types = [item["id"] for item in gb.SWITCH_MENU]
        first = _append_path(self.root, n=1, path_switch_type=types[0],
                             path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(first.get("error"), first)
        second = _append_path(self.root, n=2, path_switch_type=types[1],
                              path_trigger_review="REVIEW-{0}-R6".format(TASK))
        self.assertFalse(second.get("error"), second)
        third = _append_path(self.root, n=3, path_switch_type=types[2],
                             path_trigger_review="REVIEW-{0}-R7".format(TASK))
        self.assertFalse(third.get("error"), third)
        self.assertTrue(third["task_line"]["parked"], third)
        new_evd = _add_new_evd(self.root)
        recovery = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R7".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(recovery.get("error"), recovery)
        unpark_id = recovery["row_id"]
        summary = _register(self.root, round_n=9, gate_id="G6",
                            unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("ok", summary["path_window"]["state"],
                         summary["path_window"])
        self.assertEqual(5, summary["path_window"]["nc"],
                         summary["path_window"])
        self.assertEqual(1, summary["path_window"]["switches"],
                         summary["path_window"])
        accepted, rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        self.assertEqual(
            ["REVIEW-{0}-R3".format(TASK)],
            [item["trigger_review"] for item in accepted
             if item.get("kind") == "boundary"])
        self.assertIn(unpark_id, [item["evd_id"] for item in rejected])
        violations, _d, _s = review_domain._review_limit_path_face(
            self.gov, task_ids=[TASK])
        self.assertTrue(
            [item for item in violations
             if unpark_id in item.get("reason", "")],
            violations)

    def test_m1_03_m02_pure_archive_r4_negative_and_r7_positive(self):
        from checks import review_domain
        cases = {"r4-negative": range(5), "r7-positive": range(8)}
        for name, rounds in cases.items():
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                archive = gov / "archive" / "evidence"
                archive.mkdir(parents=True)
                (archive / "v0.1.0~v0.2.0.md").write_text(
                    "| EVD-800 | {0} | 换路径 | 归档边界行 | {1} "
                    "path-switch evidence: trigger_id=cold-ok; "
                    "trigger_review=REVIEW-{0}-R3; switch_type=narrow-step; "
                    "line=record_only; unresolved_findings=still failing | "
                    "- | coordinator | {2} | G6 | 已登记 |\n".format(
                        TASK, BASIS, DAY), encoding="utf-8")
                for round_n in rounds:
                    _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE",
                                       gate="G6")
                violations, _d, _s = review_domain._review_limit_path_face(
                    gov, task_ids=[TASK])
                if name == "r4-negative":
                    self.assertEqual([], violations)
                else:
                    self.assertTrue(
                        [item for item in violations
                         if item.get("task_id") == TASK
                         and ("R7" in item.get("reason", "")
                              or "到限轮" in item.get("reason", ""))],
                        violations)

    def test_m1_03_cross_day_v7d_full_history_and_same_day_both_sides(self):
        from checks import review_domain
        cross = self.root / "cross-full"
        cross.mkdir()
        cross_gov = _prepare_project(cross)
        for round_n in range(8):
            _seed_review_event_on(cross_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-25")
        _seed_review_event_on(cross_gov, TASK, 8, "APPROVED", gate="G6",
                              day="2026-12-26")
        for round_n in range(9, 18):
            _seed_review_event_on(cross_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day="2026-12-27")
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index, round_n in enumerate((3, 7, 12)):
            _append_raw_evidence(
                cross, TASK, "换路径",
                "跨日路径行 {0}。".format(round_n) + GOAL_TEXT,
                BASIS + " path-switch evidence: trigger_id=cross-{0}; "
                        "trigger_review=REVIEW-{0}-R{1}; switch_type={2}; "
                        "line=record_only; unresolved_findings=still failing"
                        .format(TASK, round_n, types[index]))
        violations, _d, _s = review_domain._review_limit_path_face(
            cross_gov, task_ids=[TASK])
        self.assertFalse(
            [item for item in violations
             if "已连续" in item.get("reason", "")],
            violations)
        same = self.root / "same-both"
        same.mkdir()
        same_gov = _prepare_project(same)
        for round_n in range(4):
            _seed_review_event_on(same_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day=DAY)
        _seed_review_event_on(same_gov, TASK, 4, "APPROVED", gate="G6",
                              day=DAY)
        for round_n in range(5, 21):
            _seed_review_event_on(same_gov, TASK, round_n, "NEEDS_CHANGE",
                                  gate="G6", day=DAY)
        for index, round_n in enumerate((3, 8, 12, 16)):
            _append_raw_evidence(
                same, TASK, "换路径",
                "同日路径行 {0}。".format(round_n) + GOAL_TEXT,
                BASIS + " path-switch evidence: trigger_id=same-{0}; "
                        "trigger_review=REVIEW-{0}-R{1}; switch_type={2}; "
                        "line=record_only; unresolved_findings=still failing"
                        .format(TASK, round_n, types[index]))
        state = gb.task_line_state(same_gov, TASK)
        self.assertEqual(0, state["count"], state)
        self.assertIsNone(state["parked_row"], state)
        violations, _d, _s = review_domain._review_limit_path_face(
            same_gov, task_ids=[TASK])
        self.assertTrue(
            [item for item in violations
             if "已连续 3 次换路径" in item.get("reason", "")],
            violations)
        self.assertTrue(
            [item for item in violations
             if "R20" in item.get("reason", "")
             or "到限轮" in item.get("reason", "")],
            violations)

    def test_m1_03_r11_real_order_park_unpark_r12_nc1_no_second_boundary(self):
        from checks import review_domain
        loop_workflow.start(self.root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        types = [item["id"] for item in gb.SWITCH_MENU]
        switch_count = 0
        summaries = {}
        for round_n in range(12):
            summary = _register(self.root, round_n=round_n, gate_id="G2",
                                unit_id=TASK)
            self.assertNotIn("error", summary, summary)
            summaries[round_n] = summary
            guidance = summary.get("next_round_guidance") or ""
            if round_n in (3, 7, 11):
                self.assertIn("the limit is reached", guidance)
                proc = _run_task_guidance(
                    self.root, guidance,
                    review_id="REVIEW-{0}-R{1}".format(TASK, round_n),
                    switch_type=types[switch_count])
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                switched = json.loads(proc.stdout)
                self.assertFalse(switched.get("error"), switched)
                switch_count += 1
                if round_n == 11:
                    self.assertTrue(switched["task_line"]["parked"],
                                    switched)
                else:
                    unit = _runtime_unit(self.root, TASK)
                    if unit.get("runtime_status") == "blocked":
                        resolution = self.root / (
                            "resolution-{0}.md".format(round_n))
                        resolution.write_text("new path evidence\n",
                                              encoding="utf-8")
                        resumed = loop_workflow.resume(
                            self.root, TASK, resolution.name, "coordinator")
                        self.assertEqual("active", resumed["runtime_status"],
                                         resumed)
        self.assertEqual(3, switch_count)
        refused = _register(self.root, round_n=12, record_only=True,
                            gate_id=None)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        no_info = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R11".format(TASK))
        self.assertTrue(no_info.get("error"), no_info)
        new_evd = _add_new_evd(self.root)
        recovery = _append_path(
            self.root, n=4, path_switch_type=types[3],
            path_trigger_review="REVIEW-{0}-R11".format(TASK),
            description="引用新证据 {0} 再登记。".format(new_evd) + GOAL_TEXT)
        self.assertFalse(recovery.get("error"), recovery)
        # Real review-record R12 after the formal unpark.  If the task park
        # left the unit blocked, resume it first (the unpark is the new
        # information); the registration itself still goes through the real
        # entry.
        unit = _runtime_unit(self.root, TASK)
        if unit.get("runtime_status") == "blocked":
            resolution = self.root / "resolution-r12.md"
            resolution.write_text("new evidence " + new_evd + "\n",
                                  encoding="utf-8")
            resumed = loop_workflow.resume(
                self.root, TASK, resolution.name, "coordinator")
            self.assertEqual("active", resumed["runtime_status"], resumed)
        summary = _register(self.root, round_n=12, gate_id="G2",
                            unit_id=TASK)
        self.assertNotIn("error", summary, summary)
        self.assertEqual("ok", summary["path_window"]["state"],
                         summary["path_window"])
        self.assertEqual(1, summary["path_window"]["nc"],
                         summary["path_window"])
        accepted, _rejected = gb.verified_task_line_path_records(
            self.gov, TASK, rows=None, max_rounds=None, before_round=None)
        boundaries = [item for item in accepted
                      if item.get("kind") == "boundary"]
        self.assertEqual(
            ["REVIEW-{0}-R{1}".format(TASK, n) for n in (3, 7, 11)],
            [item["trigger_review"] for item in boundaries])
        unparked = [item for item in accepted
                    if item.get("kind") == "unpark"]
        self.assertEqual(1, len(unparked), accepted)
        violations, _d, _s = review_domain._review_limit_path_face(
            self.gov, task_ids=[TASK])
        self.assertEqual([], violations)

    def test_m1_03_mixed_ledgers_formal_registration_and_check30(self):
        from checks import review_domain
        cases = {"goal-only": "goal", "task-only": "task", "mixed": "both"}
        for name, kind in cases.items():
            with self.subTest(case=name):
                root = self.root / name
                root.mkdir()
                gov = _prepare_project(root)
                loop_workflow.start(root, unit_id=TASK, tier="inner",
                                    gate="G6", goal="Deliver " + TASK,
                                    acceptance="The specified behavior is observed")
                for round_n in range(4):
                    _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE",
                                       gate="G6")
                if kind in ("task", "both"):
                    _append_path(root, n=1,
                                 path_trigger_review="REVIEW-{0}-R3".format(TASK))
                if kind in ("goal", "both"):
                    _append_path(
                        root, n=2, path_switch_type="probe-prototype",
                        path_trigger_review="REVIEW-{0}-R3".format(TASK),
                        path_line="goal=goal-x")
                summary = _register(root, round_n=4, gate_id="G6",
                                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                expected_nc = 5 if kind == "goal" else 1
                self.assertEqual(expected_nc, summary["path_window"]["nc"],
                                 (name, summary["path_window"]))
                violations, _d, _s = review_domain._review_limit_path_face(
                    gov, task_ids=[TASK])
                self.assertEqual([], violations, (name, violations))

    def test_n1_01_multi_task_status_reads_include_parked_extra_handoff(self):
        import governance_readers
        import task_line_events as tle
        loop_workflow.start(self.root, unit_id=TASK + "-a", task=TASK,
                            tier="setup", gate="G2", goal="Unit A",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id=TASK + "-b", task=TASK,
                            tier="setup", gate="G2", goal="Unit B",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id="FIX-992-a", task="FIX-992",
                            tier="setup", gate="G2", goal="Unit C",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(self.root, unit_id="FIX-993-a", task="FIX-993",
                            tier="setup", gate="G2", goal="Unit D",
                            acceptance="The specified behavior is observed")
        self._park_task_line(self.root, task="FIX-993")
        calls = []
        original = tle.task_line_rows

        def spy(governance_dir, task_id):
            calls.append(task_id)
            return original(governance_dir, task_id)

        with mock.patch.object(tle, "task_line_rows", side_effect=spy):
            status = governance_readers.loop_state(self.root)
        self.assertEqual(4, len(status["units"]))
        counts = {task: calls.count(task) for task in set(calls)}
        self.assertEqual({TASK: 1, "FIX-992": 1, "FIX-993": 1}, counts)
        parked = next(item for item in status["units"]
                      if item["flow_unit_id"] == "FIX-993-a")
        self.assertEqual("parked", parked["review_line"]["task"]["state"])

    def test_n1_01_real_parked_unit_keeps_real_gaps_recovery_and_lock(self):
        import hashlib
        import governance_readers
        contract = {
            "schema_version": 1, "goal_id": "goal-prod",
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"c1": "The first criterion is observed",
                         "c2": "The second criterion is observed"},
        }
        contract_path = self.gov / "delivery-contract.json"
        contract_bytes = json.dumps(contract).encode("utf-8")
        contract_path.write_bytes(contract_bytes)
        (self.root / "dist.txt").write_text("candidate", encoding="utf-8")
        (self.root / "evidence-c1.txt").write_text(
            "c1 failed observation\n", encoding="utf-8")
        (self.root / "evidence-c2.txt").write_text(
            "c2 passed observation\n", encoding="utf-8")
        receipt = {
            "schema_version": 1,
            "contract_sha256": hashlib.sha256(contract_bytes).hexdigest(),
            "artifact_sha256": hashlib.sha256(
                (self.root / "dist.txt").read_bytes()).hexdigest(),
            "entrypoint": "/", "verifier": "independent-qa",
            "results": {
                "c1": {
                    "status": "FAIL", "evidence": "evidence-c1.txt",
                    "evidence_sha256": hashlib.sha256(
                        (self.root / "evidence-c1.txt").read_bytes()).hexdigest(),
                },
                "c2": {
                    "status": "PASS", "evidence": "evidence-c2.txt",
                    "evidence_sha256": hashlib.sha256(
                        (self.root / "evidence-c2.txt").read_bytes()).hexdigest(),
                },
            },
        }
        (self.gov / "delivery-receipt.json").write_text(
            json.dumps(receipt), encoding="utf-8")
        loop_workflow.start(self.root, unit_id=TASK, task=TASK,
                            tier="middle", gate="G9",
                            goal="Deliver product",
                            acceptance="The product meets criteria",
                            product_goal="goal-prod")
        (self.gov / "agent-locks.json").write_text(json.dumps({
            "active_tasks": {"OTHER-1": {
                "spawned_at": "2026-12-27T00:00:00Z",
                "coordinator_session": "x", "target_files": []}},
            "file_locks": {},
        }), encoding="utf-8")
        self._park_task_line(self.root)
        status = governance_readers.loop_state(self.root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertEqual({"c1": "FAIL"}, unit.get("criterion_gaps"), unit)
        note = unit.get("next_action_note") or ""
        self.assertIn("Recheck c1", note, unit)
        self.assertIn("agent-locks-acquire", note, unit)
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertNotIn("Rework the recorded finding", unit["next_action"])

    def test_m1_04_alias_full_r0_r11_real_registrations_three_limits(self):
        loop_workflow.start(self.root, unit_id="FIX-690.c3m",
                            task="FIX-690", tier="setup", gate="G2",
                            goal="Alias unit",
                            acceptance="The specified behavior is observed")
        types = [item["id"] for item in gb.SWITCH_MENU]
        summaries = {}
        guidance_rounds = []
        switches = 0
        for round_n in range(12):
            summary = _register(
                self.root, task_id="FIX-690.c3m", round_n=round_n,
                gate_id="G2", unit_id="FIX-690.c3m",
                reviewer="Requirement Reviewer")
            self.assertNotIn("error", summary, summary)
            self.assertEqual("REVIEW-FIX-690-R{0}".format(round_n),
                             summary["review_id"])
            summaries[round_n] = summary
            guidance = summary.get("next_round_guidance") or ""
            if "the limit is reached" in guidance:
                guidance_rounds.append(round_n)
            if round_n in (3, 7, 11):
                self.assertIn("the limit is reached", guidance)
                proc = _run_task_guidance(
                    self.root, guidance, task="FIX-690",
                    review_id=summary["review_id"],
                    switch_type=types[switches])
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                switched = json.loads(proc.stdout)
                self.assertFalse(switched.get("error"), switched)
                switches += 1
                if round_n == 11:
                    self.assertTrue(switched["task_line"]["parked"],
                                    switched)
                elif round_n in (3, 7):
                    unit = _runtime_unit(self.root, "FIX-690.c3m")
                    if unit.get("runtime_status") == "blocked":
                        resolution = self.root / (
                            "resolution-{0}.md".format(round_n))
                        resolution.write_text("new path evidence\n",
                                              encoding="utf-8")
                        resumed = loop_workflow.resume(
                            self.root, "FIX-690.c3m", resolution.name,
                            "coordinator")
                        self.assertEqual("active", resumed["runtime_status"],
                                         resumed)
        self.assertEqual([3, 7, 11], guidance_rounds)
        self.assertEqual(1, summaries[4]["path_window"]["nc"])
        self.assertEqual(1, summaries[8]["path_window"]["nc"])
        self.assertEqual("task", summaries[4]["path_window"]["line"])
        self.assertEqual("task", summaries[8]["path_window"]["line"])
        ledger = self.gov / "authority-ledger" / "events.jsonl"
        evidence = self.gov / "evidence-log.md"
        ledger_before = ledger.read_bytes()
        evidence_before = evidence.read_bytes()
        review_files_before = sorted(p.name for p in self.gov.glob(
            "review-FIX-690*R12*.md"))
        for index, request_task in enumerate(("FIX-690", "FIX-690.c3m")):
            refused = _register(
                self.root, task_id=request_task, round_n=12,
                record_only=True, gate_id=None, unit_id="FIX-690.c3m",
                reviewer="Requirement Reviewer",
                report_name="observation-12-{0}.md".format(index))
            self.assertTrue(refused.get("error"), refused)
            self.assertEqual("line_parked",
                             (refused.get("details") or {}).get("cause_key"),
                             refused)
        self.assertEqual(ledger_before, ledger.read_bytes())
        self.assertEqual(evidence_before, evidence.read_bytes())
        self.assertEqual(
            review_files_before,
            sorted(p.name for p in self.gov.glob("review-FIX-690*R12*.md")))

    def _views(self, root, unit_id=TASK):
        import governance_readers
        from governance_views import (build_delivery_trust_snapshot,
                                      render_delivery_trust_snapshot)
        view = governance_readers.loop_state(root)
        unit = next(item for item in view["units"]
                    if item["flow_unit_id"] == unit_id)
        snapshot = build_delivery_trust_snapshot(root, unit_id)
        text = render_delivery_trust_snapshot(snapshot)
        return unit, snapshot, text

    def test_m1_04_status_full_projections_active_fuse_dependency_child(self):
        # Active parked task line with a task-lock note.
        loop_workflow.start(self.root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Active parked",
                            acceptance="The specified behavior is observed")
        (self.gov / "agent-locks.json").write_text(json.dumps({
            "active_tasks": {"OTHER-1": {
                "spawned_at": "2026-12-27T00:00:00Z",
                "coordinator_session": "x", "target_files": []}},
            "file_locks": {},
        }), encoding="utf-8")
        self._park_task_line(self.root)
        unit, snapshot, text = self._views(self.root)
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("new information", unit["next_action"][:100].lower())
        self.assertIn("parked", snapshot["Next action"][:100].lower())
        self.assertIn("parked", text.lower())
        self.assertIn("agent-locks-acquire", unit.get("next_action_note") or "")
        # Fuse-blocked parked unit with a preserved historical gate reason.
        fuse_root = self.root / "fuse"
        fuse_root.mkdir()
        fuse_gov = _prepare_project(fuse_root)
        loop_workflow.start(fuse_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Fuse",
                            acceptance="The specified behavior is observed")
        for round_n in range(4):
            summary = _register(fuse_root, round_n=round_n, gate_id="G2",
                                unit_id=TASK)
            self.assertNotIn("error", summary, summary)
        self._park_task_line(fuse_root)
        runtime = fuse_gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        target = next(u for u in data["flow_units"]
                      if u["flow_unit_id"] == TASK)
        target["gate_history"][0]["reason"] = (
            "rework at R0; then run loop resume (historical)")
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        runtime_before = runtime.read_bytes()
        unit, snapshot, text = self._views(fuse_root)
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("新信息登记成功之后", unit["next_action"])
        self.assertIn("loop resume", unit["next_action"])
        self.assertNotIn("Rework the recorded finding", unit["next_action"])
        self.assertIn("parked", snapshot["Next action"][:100].lower())
        self.assertIn("parked", text.lower())
        self.assertIn("loop resume", text)
        self.assertEqual(runtime_before, runtime.read_bytes())
        self.assertEqual("rework at R0; then run loop resume (historical)",
                         target["gate_history"][0]["reason"])
        # External dependency.
        dep_root = self.root / "dep"
        dep_root.mkdir()
        _prepare_project(dep_root)
        loop_workflow.start(dep_root, unit_id="FIX-991-dep",
                            task="FIX-991-dep", tier="setup", gate="G2",
                            goal="Dependency",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(dep_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Dependent",
                            acceptance="The specified behavior is observed",
                            dependencies=("FIX-991-dep",))
        self._park_task_line(dep_root)
        unit, snapshot, text = self._views(dep_root)
        self.assertIn("Resume after verifying dependencies",
                      unit["next_action"])
        self.assertIn("FIX-991-dep", unit["next_action"])
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("FIX-991-dep", snapshot["Next action"])
        self.assertIn("Resume after verifying dependencies", text)
        # Blocking child.
        child_root = self.root / "child"
        child_root.mkdir()
        _prepare_project(child_root)
        loop_workflow.start(child_root, unit_id=TASK, task=TASK,
                            tier="inner", gate="G6", goal="Parent",
                            acceptance="The specified behavior is observed")
        loop_workflow.start(child_root, unit_id="FIX-991-child", task=TASK,
                            tier="inner", gate="G6", parent=TASK,
                            goal="Child",
                            acceptance="The specified behavior is observed")
        self._park_task_line(child_root)
        unit, snapshot, text = self._views(child_root)
        self.assertIn("Wait for child work before G6", unit["next_action"])
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("Wait for child work before G6",
                      snapshot["Next action"])
        self.assertIn("Wait for child work before G6", text)

    def test_m1_04_status_full_projections_terminal_issue_and_bridge(self):
        # Completed unit.
        completed = self.root / "completed"
        completed.mkdir()
        _prepare_project(completed)
        loop_workflow.start(completed, unit_id=TASK, task=TASK,
                            tier="inner", gate="G6", goal="Completed",
                            acceptance="The specified behavior is observed")
        approved = _register(completed, round_n=0, result="APPROVED",
                             gate_id="G6", unit_id=TASK,
                             reviewer="Code Reviewer")
        self.assertNotIn("error", approved, approved)
        self._park_task_line(completed, date=_utc_tomorrow())
        unit, snapshot, text = self._views(completed)
        self.assertEqual("completed", unit["runtime_status"])
        self.assertIn("complete", unit["next_action"].lower())
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        self.assertIn("complete", snapshot["Next action"].lower())
        self.assertIn("complete", text.lower())
        # Withdrawn unit.
        withdrawn = self.root / "withdrawn"
        withdrawn.mkdir()
        _prepare_project(withdrawn)
        loop_workflow.start(withdrawn, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Withdrawn",
                            acceptance="The specified behavior is observed")
        self._park_task_line(withdrawn)
        runtime = loop_workflow.runtime_path(withdrawn)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        unit_state = data["flow_units"][0]
        unit_state["runtime_status"] = "withdrawn"
        unit_state["loop_state"]["active_loop"] = False
        unit_state["gate_state"]["status"] = "withdrawn"
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        unit, snapshot, text = self._views(withdrawn)
        self.assertEqual("withdrawn", unit["runtime_status"])
        self.assertIn("Withdrawn", unit["next_action"])
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        self.assertIn("Withdrawn", snapshot["Next action"])
        self.assertIn("Withdrawn", text)
        # Evidence issue keeps priority; compact snapshot refuses invalid state.
        issue_root = self.root / "issue"
        issue_root.mkdir()
        _prepare_project(issue_root)
        loop_workflow.start(issue_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Issue",
                            acceptance="The specified behavior is observed")
        self._park_task_line(issue_root)
        runtime = loop_workflow.runtime_path(issue_root)
        data = json.loads(runtime.read_text(encoding="utf-8"))
        unit_state = data["flow_units"][0]
        unit_state["gate_state"]["status"] = "failed"
        unit_state["gate_state"]["last_result"] = "NEEDS_CHANGE"
        unit_state["loop_state"]["last_gate_result"] = "NEEDS_CHANGE"
        unit_state["gate_state"]["evidence_refs"] = [
            "review-FIX-991-R0.md"]
        unit_state["gate_history"] = [{
            "gate": "G2", "tier": "setup", "iteration": 0,
            "result": "NEEDS_CHANGE",
            "evidence_ref": "review-FIX-991-R0.md",
            "actor": "Requirement Reviewer", "cas_version": 0,
            "decision": "iterate"}]
        runtime.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
        import governance_readers
        from governance_views import build_delivery_trust_snapshot
        view = governance_readers.loop_state(issue_root)
        self.assertEqual("invalid", view["state"])
        unit = next(item for item in view["units"]
                    if item["flow_unit_id"] == TASK)
        self.assertIn("restore or verify", unit["next_action"])
        self.assertNotIn("parked", unit["next_action"][:100].lower())
        with self.assertRaises(ValueError) as raised:
            build_delivery_trust_snapshot(issue_root, TASK)
        self.assertIn("evidence", str(raised.exception).lower())
        # Task park, then enable the bridge (off -> on) and separately bind a
        # goal artifact after the park: both remain parked.
        bridge_root = self.root / "bridge"
        bridge_root.mkdir()
        bridge_gov = _prepare_project(bridge_root)
        loop_workflow.start(bridge_root, unit_id=TASK, task=TASK,
                            tier="setup", gate="G2", goal="Bridge",
                            acceptance="The specified behavior is observed")
        self._park_task_line(bridge_root)
        with mock.patch.dict(os.environ, {"GOVERNANCE_GOAL_BRIDGE": "off"}):
            unit, snapshot, text = self._views(bridge_root)
            self.assertIn("parked", unit["next_action"][:100].lower())
        unit, snapshot, text = self._views(bridge_root)
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("parked", snapshot["Next action"][:100].lower())
        bound_goal = self._bound_goal(bridge_root, task_ref=TASK)
        self.assertTrue(bound_goal.is_file())
        unit, snapshot, text = self._views(bridge_root)
        self.assertEqual("parked", unit["review_line"]["task"]["state"])
        self.assertIn("parked", unit["next_action"][:100].lower())
        self.assertIn("parked", snapshot["Next action"][:100].lower())


class Round2ReworkTests(Fix717TestCase):
    """Review round 2 rework: M2-01..M2-03 and N2-01/N2-02."""

    def _bound_goal(self, root, goal_id="goal-fix717", *, task_ref=None):
        from delivery_acceptance import CONTRACT
        root = Path(root)
        gov = root / ".governance"
        contract = {
            "schema_version": 1, "goal_id": goal_id,
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (root / CONTRACT).write_text(json.dumps(contract), encoding="utf-8")
        (root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(goal_id, intent="Keep the goal moving.",
                               governance_dir=gov)
        self.assertNotIn("error", bound, bound)
        runtime = gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        if len(data["flow_units"]) == 1:
            data["flow_units"].append({
                "flow_unit_id": goal_id + "-child",
                "parent_unit_id": goal_id,
                "task_id": goal_id, "runtime_status": "active",
                "gate_history": [],
                "gate_state": {"gate_id": "G9", "status": "pending",
                               "last_result": None},
                "loop_state": {"last_gate_result": None},
            })
            runtime.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
        if task_ref:
            recorded = gb.record_execution(
                goal_id, rounds=1, tokens=1, seconds=1,
                task_ref=task_ref, governance_dir=gov)
            self.assertNotIn("error", recorded, recorded)
        return gov / "goal-bridge" / (goal_id + ".json")

    def _add_tree_stop_pending(self, artifact):
        artifact["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "PENDING",
            "dimensions": ["tokens"],
            "observation": {"sessions": 1, "open_steps": 0,
                            "missing_sessions": 0, "missing_usage": 0,
                            "flush_failures": 0},
        }
        artifact["native_dsh"] = {"session_id": "unit-session",
                                  "revision": 1, "profile_sha256": "0" * 64}

    def _goal_with_marker(self, root, marker, *, state="RUNNING", rounds=4):
        loop_workflow.start(root, unit_id=TASK, tier="setup", gate="G2",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        _write_goal_artifact(root, state=state, path_state={
            "line_pending": {TASK + ":G2": marker}})
        for round_n in range(rounds):
            _seed_review_event(Path(root) / ".governance", TASK, round_n,
                               "NEEDS_CHANGE", gate="G2")
        return Path(root) / ".governance"

    def test_m2_01_bad_current_marker_no_command_status_text_and_guidance(self):
        bad_ids = ("-bad-trigger", " real-token ", {"nested": "bad"})
        for index, bad_id in enumerate(bad_ids):
            with self.subTest(bad_id=repr(bad_id)):
                marker = {
                    "trigger_id": bad_id,
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}
                root = self.root / "bad-marker-{0}".format(index)
                root.mkdir()
                _prepare_project(root)
                self._goal_with_marker(root, marker)
                text = _status_text(root)
                self.assertNotIn("line_pending_command=", text)
                self.assertNotIn("--action path-switch", text)
                self.assertIn("line_pending_verify=", text)
                status = json.loads(_run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", "goal-fix717").stdout)
                line = status["path_switch"]["lines"][TASK + ":G2"]
                self.assertEqual("invalid", line.get("marker_state"), line)
                self.assertFalse(line.get("executable"), line)
                self.assertIsNone(line.get("command_kind"), line)
                self.assertIsNone(line.get("trigger_id"), line)
                # Real formal registration's returned guidance is also only a
                # verification path, never a command.  Seed R0-R2 only so the
                # real R3 registration is the canonical limit round and the
                # same-round bad marker is not refreshed.
                guide_root = self.root / "bad-marker-guide-{0}".format(index)
                guide_root.mkdir()
                _prepare_project(guide_root)
                self._goal_with_marker(guide_root, marker, rounds=3)
                summary = _register(guide_root, round_n=3, gate_id="G2",
                                    unit_id=TASK,
                                    reviewer="Requirement Reviewer")
                self.assertNotIn("error", summary, summary)
                guidance = summary.get("next_round_guidance") or ""
                self.assertIn("cannot be verified", guidance)
                self.assertNotIn("goal-bridge --action path-switch", guidance)
                self.assertNotIn("evidence-append --type 换路径", guidance)
                self.assertNotIn("register the path switch now",
                                 guidance.lower())

    def test_m2_01_pending_marker_four_states_are_distinct(self):
        cases = [
            ("none", None, "none", "goal_line_pending", None),
            ("stale", {"trigger_id": "stale-token",
                       "trigger_review": "REVIEW-{0}-R2".format(TASK)},
             "stale", "goal_line_pending", None),
            ("valid", {"trigger_id": "line-token",
                       "trigger_review": "REVIEW-{0}-R3".format(TASK)},
             "valid", "goal_line_pending", "line-token"),
            ("invalid", {"trigger_id": " real-token ",
                         "trigger_review": "REVIEW-{0}-R3".format(TASK)},
             "invalid", None, None),
        ]
        for index, (name, marker, marker_state, kind, token) in enumerate(cases):
            with self.subTest(case=name):
                root = self.root / "state-{0}".format(index)
                root.mkdir()
                _prepare_project(root)
                loop_workflow.start(
                    root, unit_id=TASK, tier="setup", gate="G2",
                    goal="Deliver " + TASK,
                    acceptance="The specified behavior is observed")
                path_state = {}
                if marker is not None:
                    path_state["line_pending"] = {TASK + ":G2": marker}
                _write_goal_artifact(root, path_state=path_state)
                for round_n in range(4):
                    _seed_review_event(
                        Path(root) / ".governance", TASK, round_n,
                        "NEEDS_CHANGE", gate="G2")
                status = json.loads(_run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", "goal-fix717").stdout)
                line = status["path_switch"]["lines"][TASK + ":G2"]
                self.assertEqual(marker_state, line.get("marker_state"), line)
                self.assertEqual(kind, line.get("command_kind"), line)
                self.assertEqual(token, line.get("trigger_id"), line)

    def test_m2_01_whole_goal_and_parked_handoff_whitespace_no_command(self):
        cases = ("whole-pending", "whole-parked", "line-parked")
        for case in cases:
            with self.subTest(case=case):
                root = self.root / case
                root.mkdir()
                _prepare_project(root)
                if case in ("whole-pending", "whole-parked"):
                    self._bound_goal(root)
                    path = (Path(root) / ".governance" / "goal-bridge" /
                            "goal-fix717.json")
                    artifact = json.loads(path.read_text(encoding="utf-8"))
                    artifact.setdefault("path_state", _default_path_state())
                    if case == "whole-pending":
                        artifact["path_state"]["switch_pending"] = True
                        artifact["path_state"]["pending_switch"] = {
                            "trigger_id": " real-token "}
                    else:
                        artifact["state"] = "PARKED"
                        artifact["path_state"]["parked"] = True
                        artifact["path_state"]["handoff"] = {
                            "trigger_id": " park-token "}
                    path.write_text(json.dumps(artifact), encoding="utf-8")
                    text = _status_text(root)
                    self.assertNotIn("path_switch_command=", text)
                    self.assertNotIn("--action path-switch", text)
                    self.assertIn("path_switch_verify=", text)
                    status = json.loads(_run_cli(
                        root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717").stdout)
                    whole = status["path_switch"]["whole"]
                    self.assertFalse(whole.get("executable"), whole)
                    self.assertIsNone(whole.get("command_kind"), whole)
                    self.assertIsNone(whole.get("trigger_id"), whole)
                    self.assertTrue(whole.get("verify_reason"), whole)
                    refused = gb.record_execution(
                        "goal-fix717", rounds=3, tokens=1_500_000,
                        seconds=21, governance_dir=Path(root) / ".governance")
                    self.assertTrue(refused.get("error"), refused)
                    self.assertFalse(refused.get("command"), refused)
                    self.assertNotIn("--action path-switch",
                                     refused.get("detail") or "")
                    self.assertNotIn("real-token",
                                     refused.get("detail") or "")
                    self.assertNotIn("park-token",
                                     refused.get("detail") or "")
                else:
                    for round_n in range(4):
                        _seed_review_event(Path(root) / ".governance", TASK,
                                           round_n, "NEEDS_CHANGE", gate="G2")
                    _write_goal_artifact(root, path_state={
                        "line_parked": {TASK + ":G2": {
                            "trigger_id": " park-token ",
                            "parked_at": "2026-12-27T00:00:00",
                            "handoff": {
                                "trigger_id": " park-token ",
                                "trigger_review":
                                    "REVIEW-{0}-R3".format(TASK)}}}})
                    text = _status_text(root)
                    self.assertNotIn("line_parked_command=", text)
                    self.assertNotIn("--action path-switch", text)
                    self.assertIn("line_parked_verify=", text)
                    self.assertNotIn("park-token", text)
                    status = json.loads(_run_cli(
                        root, "goal-bridge", "--action", "status",
                        "--goal", "goal-fix717").stdout)
                    line = status["path_switch"]["lines"][TASK + ":G2"]
                    self.assertIsNone(line.get("command_kind"), line)
                    self.assertTrue(line.get("verify_reason"), line)
                    refused = review_record.line_parked_guard(
                        TASK, "G2", 4,
                        governance_dir=Path(root) / ".governance")
                    self.assertIsNotNone(refused)
                    self.assertNotIn("--action path-switch",
                                     refused.get("error") or "")
                    self.assertNotIn("park-token",
                                     refused.get("error") or "")

    def _tree_limit_project(self, root, *, marker=None, result="NEEDS_CHANGE"):
        _prepare_project(root)
        if result == "BLOCKED":
            loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                                goal="Deliver " + TASK,
                                acceptance="The specified behavior is observed")
            self._bound_goal(root, task_ref=TASK)
            artifact_path = (Path(root) / ".governance" / "goal-bridge" /
                             "goal-fix717.json")
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            self._add_tree_stop_pending(artifact)
            if marker:
                artifact["path_state"]["line_pending"] = {
                    TASK + ":G6": marker}
            artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
            return artifact_path
        loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        self._bound_goal(root, task_ref=TASK)
        for round_n in range(3):
            summary = _register(root, round_n=round_n, gate_id="G6",
                                unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
        artifact_path = (Path(root) / ".governance" / "goal-bridge" /
                         "goal-fix717.json")
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        self._add_tree_stop_pending(artifact)
        if marker:
            artifact["path_state"]["line_pending"] = {TASK + ":G6": marker}
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        return artifact_path

    def _settle_tree(self, artifact_path):
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        stop = artifact["tree_stop"]
        stop["status"] = "SETTLED"
        observation = {key: 0 for key in stop["observation"]}
        observation["sessions"] = 1
        stop["observation"] = observation
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")

    def test_m2_02_tree_tail_pending_limit_guidance_all_sources_and_blocked(self):
        valid_marker = {
            "trigger_id": "line-token",
            "trigger_review": "REVIEW-{0}-R3".format(TASK)}
        sources = [
            ("pending", None, None, "NEEDS_CHANGE", 3),
            ("already-pending", valid_marker, None, "NEEDS_CHANGE", 3),
            ("hook-failure-marker", valid_marker, "disclosed",
             "NEEDS_CHANGE", 3),
            ("no-marker", None, "not_triggered", "NEEDS_CHANGE", 3),
            ("blocked-pending", None, None, "BLOCKED", 0),
        ]
        for name, marker, hook_result, result, round_n in sources:
            with self.subTest(source=name):
                root = self.root / name
                root.mkdir()
                artifact_path = self._tree_limit_project(
                    root, marker=marker, result=result)
                patch = None
                if hook_result is not None:
                    patch = mock.patch(
                        "goal_bridge.note_review_segment_limit",
                        return_value={"result": hook_result,
                                      "error": "fixture hook failure"})
                    patch.start()
                try:
                    summary = _register(root, round_n=round_n, gate_id="G6",
                                        unit_id=TASK,
                                        reviewer="Code Reviewer",
                                        result=result)
                finally:
                    if patch is not None:
                        patch.stop()
                self.assertNotIn("error", summary, summary)
                guidance = summary.get("next_round_guidance") or ""
                self.assertIn("tree", guidance.lower())
                self.assertIn("PENDING", guidance)
                self.assertNotIn("goal-bridge --action path-switch", guidance)
                self.assertNotIn("evidence-append --type 换路径", guidance)
                self.assertNotIn("register the path switch now",
                                 guidance.lower())
                if result == "BLOCKED":
                    self.assertIn("BLOCKED", guidance)
                # The formal registration itself still committed its ledger
                # and record faces.
                self.assertTrue((Path(root) / ".governance" /
                                 "review-FIX-991-R{0}.md".format(round_n)).is_file())
                self.assertTrue((summary.get("ledger") or {}).get(
                    "transaction_id"), summary)
                evidence = (Path(root) / ".governance" /
                            "evidence-log.md").read_text(encoding="utf-8")
                self.assertIn("REVIEW-FIX-991-R{0}".format(round_n), evidence)
                # After the tree tail is settled, the same real status/guidance
                # command works through the real bridge entry.
                self._settle_tree(artifact_path)
                text = _status_text(root)
                command = _line_value(
                    text, "line_pending_command={0}:G6=".format(TASK))
                self.assertTrue(command, text)
                proc = _run_cli(root, *_goal_command_argv(
                    command, path_id="tree-path-" + name,
                    idea="Settle the tree tail and switch"))
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertNotIn("error", payload, payload)
                self.assertEqual(1, payload["line_switch_index"])

    def test_m2_03_duplicate_path_window_field_rejected_same_and_different(self):
        for kind in ("same", "different"):
            with self.subTest(kind=kind):
                root = self.root / ("duplicate-" + kind)
                root.mkdir()
                _prepare_project(root)
                loop_workflow.start(root, unit_id=TASK, tier="inner",
                                    gate="G6", goal="Deliver " + TASK,
                                    acceptance="The specified behavior is observed")
                summary = _register(root, round_n=0, gate_id="G6",
                                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                record_path = Path(summary["review_file"])
                lines = record_path.read_text(encoding="utf-8").splitlines()
                index = next(i for i, line in enumerate(lines)
                             if line.startswith("- path_window: "))
                original_line = lines[index]
                if kind == "same":
                    lines.insert(index + 1, original_line)
                else:
                    face = json.loads(original_line[len("- path_window: "):])
                    face["nc"] = 99
                    lines.insert(index + 1, "- path_window: " + json.dumps(
                        face, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":")))
                record_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                record_before = record_path.read_bytes()
                gov = Path(root) / ".governance"
                ledger_path = gov / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                self.assertTrue(replay.get("error"), replay)
                self.assertEqual("loop_gate_pending", replay.get("code"),
                                 replay)
                self.assertIn("duplicate review receipt field path_window",
                              replay.get("error") or "")
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
                from checks.loop_receipts import checked_review_ledger
                unit = _runtime_unit(root, TASK)
                with self.assertRaisesRegex(
                        ValueError, "duplicate review receipt field path_window"):
                    loop_workflow._review_receipt(
                        root, unit, "G6", "REVIEW-{0}-R0".format(TASK),
                        ledger=checked_review_ledger(root))
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())

    def _tamper_path_window(self, record_path, case):
        lines = record_path.read_text(encoding="utf-8").splitlines()
        index = next(i for i, line in enumerate(lines)
                     if line.startswith("- path_window: "))
        line = lines[index]
        if case == "numeric":
            face = json.loads(line[len("- path_window: "):])
            face["nc"] = 99
            lines[index] = "- path_window: " + json.dumps(
                face, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"))
        elif case == "empty-object":
            lines[index] = "- path_window: {}"
        elif case == "broken-json":
            lines[index] = "- path_window: {not json"
        elif case == "deleted":
            lines.pop(index)
        elif case == "duplicate":
            lines.insert(index + 1, line)
        else:
            raise AssertionError(case)
        record_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _n2_project(self, root):
        _prepare_project(root)
        loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        summary = _register(root, round_n=0, gate_id="G6", unit_id=TASK,
                            reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        return summary

    def test_n2_01_five_tamper_cases_replay_trust_gate_next_and_check30(self):
        from checks import review_domain
        baseline_gate_root = self.root / "gate-baseline"
        baseline_gate_root.mkdir()
        baseline_summary = self._n2_project(baseline_gate_root)
        baseline_gate = loop_workflow.gate_review(
            baseline_gate_root, TASK, "G6",
            "REVIEW-{0}-R0".format(TASK))
        baseline_decision = baseline_gate.get("decision")
        cases = ("numeric", "empty-object", "broken-json", "deleted", "duplicate")
        for case in cases:
            with self.subTest(case=case):
                root = self.root / ("n2-" + case)
                root.mkdir()
                summary = self._n2_project(root)
                record_path = Path(summary["review_file"])
                gov = Path(root) / ".governance"
                baseline_violations = review_domain._review_limit_path_face(
                    gov, task_ids=[TASK])[0]
                self._tamper_path_window(record_path, case)
                tampered_violations = review_domain._review_limit_path_face(
                    gov, task_ids=[TASK])[0]
                self.assertEqual(baseline_violations, tampered_violations)
                record_before = record_path.read_bytes()
                ledger_path = gov / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                if case == "duplicate":
                    self.assertTrue(replay.get("error"), replay)
                    self.assertIn("duplicate review receipt field path_window",
                                  replay.get("error") or "")
                else:
                    self.assertNotIn("error", replay, replay)
                    window = replay["path_window"]
                    if case == "numeric":
                        # FIX-720 (P11 adaptation of the DEC-656 baseline):
                        # the ledger anchor now detects a shape-valid altered
                        # value; replay discloses it instead of returning 99.
                        self.assertEqual("stored_mismatch",
                                         window.get("replay"), window)
                        self.assertTrue(window.get("replay_reason"), window)
                        self.assertEqual(1, window.get("nc"), window)
                    elif case in ("empty-object", "broken-json"):
                        self.assertEqual("stored_invalid",
                                         window.get("replay"), window)
                        self.assertTrue(window.get("replay_reason"), window)
                        self.assertEqual("ok", window.get("state"), window)
                        self.assertEqual(1, window.get("nc"), window)
                    else:
                        # FIX-720: an anchored deleted line is a mismatch;
                        # legacy no-anchor receipts keep DEC-656 recomputed.
                        self.assertEqual("stored_mismatch",
                                         window.get("replay"), window)
                        self.assertTrue(window.get("replay_reason"), window)
                        self.assertEqual(1, window.get("nc"), window)
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
                trust = review_record.verify_review_trust(
                    record_path, repo_root=root)
                self.assertEqual("CONFLICT", trust.get("verdict"), trust)
                self.assertTrue(any(
                    item.get("check") == "path_window_anchor"
                    and item.get("state") == "mismatch"
                    for item in trust.get("checks", [])), trust)
                # Next registration's window comes from the ledger, not from
                # the tampered display field (nc must be 2, never 100).
                next_summary = _register(root, round_n=1, gate_id="G6",
                                         unit_id=TASK,
                                         reviewer="Code Reviewer")
                self.assertNotIn("error", next_summary, next_summary)
                self.assertEqual(2, next_summary["path_window"]["nc"],
                                 next_summary["path_window"])
                self.assertEqual(3, next_summary["path_window"]["limit"],
                                 next_summary["path_window"])
                # Gate consumption in a separate identical project.
                gate_root = self.root / ("n2-gate-" + case)
                gate_root.mkdir()
                gate_summary = self._n2_project(gate_root)
                gate_record = Path(gate_summary["review_file"])
                self._tamper_path_window(gate_record, case)
                if case == "duplicate":
                    history_before = list(
                        _runtime_unit(gate_root, TASK).get("gate_history") or [])
                    with self.assertRaisesRegex(
                            ValueError, "duplicate review receipt field path_window"):
                        loop_workflow.gate_review(
                            gate_root, TASK, "G6",
                            "REVIEW-{0}-R0".format(TASK))
                    self.assertEqual(
                        history_before,
                        _runtime_unit(gate_root, TASK).get("gate_history"))
                else:
                    consumed = loop_workflow.gate_review(
                        gate_root, TASK, "G6",
                        "REVIEW-{0}-R0".format(TASK))
                    self.assertTrue(consumed.get("wired"), consumed)
                    self.assertEqual(baseline_decision,
                                     consumed.get("decision"), consumed)

    def test_n2_01_authorization_windows_ignore_stored_path_window(self):
        from checks import review_domain
        root = self.root / "register-window-guard"
        root.mkdir()
        summary = self._n2_project(root)
        record_path = Path(summary["review_file"])
        self._tamper_path_window(record_path, "numeric")
        next_summary = _register(root, round_n=1, gate_id="G6", unit_id=TASK,
                                 reviewer="Code Reviewer")
        self.assertNotIn("error", next_summary, next_summary)
        self.assertEqual(2, next_summary["path_window"]["nc"],
                         next_summary["path_window"])
        check_root = self.root / "check30-window-guard"
        check_root.mkdir()
        check_gov = _prepare_project(check_root)
        for round_n in range(8):
            _seed_review_event(check_gov, TASK, round_n, "NEEDS_CHANGE",
                               gate="G6")
        first = _append_path(
            check_root, n=1, path_trigger_review="REVIEW-{0}-R3".format(TASK))
        self.assertFalse(first.get("error"), first)
        record_path = check_gov / "review-{0}-R7.md".format(TASK)
        record_path.write_text(review_record._review_file_text(
            TASK, 7, "NEEDS_CHANGE", "Code Reviewer",
            "observation-7.md", DAY, "pending",
            path_window={"line": "task", "state": "ok", "nc": 0,
                         "limit": 3, "switches": 0}), encoding="utf-8")
        violations = review_domain._review_limit_path_face(
            check_gov, task_ids=[TASK])[0]
        self.assertTrue(
            [item for item in violations
             if item.get("rule") == "V7"
             and ("R7" in item.get("reason", "")
                  or "到限轮" in item.get("reason", ""))],
            violations)

    def test_n2_01_path_window_serialization_escapes_unicode_separators(self):
        trust_fields = [
            "- report_sha256: " + "a" * 64,
            "- snapshot_commit: git:unavailable",
            "- snapshot_worktree: clean",
        ]
        path_window = {
            "line": "task", "state": "ok", "nc": 1, "limit": 3,
            "switches": 0, "note": "left\u2028right\u2029end"}
        text = review_record._review_file_text(
            TASK, 0, "NEEDS_CHANGE", "Code Reviewer", "reports/r0.md",
            "2026-12-27", "pending", trust_fields=trust_fields,
            path_window=path_window)
        self.assertNotIn("\u2028", text)
        self.assertNotIn("\u2029", text)
        self.assertIn("\\u2028", text)
        self.assertIn("\\u2029", text)
        matches = [line for line in text.splitlines()
                   if line.startswith("- path_window: ")]
        self.assertEqual(1, len(matches), text)
        self.assertEqual(path_window, json.loads(
            matches[0][len("- path_window: "):]))

    def test_n2_02_record_structure_compatibility_always_on(self):
        trust_fields = [
            "- report_sha256: " + "a" * 64,
            "- snapshot_commit: git:unavailable",
            "- snapshot_worktree: clean",
            "- snapshot_bind: src/a.py=deadbeef",
        ]
        path_window = {"line": "task", "state": "ok", "nc": 1,
                       "limit": 3, "switches": 0}
        text = review_record._review_file_text(
            TASK, 3, "NEEDS_CHANGE", "Code Reviewer", "reports/r3.md",
            "2026-12-27", "pending", trust_fields=trust_fields,
            path_window=path_window)
        expected_legacy = "\n".join([
            "# Review Record (machine-written by review-record)", "",
            "- task: " + TASK, "- round: R3", "- date: 2026-12-27",
            "- reviewer: Code Reviewer", "- report: reports/r3.md",
            "- wiring: pending", "- scope: full", *trust_fields, "",
            "**审查结论**: **NEEDS_CHANGE**", "",
            "## 复审必达（NEEDS_CHANGE）", "",
            "- next_round: REVIEW-{0}-R4".format(TASK),
            "- prev_report: reports/r3.md", "",
        ])
        legacy = "\n".join(
            line for line in text.splitlines()
            if not line.startswith("- path_window: ")) + "\n"
        self.assertEqual(expected_legacy, legacy)
        self.assertEqual(1, len([line for line in text.splitlines()
                                 if line.startswith("- path_window: ")]))
        field_lines = re.findall(r"^- ([a-z_0-9]+): ", text, re.MULTILINE)
        for field in ("task", "round", "date", "reviewer", "report",
                      "wiring", "scope", "report_sha256", "snapshot_commit",
                      "snapshot_worktree", "snapshot_bind", "path_window"):
            self.assertEqual(1, field_lines.count(field), (field, text))
        for pin in trust_fields:
            self.assertEqual(1, text.splitlines().count(pin), pin)
        self.assertEqual(
            ["NEEDS_CHANGE"],
            re.findall(r"^\*\*审查结论\*\*: \*\*([A-Z_]+)\*\*$", text,
                       re.MULTILINE))
        self.assertIn("- next_round: REVIEW-{0}-R4".format(TASK), text)
        self.assertIn("- prev_report: reports/r3.md", text)
        awaiting = review_record._review_file_text(
            TASK, 3, "BLOCKED", "Code Reviewer", "reports/r3.md",
            "2026-12-27", "pending", trust_fields=trust_fields,
            awaiting_user=True, path_window=path_window)
        lines = awaiting.splitlines()
        scope_index = lines.index("- scope: full")
        self.assertEqual("- awaiting_user: true", lines[scope_index + 1])
        self.assertEqual(
            ["BLOCKED"],
            re.findall(r"^\*\*审查结论\*\*: \*\*([A-Z_]+)\*\*$", awaiting,
                       re.MULTILINE))
        expected_awaiting_legacy = "\n".join([
            "# Review Record (machine-written by review-record)", "",
            "- task: " + TASK, "- round: R3", "- date: 2026-12-27",
            "- reviewer: Code Reviewer", "- report: reports/r3.md",
            "- wiring: pending", "- scope: full", "- awaiting_user: true",
            *trust_fields, "", "**审查结论**: **BLOCKED**", "",
        ])
        awaiting_legacy = "\n".join(
            line for line in awaiting.splitlines()
            if not line.startswith("- path_window: ")) + "\n"
        self.assertEqual(expected_awaiting_legacy, awaiting_legacy)
        awaiting_path_lines = [
            line for line in awaiting.splitlines()
            if line.startswith("- path_window: ")]
        self.assertEqual(1, len(awaiting_path_lines), awaiting)
        self.assertEqual(path_window, json.loads(
            awaiting_path_lines[0][len("- path_window: "):]))
        awaiting_field_lines = re.findall(
            r"^- ([a-z_0-9]+): ", awaiting, re.MULTILINE)
        self.assertEqual(1, awaiting_field_lines.count("path_window"),
                         awaiting)


class Round3ReworkTests(Fix717TestCase):
    """Review round 3 rework: M3-01..M3-03 and N3-01."""

    def _bound_goal(self, root, goal_id="goal-fix717", *, task_ref=None):
        from delivery_acceptance import CONTRACT
        root = Path(root)
        gov = root / ".governance"
        contract = {
            "schema_version": 1, "goal_id": goal_id,
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (root / CONTRACT).write_text(json.dumps(contract), encoding="utf-8")
        (root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(goal_id, intent="Keep the goal moving.",
                               governance_dir=gov)
        self.assertNotIn("error", bound, bound)
        runtime = gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        if len(data["flow_units"]) == 1:
            data["flow_units"].append({
                "flow_unit_id": goal_id + "-child",
                "parent_unit_id": goal_id,
                "task_id": goal_id, "runtime_status": "active",
                "gate_history": [],
                "gate_state": {"gate_id": "G9", "status": "pending",
                               "last_result": None},
                "loop_state": {"last_gate_result": None},
            })
            runtime.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
        if task_ref:
            recorded = gb.record_execution(
                goal_id, rounds=1, tokens=1, seconds=1,
                task_ref=task_ref, governance_dir=gov)
            self.assertNotIn("error", recorded, recorded)
        return gov / "goal-bridge" / (goal_id + ".json")

    def _settled_limit_project(self, root, *, marker=None,
                               result="NEEDS_CHANGE"):
        _prepare_project(root)
        loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        self._bound_goal(root, task_ref=TASK)
        if result == "NEEDS_CHANGE":
            for round_n in range(3):
                summary = _register(root, round_n=round_n, gate_id="G6",
                                    unit_id=TASK,
                                    reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
        artifact_path = (Path(root) / ".governance" / "goal-bridge" /
                         "goal-fix717.json")
        if marker is not None:
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            artifact["path_state"]["line_pending"] = {TASK + ":G6": marker}
            artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        return artifact_path

    def test_m3_01_limit_guidance_gate_negative_controls_and_positive(self):
        branches = (("NEEDS_CHANGE", 3), ("BLOCKED", 0))
        cases = ("hook-disclosed-no-conclusion", "judgment-raises",
                 "target-unreadable-after-hook")
        for result, round_n in branches:
            for case in cases:
                with self.subTest(branch=result, case=case):
                    root = self.root / ("m301-{0}-{1}".format(
                        result.lower(), case))
                    root.mkdir()
                    marker = None
                    if case == "hook-disclosed-no-conclusion":
                        marker = {
                            "trigger_id": "line-token",
                            "trigger_review": "REVIEW-{0}-R{1}".format(
                                TASK, round_n)}
                    self._settled_limit_project(
                        root, marker=marker, result=result)
                    patches = []
                    later_patches = []
                    if case == "hook-disclosed-no-conclusion":
                        def hook_disclosed_then_no_conclusion(*args, **kwargs):
                            patch = mock.patch(
                                "goal_bridge._review_event_rows",
                                side_effect=ValueError(
                                    "review ledger unreadable: fixture"))
                            patch.start()
                            later_patches.append(patch)
                            return {
                                "result": "disclosed",
                                "error": "fixture hook failure"}

                        patches.append(mock.patch(
                            "goal_bridge.note_review_segment_limit",
                            side_effect=hook_disclosed_then_no_conclusion))
                    elif case == "judgment-raises":
                        patches.append(mock.patch(
                            "goal_bridge.goal_path_switch_judgment",
                            side_effect=RuntimeError(
                                "fixture judgment failure")))
                    else:
                        def hook_then_break(*args, **kwargs):
                            patch = mock.patch(
                                "review_record._read_goal_line_artifacts",
                                side_effect=OSError("fixture unreadable"))
                            patch.start()
                            later_patches.append(patch)
                            return {
                                "result": "pending",
                                "trigger_id": "line-token",
                                "trigger_review":
                                    "REVIEW-{0}-R{1}".format(TASK, round_n),
                                "goal_id": "goal-fix717",
                                "reconcile": {"result": "pending"}}

                        patches.append(mock.patch(
                            "goal_bridge.note_review_segment_limit",
                            side_effect=hook_then_break))
                    for patch in patches:
                        patch.start()
                    try:
                        summary = _register(
                            root, round_n=round_n, gate_id="G6",
                            unit_id=TASK, reviewer="Code Reviewer",
                            result=result)
                    finally:
                        for patch in reversed(later_patches):
                            patch.stop()
                        for patch in reversed(patches):
                            patch.stop()
                    self.assertNotIn("error", summary, summary)
                    self.assertTrue(
                        (summary.get("ledger") or {}).get("transaction_id"),
                        summary)
                    review_id = "REVIEW-{0}-R{1}".format(TASK, round_n)
                    self.assertTrue((Path(root) / ".governance" /
                                     "review-FIX-991-R{0}.md".format(
                                         round_n)).is_file())
                    evidence = (Path(root) / ".governance" /
                                "evidence-log.md").read_text(encoding="utf-8")
                    self.assertIn(review_id, evidence)
                    guidance = summary.get("next_round_guidance") or ""
                    self.assertNotIn("goal-bridge --action path-switch",
                                     guidance)
                    self.assertNotIn("evidence-append --type 换路径",
                                     guidance)
                    self.assertNotIn("register the path switch now",
                                     guidance.lower())
                    self.assertIn("goal-bridge --action status --goal",
                                  guidance)
                    # Restore the reads; the actual status command works.
                    text = _status_text(root)
                    command = _line_value(
                        text, "line_pending_command={0}:G6=".format(TASK))
                    self.assertTrue(command, text)
                    proc = _run_cli(root, *_goal_command_argv(
                        command,
                        path_id="m301-{0}-{1}".format(
                            result.lower(), case),
                        idea="Switch after restoring the read"))
                    self.assertEqual(0, proc.returncode,
                                     proc.stdout + proc.stderr)
                    payload = json.loads(proc.stdout)
                    self.assertNotIn("error", payload, payload)
                    self.assertEqual(1, payload["line_switch_index"])

    def _r0_project(self, root):
        _prepare_project(root)
        loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        summary = _register(root, round_n=0, gate_id="G6", unit_id=TASK,
                            reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        return summary

    def _replace_path_window_raw(self, record_path, raw_line):
        lines = record_path.read_text(encoding="utf-8").splitlines()
        index = next(i for i, line in enumerate(lines)
                     if line.startswith("- path_window:"))
        lines[index] = raw_line
        record_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_m3_02_path_window_line_contract_and_depth_errors(self):
        base_face = {"line": "task", "state": "ok", "nc": 1,
                     "limit": 3, "switches": 0}
        cases = []
        for wrong in (" ", "unrelated", "goal:", "alias:"):
            face = dict(base_face)
            face["line"] = wrong
            cases.append(("line-" + repr(wrong), "- path_window: " +
                          json.dumps(face, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"))))
        cases.append(("non-object", "- path_window: []"))
        face = dict(base_face)
        face["nc"] = "1"
        cases.append(("wrong-type", "- path_window: " +
                      json.dumps(face, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))))
        face = dict(base_face)
        face["state"] = "bogus"
        cases.append(("illegal-state", "- path_window: " +
                      json.dumps(face, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))))
        face = {"line": "task", "state": "no_conclusion", "nc": 1,
                "limit": None, "switches": None, "reason": "broken"}
        cases.append(("non-ok-numeric", "- path_window: " +
                      json.dumps(face, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))))
        face = {"line": "task", "state": "no_conclusion", "nc": None,
                "limit": None, "switches": None}
        cases.append(("non-ok-no-reason", "- path_window: " +
                      json.dumps(face, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))))
        cases.append(("deep-json", "- path_window: " +
                      "[" * 60000 + "]" * 60000))
        for name, raw_line in cases:
            with self.subTest(case=name):
                root = self.root / ("m302-" + re.sub(r"\W+", "-", name))
                root.mkdir()
                summary = self._r0_project(root)
                record_path = Path(summary["review_file"])
                self._replace_path_window_raw(record_path, raw_line)
                record_before = record_path.read_bytes()
                ledger_path = Path(root) / ".governance" / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", replay, replay)
                window = replay["path_window"]
                self.assertEqual("stored_invalid", window.get("replay"),
                                 window)
                self.assertTrue(window.get("replay_reason"), window)
                self.assertEqual("ok", window.get("state"), window)
                self.assertEqual(1, window.get("nc"), window)
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
        legal_root = self.root / "m302-legal-nc99"
        legal_root.mkdir()
        summary = self._r0_project(legal_root)
        record_path = Path(summary["review_file"])
        face = dict(base_face)
        face["nc"] = 99
        self._replace_path_window_raw(
            record_path, "- path_window: " + json.dumps(
                face, ensure_ascii=False, sort_keys=True,
                separators=(",", ":")))
        replay = _register(legal_root, round_n=0, gate_id="G6",
                           unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", replay, replay)
        # FIX-720 (P11 adaptation of the DEC-656 baseline): a shape-valid
        # altered value is anchored in the ledger; replay shows the anchored
        # first-registration fact with the stored_mismatch disclosure.
        self.assertEqual(1, replay["path_window"].get("nc"))
        self.assertEqual("stored_mismatch",
                         replay["path_window"].get("replay"))

    def _set_path_window_lines(self, record_path, raw_lines):
        lines = record_path.read_text(encoding="utf-8").splitlines()
        index = next(i for i, line in enumerate(lines)
                     if line.startswith("- path_window:"))
        lines[index:index + 1] = raw_lines
        record_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_m3_03_path_window_empty_truncated_count_rules_and_alias(self):
        from checks.loop_receipts import checked_review_ledger
        for raw in ("- path_window: ", "- path_window:"):
            with self.subTest(single=raw):
                root = self.root / ("m303-single-" +
                                    ("empty" if raw.endswith(" ") else "trunc"))
                root.mkdir()
                summary = self._r0_project(root)
                record_path = Path(summary["review_file"])
                self._replace_path_window_raw(record_path, raw)
                record_before = record_path.read_bytes()
                ledger_path = Path(root) / ".governance" / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", replay, replay)
                self.assertEqual("stored_invalid",
                                 replay["path_window"].get("replay"),
                                 replay["path_window"])
                self.assertTrue(replay["path_window"].get("replay_reason"))
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
                unit = _runtime_unit(root, TASK)
                loop_workflow._review_receipt(
                    root, unit, "G6", "REVIEW-{0}-R0".format(TASK),
                    ledger=checked_review_ledger(root))
        pairs = ("normal+empty", "normal+truncated", "empty+normal",
                 "truncated+normal", "normal+broken", "broken+normal")
        for pair in pairs:
            with self.subTest(pair=pair):
                root = self.root / ("m303-pair-" + pair)
                root.mkdir()
                summary = self._r0_project(root)
                record_path = Path(summary["review_file"])
                normal = [line for line in record_path.read_text(
                    encoding="utf-8").splitlines()
                    if line.startswith("- path_window: ")][0]
                mapping = {
                    "normal+empty": [normal, "- path_window: "],
                    "normal+truncated": [normal, "- path_window:"],
                    "empty+normal": ["- path_window: ", normal],
                    "truncated+normal": ["- path_window:", normal],
                    "normal+broken": [normal, "- path_window: {not json"],
                    "broken+normal": ["- path_window: {not json", normal],
                }
                self._set_path_window_lines(record_path, mapping[pair])
                record_before = record_path.read_bytes()
                gov = Path(root) / ".governance"
                ledger_path = gov / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                history_before = list(
                    _runtime_unit(root, TASK).get("gate_history") or [])
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                self.assertTrue(replay.get("error"), replay)
                self.assertEqual("loop_gate_pending", replay.get("code"),
                                 replay)
                self.assertIn("duplicate review receipt field path_window",
                              replay.get("error") or "")
                unit = _runtime_unit(root, TASK)
                with self.assertRaisesRegex(
                        ValueError, "duplicate review receipt field path_window"):
                    loop_workflow._review_receipt(
                        root, unit, "G6", "REVIEW-{0}-R0".format(TASK),
                        ledger=checked_review_ledger(root))
                with self.assertRaisesRegex(
                        ValueError, "duplicate review receipt field path_window"):
                    loop_workflow.gate_review(
                        root, TASK, "G6", "REVIEW-{0}-R0".format(TASK))
                self.assertEqual(history_before,
                                 _runtime_unit(root, TASK).get("gate_history"))
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
        for pair in ("normal+empty", "normal+truncated", "normal+broken"):
            with self.subTest(alias_pair=pair):
                root = self.root / ("m303-alias-" + pair)
                root.mkdir()
                _prepare_project(root)
                loop_workflow.start(root, unit_id="FIX-690.c3m",
                                    task="FIX-690.c3m", tier="inner",
                                    gate="G6", goal="Alias unit",
                                    acceptance="The specified behavior is observed")
                summary = _register(
                    root, task_id="FIX-690.c3m", round_n=0, gate_id="G6",
                    unit_id="FIX-690.c3m", reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                record_path = Path(summary["review_file"])
                normal = [line for line in record_path.read_text(
                    encoding="utf-8").splitlines()
                    if line.startswith("- path_window: ")][0]
                mapping = {
                    "normal+empty": [normal, "- path_window: "],
                    "normal+truncated": [normal, "- path_window:"],
                    "normal+broken": [normal, "- path_window: {not json"],
                }
                self._set_path_window_lines(record_path, mapping[pair])
                runtime = loop_workflow.runtime_path(root)
                data = json.loads(runtime.read_text(encoding="utf-8"))
                data["flow_units"][0]["task_id"] = "FIX-690"
                runtime.write_text(json.dumps(data, ensure_ascii=False),
                                   encoding="utf-8")
                record_before = record_path.read_bytes()
                ledger_path = Path(root) / ".governance" / "authority-ledger" / "events.jsonl"
                ledger_before = ledger_path.read_bytes()
                replay = _register(
                    root, task_id="FIX-690.c3m", round_n=0, gate_id="G6",
                    unit_id="FIX-690.c3m", reviewer="Code Reviewer",
                    report_name="observation-0.md")
                self.assertTrue(replay.get("error"), replay)
                self.assertEqual("loop_gate_pending", replay.get("code"),
                                 replay)
                self.assertIn("duplicate review receipt field path_window",
                              replay.get("error") or "")
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())

    def test_n4_01_line_state_cross_samples_and_positive_controls(self):
        cross = [
            ("task-not-applicable", {
                "line": "task", "state": "not_applicable", "nc": None,
                "limit": None, "switches": None, "reason": "cross"}),
            ("goal-not-judged", {
                "line": "goal:G6", "state": "not_judged", "nc": None,
                "limit": None, "switches": None, "reason": "cross"}),
            ("goal-not-applicable", {
                "line": "goal:G6", "state": "not_applicable", "nc": None,
                "limit": None, "switches": None, "reason": "cross"}),
            ("alias-ok", {
                "line": "alias:FIX-690.c3m", "state": "ok", "nc": 1,
                "limit": 3, "switches": 0}),
            ("alias-no-conclusion", {
                "line": "alias:FIX-690.c3m", "state": "no_conclusion",
                "nc": None, "limit": None, "switches": None,
                "reason": "cross"}),
        ]
        for name, face in cross:
            with self.subTest(case=name):
                root = self.root / ("n401-" + name)
                root.mkdir()
                summary = self._r0_project(root)
                record_path = Path(summary["review_file"])
                self._replace_path_window_raw(
                    record_path, "- path_window: " + json.dumps(
                        face, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":")))
                record_before = record_path.read_bytes()
                ledger_path = (Path(root) / ".governance" /
                               "authority-ledger" / "events.jsonl")
                ledger_before = ledger_path.read_bytes()
                replay = _register(root, round_n=0, gate_id="G6",
                                   unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", replay, replay)
                window = replay["path_window"]
                self.assertEqual("stored_invalid", window.get("replay"),
                                 window)
                self.assertTrue(window.get("replay_reason"), window)
                self.assertEqual(record_before, record_path.read_bytes())
                self.assertEqual(ledger_before, ledger_path.read_bytes())
        allowed = [
            {"line": "task", "state": "ok", "nc": 0, "limit": 3,
             "switches": 0},
            {"line": "task", "state": "no_conclusion", "nc": None,
             "limit": None, "switches": None, "reason": "ok"},
            {"line": "task", "state": "not_judged", "nc": None,
             "limit": None, "switches": None, "reason": "ok"},
            {"line": "goal:G6", "state": "ok", "nc": 1, "limit": 3,
             "switches": 0},
            {"line": "goal:G6", "state": "no_conclusion", "nc": None,
             "limit": None, "switches": None, "reason": "ok"},
            {"line": "alias:FIX-690.c3m", "state": "not_applicable",
             "nc": None, "limit": None, "switches": None, "reason": "ok"},
        ]
        for face in allowed:
            with self.subTest(allowed=face["line"] + ":" + face["state"]):
                self.assertIsNone(
                    review_record._path_window_invalid_reason(face), face)


class Round4ReworkTests(Fix717TestCase):
    """Review round 4 rework: M4-01, M4-02 and N4-01."""

    def _bound_goal(self, root, goal_id="goal-fix717", *, task_ref=None):
        from delivery_acceptance import CONTRACT
        root = Path(root)
        gov = root / ".governance"
        contract = {
            "schema_version": 1, "goal_id": goal_id,
            "artifact": "dist.txt", "release_version": "1.0.0",
            "entrypoint": "/", "producer": "developer",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user completes the main journey"},
        }
        (root / CONTRACT).write_text(json.dumps(contract), encoding="utf-8")
        (root / "dist.txt").write_text("candidate", encoding="utf-8")
        bound = gb.bind_intent(goal_id, intent="Keep the goal moving.",
                               governance_dir=gov)
        self.assertNotIn("error", bound, bound)
        runtime = gov / "flow-unit-runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        if len(data["flow_units"]) == 1:
            data["flow_units"].append({
                "flow_unit_id": goal_id + "-child",
                "parent_unit_id": goal_id,
                "task_id": goal_id, "runtime_status": "active",
                "gate_history": [],
                "gate_state": {"gate_id": "G9", "status": "pending",
                               "last_result": None},
                "loop_state": {"last_gate_result": None},
            })
            runtime.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
        if task_ref:
            recorded = gb.record_execution(
                goal_id, rounds=1, tokens=1, seconds=1,
                task_ref=task_ref, governance_dir=gov)
            self.assertNotIn("error", recorded, recorded)
        return gov / "goal-bridge" / (goal_id + ".json")

    def _goal_limit_project(self, root):
        _prepare_project(root)
        loop_workflow.start(root, unit_id=TASK, tier="inner", gate="G6",
                            goal="Deliver " + TASK,
                            acceptance="The specified behavior is observed")
        self._bound_goal(root, task_ref=TASK)
        return Path(root) / ".governance" / "goal-bridge" / "goal-fix717.json"

    def _assert_verification_only(self, guidance):
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("register the path switch now",
                         guidance.lower())
        self.assertIn("goal-bridge --action status --goal", guidance)

    def test_m4_01_out_of_order_round_guidance_verification_and_status(self):
        artifact_path = self._goal_limit_project(self.root)
        high = _register(
            self.root, round_n=5, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-5.md")
        self.assertNotIn("error", high, high)
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        marker = artifact["path_state"]["line_pending"][TASK + ":G6"]
        self.assertEqual("REVIEW-{0}-R5".format(TASK),
                         marker["trigger_review"])
        marker_id = marker["trigger_id"]
        low = _register(
            self.root, round_n=4, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-4.md")
        self.assertNotIn("error", low, low)
        guidance = low.get("next_round_guidance") or ""
        status_text = _status_text(self.root)
        status_cmd = _line_value(
            status_text, "line_pending_command={0}:G6=".format(TASK))
        self.assertTrue(status_cmd, status_text)
        self.assertIn("REVIEW-{0}-R5".format(TASK), status_cmd)
        self.assertIn("trigger_id=" + marker_id, status_cmd)
        if "goal-bridge --action path-switch" in guidance:
            start = guidance.index("goal-bridge --action path-switch")
            end = guidance.index("; do not stop", start)
            printed = guidance[start:end].strip()
            proc = _run_cli(self.root, *_goal_command_argv(
                printed, path_id="m401-out-of-order",
                idea="Execute the guidance command"))
            payload = json.loads(proc.stdout)
            self.assertNotIn("error", payload, payload)
            self.assertEqual(status_cmd, printed, guidance)
            self.assertEqual(1, payload["line_switch_index"])
        else:
            self._assert_verification_only(guidance)
            self.assertIn("REVIEW-{0}-R5".format(TASK), guidance)
            proc = _run_cli(self.root, *_goal_command_argv(
                status_cmd, path_id="m401-out-of-order",
                idea="Execute the status command"))
            self.assertEqual(0, proc.returncode,
                             proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertNotIn("error", payload, payload)
            self.assertEqual(1, payload["line_switch_index"])

    def test_m4_01_hook_trigger_id_mismatch_uses_judgment_and_matches_status(self):
        artifact_path = self._goal_limit_project(self.root)
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        artifact["path_state"]["line_pending"] = {
            TASK + ":G6": {
                "trigger_id": "judgment-token",
                "trigger_review": "REVIEW-{0}-R0".format(TASK)}}
        artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
        with mock.patch("goal_bridge.note_review_segment_limit",
                        return_value={
                            "result": "pending",
                            "trigger_id": "hook-token",
                            "trigger_review": "REVIEW-{0}-R0".format(TASK),
                            "goal_id": "goal-fix717",
                            "reconcile": {"result": "pending"}}):
            summary = _register(
                self.root, round_n=0, result="BLOCKED", gate_id="G6",
                unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        guidance = summary.get("next_round_guidance") or ""
        status_text = _status_text(self.root)
        status_cmd = _line_value(
            status_text, "line_pending_command={0}:G6=".format(TASK))
        self.assertTrue(status_cmd, status_text)
        self.assertIn("trigger_id=judgment-token", status_cmd)
        self.assertIn("goal-bridge --action path-switch", guidance)
        start = guidance.index("goal-bridge --action path-switch")
        end = guidance.index("; do not stop", start)
        printed = guidance[start:end].strip()
        self.assertEqual(status_cmd, printed, guidance)
        self.assertNotIn("hook-token", printed)
        proc = _run_cli(self.root, *_goal_command_argv(
            printed, path_id="m401-hook-mismatch",
            idea="Execute the judgment command"))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload, payload)
        self.assertEqual(1, payload["line_switch_index"])

    def test_m4_02_deep_json_before_registration_guard_fails_closed(self):
        artifact_path = self._goal_limit_project(self.root)
        artifact_path.write_text("[" * 60000 + "]" * 60000,
                                 encoding="utf-8")
        gov = Path(self.root) / ".governance"
        state = review_record.goal_line_parked_state(gov, TASK, "G6")
        self.assertEqual("unverified", state.get("state"), state)
        self.assertTrue(state.get("detail"), state)
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("command_refused", refused.get("code"), refused)
        self.assertEqual("line_parked_unverified",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        summary = _register(
            self.root, round_n=0, result="BLOCKED", gate_id="G6",
            unit_id=TASK, reviewer="Code Reviewer")
        self.assertTrue(summary.get("error"), summary)
        self.assertEqual("command_refused", summary.get("code"), summary)
        self.assertFalse(
            (gov / "review-{0}-R0.md".format(TASK)).exists())

    def test_m4_02_deep_json_after_hook_keeps_registration_and_guidance(self):
        artifact_path = self._goal_limit_project(self.root)
        original_hook = gb.note_review_segment_limit

        def hook_then_corrupt(*args, **kwargs):
            result = original_hook(*args, **kwargs)
            artifact_path.write_text("[" * 60000 + "]" * 60000,
                                     encoding="utf-8")
            return result

        with mock.patch("goal_bridge.note_review_segment_limit",
                        side_effect=hook_then_corrupt):
            summary = _register(
                self.root, round_n=0, result="BLOCKED", gate_id="G6",
                unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertTrue((summary.get("ledger") or {}).get("transaction_id"),
                        summary)
        gov = Path(self.root) / ".governance"
        self.assertTrue((gov / "review-{0}-R0.md".format(TASK)).is_file())
        evidence = (gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("REVIEW-{0}-R0".format(TASK), evidence)
        guidance = summary.get("next_round_guidance") or ""
        self._assert_verification_only(guidance)
        self.assertIn("cannot be verified", guidance)

    def _deny_goal_bridge_scandir(self, base):
        real_scandir = os.scandir
        base_key = os.path.normcase(os.path.abspath(str(base)))

        def deny(path):
            key = os.path.normcase(
                os.path.abspath(str(path).rstrip("/\\")))
            if key == base_key:
                raise PermissionError("fixture enumeration denied")
            return real_scandir(path)

        return deny

    def test_m4_02_enumeration_failure_before_registration_guard_fails_closed(self):
        self._goal_limit_project(self.root)
        gov = Path(self.root) / ".governance"
        base = gov / "goal-bridge"
        deny = self._deny_goal_bridge_scandir(base)
        with mock.patch("review_record.os.scandir", side_effect=deny):
            state = review_record.goal_line_parked_state(gov, TASK, "G6")
            self.assertEqual("unverified", state.get("state"), state)
            self.assertIn("enumerate", state.get("detail") or "")
            refused = review_record.line_parked_guard(
                TASK, "G6", 0, governance_dir=gov)
            self.assertIsNotNone(refused, refused)
            self.assertEqual("line_parked_unverified",
                             (refused.get("details") or {}).get("cause_key"),
                             refused)
            summary = _register(
                self.root, round_n=0, result="BLOCKED", gate_id="G6",
                unit_id=TASK, reviewer="Code Reviewer")
        self.assertTrue(summary.get("error"), summary)
        self.assertEqual("command_refused", summary.get("code"), summary)
        self.assertFalse((gov / "review-{0}-R0.md".format(TASK)).exists())

    def test_m4_02_enumeration_failure_after_hook_keeps_registration_and_guidance(self):
        self._goal_limit_project(self.root)
        gov = Path(self.root) / ".governance"
        base = gov / "goal-bridge"
        original_hook = gb.note_review_segment_limit
        deny = self._deny_goal_bridge_scandir(base)
        patches = []

        def hook_then_deny(*args, **kwargs):
            result = original_hook(*args, **kwargs)
            patch = mock.patch(
                "review_record.os.scandir", side_effect=deny)
            patch.start()
            patches.append(patch)
            return result

        try:
            with mock.patch("goal_bridge.note_review_segment_limit",
                            side_effect=hook_then_deny):
                summary = _register(
                    self.root, round_n=0, result="BLOCKED", gate_id="G6",
                    unit_id=TASK, reviewer="Code Reviewer")
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertNotIn("error", summary, summary)
        self.assertTrue((summary.get("ledger") or {}).get("transaction_id"),
                        summary)
        self.assertTrue((gov / "review-{0}-R0.md".format(TASK)).is_file())
        evidence = (gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn("REVIEW-{0}-R0".format(TASK), evidence)
        guidance = summary.get("next_round_guidance") or ""
        self._assert_verification_only(guidance)
        self.assertIn("cannot be verified", guidance)

    def test_m4_02_illegal_empty_collections_status_and_guard(self):
        for field in ("line_parked", "line_paths"):
            with self.subTest(field=field):
                root = self.root / ("m402-shape-" + field)
                root.mkdir()
                _prepare_project(root)
                loop_workflow.start(
                    root, unit_id=TASK, tier="inner", gate="G6",
                    goal="Deliver " + TASK,
                    acceptance="The specified behavior is observed")
                _write_goal_artifact(root, path_state={field: []})
                gov = Path(root) / ".governance"
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual("unverified", state.get("state"), state)
                self.assertIn(field, state.get("detail") or "")
                status = _loop_status(root, TASK)
                unit = status["units"][0] if "units" in status else status
                goal_face = (unit.get("review_line") or {}).get("goal") or {}
                self.assertEqual("unverified", goal_face.get("state"),
                                 goal_face)
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                self.assertIsNotNone(refused, refused)
                self.assertEqual("line_parked_unverified",
                                 (refused.get("details") or {}).get(
                                     "cause_key"), refused)
                summary = _register(
                    root, round_n=0, result="BLOCKED", gate_id="G6",
                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertTrue(summary.get("error"), summary)
                self.assertEqual("command_refused", summary.get("code"),
                                 summary)
                self.assertFalse(
                    (gov / "review-{0}-R0.md".format(TASK)).exists())

    def test_m4_02_absent_directory_and_no_match_keep_task_level_exit(self):
        for case in ("absent", "no-match"):
            with self.subTest(case=case):
                root = self.root / ("m402-" + case)
                root.mkdir()
                _prepare_project(root)
                loop_workflow.start(
                    root, unit_id=TASK, tier="inner", gate="G6",
                    goal="Deliver " + TASK,
                    acceptance="The specified behavior is observed")
                gov = Path(root) / ".governance"
                if case == "no-match":
                    _write_goal_artifact(
                        root, goal_id="other-goal", task_ref="FIX-992")
                self.assertEqual(
                    ("none", None),
                    review_record._usable_goal_line(
                        TASK, governance_dir=gov))
                summary = _register(
                    root, round_n=0, result="BLOCKED", gate_id="G6",
                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                guidance = summary.get("next_round_guidance") or ""
                self.assertIn(
                    "evidence-append --type 换路径 --task " + TASK,
                    guidance)
                self.assertNotIn("goal-bridge --action path-switch",
                                 guidance)


class Round5ReworkTests(Fix717TestCase):
    """Review round 5 rework: K1 shared reader, K2 snapshot, K3 task exit."""

    def _start_gate6(self, root):
        loop_workflow.start(
            root, unit_id=TASK, tier="inner", gate="G6",
            goal="Deliver " + TASK,
            acceptance="The specified behavior is observed")

    def _parked_entry(self):
        return {
            TASK + ":G6": {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {
                    "trigger_id": "park-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _write_named_artifact(self, root, suffix, *, path_state=None,
                              state="RUNNING"):
        path, _artifact = _write_goal_artifact(
            root, state=state, path_state=path_state)
        target = path.parent / ("goal-fix717" + suffix)
        if target.name != path.name:
            data = path.read_bytes()
            path.unlink()
            target.write_bytes(data)
        return target

    def _write_raw_artifact(self, root, path_state, *,
                            name="goal-fix717.json", state="RUNNING"):
        artifact = {
            "schema_version": 1, "goal_id": "goal-fix717",
            "task_ref": TASK, "state": state, "revision": 1,
            "path_state": path_state,
        }
        path = Path(root) / ".governance" / "goal-bridge" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return path

    def _unit_goal_face(self, root):
        import governance_readers
        status = governance_readers.loop_state(root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        return (unit.get("review_line") or {}).get("goal") or {}

    def _deny_scandir(self, base):
        real_scandir = os.scandir
        base_key = os.path.normcase(os.path.abspath(str(base)))

        def deny(path):
            key = os.path.normcase(
                os.path.abspath(str(path).rstrip("/\\")))
            if key == base_key:
                raise PermissionError("fixture enumeration denied")
            return real_scandir(path)

        return deny

    def _assert_no_switch_command(self, guidance):
        self.assertNotIn("evidence-append --type 换路径", guidance)
        self.assertNotIn("goal-bridge --action path-switch", guidance)
        self.assertNotIn("register the path switch now",
                         guidance.lower())

    def _execute_task_guidance(self, root, guidance, review_id):
        proc = _run_task_guidance(
            root, guidance, review_id=review_id,
            switch_type="narrow-step")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload.get("error"), payload)
        rows = _evidence_rows(root)
        row_id = rows[-1][0] if rows else None
        self.assertTrue(row_id, rows)
        accepted, _rejected = gb.verified_task_line_path_records(
            Path(root) / ".governance", TASK)
        self.assertIn(
            row_id,
            [item["evd_id"] for item in accepted
             if item.get("kind") == "boundary"],
            accepted)
        return payload, row_id

    # -- K4.1: platform path matching -----------------------------------
    def test_k4_1_case_variant_artifacts_managed_and_posix_control(self):
        windows = os.name == "nt"
        for index, suffix in enumerate((".JSON", ".Json")):
            with self.subTest(suffix=suffix):
                root = self.root / ("case-parked-" + str(index))
                root.mkdir()
                _prepare_project(root)
                self._start_gate6(root)
                self._write_named_artifact(
                    root, suffix, path_state={
                        "line_parked": self._parked_entry()})
                gov = Path(root) / ".governance"
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                if windows:
                    self.assertEqual("parked", state.get("state"), state)
                    self.assertEqual(
                        ("ok", "goal-fix717"),
                        review_record._usable_goal_line(
                            TASK, governance_dir=gov))
                    goal_face = self._unit_goal_face(root)
                    self.assertEqual("parked", goal_face.get("state"),
                                     goal_face)
                    refused = review_record.line_parked_guard(
                        TASK, "G6", 0, governance_dir=gov)
                    self.assertIsNotNone(refused, refused)
                    self.assertEqual("line_parked",
                                     (refused.get("details") or {}).get(
                                         "cause_key"), refused)
                    summary = _register(
                        root, round_n=0, result="BLOCKED", gate_id="G6",
                        unit_id=TASK, reviewer="Code Reviewer")
                    self.assertTrue(summary.get("error"), summary)
                    self.assertEqual("command_refused", summary.get("code"),
                                     summary)
                    self.assertEqual(
                        "line_parked",
                        (summary.get("details") or {}).get("cause_key"),
                        summary)
                    self.assertFalse(
                        (gov / "review-{0}-R0.md".format(TASK)).exists())
                else:
                    self.assertEqual("open", state.get("state"), state)
                    self.assertEqual(
                        ("none", None),
                        review_record._usable_goal_line(
                            TASK, governance_dir=gov))
                    goal_face = self._unit_goal_face(root)
                    self.assertNotEqual("parked", goal_face.get("state"),
                                        goal_face)
                    self.assertIsNone(review_record.line_parked_guard(
                        TASK, "G6", 0, governance_dir=gov))

        # Registration guidance must use the goal line, not fall back to
        # the task line, when the bound artifact uses a case variant on
        # Windows; POSIX keeps the case-sensitive control.
        for index, suffix in enumerate((".JSON", ".Json")):
            with self.subTest(guidance_suffix=suffix):
                root = self.root / ("case-guide-" + str(index))
                root.mkdir()
                gov = _prepare_project(root)
                self._start_gate6(root)
                self._write_named_artifact(root, suffix)
                for round_n in range(3):
                    _seed_review_event_on(
                        gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
                summary = _register(
                    root, round_n=3, result="NEEDS_CHANGE",
                    gate_id="G6", unit_id=TASK,
                    reviewer="Code Reviewer")
                self.assertNotIn("error", summary, summary)
                guidance = summary.get("next_round_guidance") or ""
                if windows:
                    self.assertEqual(
                        "goal:G6", summary["path_window"].get("line"),
                        summary["path_window"])
                    self.assertIn("goal-bridge --action path-switch",
                                  guidance)
                    self.assertNotIn(
                        "evidence-append --type 换路径", guidance)
                else:
                    self.assertEqual(
                        "task", summary["path_window"].get("line"),
                        summary["path_window"])
                    self.assertIn(
                        "evidence-append --type 换路径", guidance)
                    self.assertNotIn(
                        "goal-bridge --action path-switch", guidance)

        # POSIX semantics: case-sensitive matching (simulate normcase as
        # identity on Windows; POSIX naturally behaves this way).
        with mock.patch("os.path.normcase", lambda value: value):
            root = self.root / "posix-upper"
            root.mkdir()
            _prepare_project(root)
            self._start_gate6(root)
            self._write_named_artifact(
                root, ".JSON",
                path_state={"line_parked": self._parked_entry()})
            gov = Path(root) / ".governance"
            self.assertEqual(
                ("none", None),
                review_record._usable_goal_line(
                    TASK, governance_dir=gov))
            self.assertEqual(
                "open",
                review_record.goal_line_parked_state(
                    gov, TASK, "G6").get("state"))
            lower = self.root / "posix-lower"
            lower.mkdir()
            _prepare_project(lower)
            self._start_gate6(lower)
            self._write_named_artifact(lower, ".json")
            self.assertEqual(
                ("ok", "goal-fix717"),
                review_record._usable_goal_line(
                    TASK, governance_dir=Path(lower) / ".governance"))

    # -- K4.2: layered line_paths shape validation ----------------------
    def test_k4_2_line_paths_invalid_shapes_unverified_with_location(self):
        cases = [
            ("number", 1, "line_paths"),
            ("string", "x", "line_paths"),
            ("empty-string", "", "line_paths"),
            ("empty-dict", {}, "line_paths"),
            ("item-number", [1], "[0]"),
            ("item-string", ["x"], "[0]"),
            ("item-null", [None], "[0]"),
        ]
        for name, value, location in cases:
            with self.subTest(case=name):
                root = self.root / ("shape-" + name)
                root.mkdir()
                gov = _prepare_project(root)
                self._start_gate6(root)
                _write_goal_artifact(
                    root, path_state={
                        "line_parked": self._parked_entry(),
                        "line_paths": {TASK + ":G6": value}})
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual("unverified", state.get("state"), state)
                detail = state.get("detail") or ""
                self.assertIn("path_state.line_paths", detail)
                self.assertIn(location, detail)
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                self.assertIsNotNone(refused, refused)
                self.assertEqual(
                    "line_parked_unverified",
                    (refused.get("details") or {}).get("cause_key"),
                    refused)
                self.assertIn("path_state.line_paths",
                              refused.get("error") or "")
                goal_face = self._unit_goal_face(root)
                self.assertEqual("unverified", goal_face.get("state"),
                                 goal_face)
                self.assertIn("path_state.line_paths",
                              goal_face.get("detail") or "")
                summary = _register(
                    root, round_n=0, result="BLOCKED", gate_id="G6",
                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertTrue(summary.get("error"), summary)
                self.assertEqual("command_refused", summary.get("code"),
                                 summary)
                self.assertEqual(
                    "line_parked_unverified",
                    (summary.get("details") or {}).get("cause_key"),
                    summary)
                self.assertFalse(
                    (gov / "review-{0}-R0.md".format(TASK)).exists())

    def test_k4_2_line_paths_positive_controls(self):
        # Legal empty array keeps the parked guard effective.
        root = self.root / "shape-empty-array"
        root.mkdir()
        gov = _prepare_project(root)
        self._start_gate6(root)
        _write_goal_artifact(
            root, path_state={
                "line_parked": self._parked_entry(),
                "line_paths": {TASK + ":G6": []}})
        self.assertEqual(
            "parked",
            review_record.goal_line_parked_state(gov, TASK, "G6").get(
                "state"))
        self.assertEqual("parked", self._unit_goal_face(root).get("state"))
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)

        # Missing line_paths field is valid and keeps the parked guard.
        root = self.root / "shape-missing-field"
        root.mkdir()
        gov = _prepare_project(root)
        self._start_gate6(root)
        self._write_raw_artifact(
            root, {"line_parked": self._parked_entry()})
        self.assertEqual(
            "parked",
            review_record.goal_line_parked_state(gov, TASK, "G6").get(
                "state"))
        self.assertEqual("parked", self._unit_goal_face(root).get("state"))
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertEqual("line_parked",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)

        # A legal later record reopens the old parking and registration
        # succeeds with a normal window.
        root = self.root / "shape-reopened"
        root.mkdir()
        gov = _prepare_project(root)
        self._start_gate6(root)
        self._write_raw_artifact(root, {
            "line_parked": self._parked_entry(),
            "line_paths": {TASK + ":G6": [
                {"path_id": "p1",
                 "recorded_at": "2026-12-27T09:00:00"}]}})
        self.assertEqual(
            "open",
            review_record.goal_line_parked_state(gov, TASK, "G6").get(
                "state"))
        self.assertIsNone(review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov))
        self.assertEqual("see goal-bridge",
                         self._unit_goal_face(root).get("state"))
        summary = _register(
            root, round_n=0, result="NEEDS_CHANGE", gate_id="G6",
            unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("ok", summary["path_window"].get("state"))
        self.assertTrue(
            (gov / "review-{0}-R0.md".format(TASK)).is_file())

    # -- K4.3: staged read failure --------------------------------------
    def _staged_failure_project(self, root):
        _prepare_project(root)
        self._start_gate6(root)
        path, _artifact = _write_goal_artifact(
            root, path_state={
                "line_paths": {TASK + ":G6": [
                    {"path_id": "p1",
                     "trigger_review": "REVIEW-{0}-R3".format(TASK),
                     "recorded_at": "2026-12-27T00:00:00"}]}})
        gov = Path(root) / ".governance"
        for round_n in range(4):
            _seed_review_event_on(
                gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        return path, gov

    def test_k4_3_staged_read_failure_after_guard_no_normal_window(self):
        for case in ("enumeration", "parse"):
            with self.subTest(case=case):
                root = self.root / ("staged-window-" + case)
                root.mkdir()
                artifact_path, gov = self._staged_failure_project(root)
                guard = review_record.line_parked_guard(
                    TASK, "G6", 4, governance_dir=gov)
                self.assertIsNone(guard, guard)
                if case == "enumeration":
                    base = gov / "goal-bridge"
                    deny = self._deny_scandir(base)
                    with mock.patch("review_record.os.scandir",
                                    side_effect=deny):
                        face, window = review_record._path_window_output(
                            evidence_dir=gov, task_id=TASK,
                            raw_task_id=TASK, task_contract="task",
                            line_gate="G6", round_n=4,
                            result_norm="NEEDS_CHANGE", limit=3)
                else:
                    artifact_path.write_text("{not json", encoding="utf-8")
                    face, window = review_record._path_window_output(
                        evidence_dir=gov, task_id=TASK,
                        raw_task_id=TASK, task_contract="task",
                        line_gate="G6", round_n=4,
                        result_norm="NEEDS_CHANGE", limit=3)
                self.assertNotEqual("ok", face.get("state"), face)
                self.assertEqual("no_conclusion", face.get("state"), face)
                self.assertTrue(face.get("reason"), face)
                self.assertFalse((window or {}).get("ok"), window)

        # Same failure through the registration entry (guard bypassed so
        # the window route itself is reached with the unreadable state).
        root = self.root / "staged-register"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        artifact_path, _artifact = _write_goal_artifact(root)
        artifact_path.write_text("{not json", encoding="utf-8")
        with mock.patch("review_record.line_parked_guard",
                        return_value=None):
            summary = _register(
                root, round_n=0, result="NEEDS_CHANGE", gate_id="G6",
                unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertNotEqual("ok", summary["path_window"].get("state"),
                            summary["path_window"])
        self.assertEqual("no_conclusion",
                         summary["path_window"].get("state"),
                         summary["path_window"])
        guidance = summary.get("next_round_guidance") or ""
        self._assert_no_switch_command(guidance)

    def test_k4_3_status_face_second_read_unreadable_is_unverified(self):
        import governance_readers
        root = self.root / "staged-status"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        _write_goal_artifact(root)
        gov = Path(root) / ".governance"
        with mock.patch(
                "review_record.goal_line_parked_state",
                side_effect=lambda *args, **kwargs: {"state": "open"}), \
                mock.patch(
                    "review_record._usable_goal_line",
                    side_effect=lambda *args, **kwargs: (
                        "unreadable", None)):
            face = governance_readers._goal_line_review_face(
                TASK, "G6", gov)
        self.assertIsNotNone(face)
        face = face or {}
        self.assertEqual("unverified", face.get("state"), face)
        self.assertTrue(face.get("detail"), face)
        # A failing snapshot read is also unverified with a reason.
        with mock.patch(
                "review_record._read_goal_line_artifacts",
                side_effect=OSError("fixture unreadable")):
            face = governance_readers._goal_line_review_face(
                TASK, "G6", gov)
        self.assertIsNotNone(face)
        face = face or {}
        self.assertEqual("unverified", face.get("state"), face)
        self.assertIn("fixture unreadable", face.get("detail") or "")

    # -- K4.4: task-level guidance shared verification ------------------
    def test_k4_4_r5_boundary_then_r4_no_reverse_order_guidance(self):
        from checks import review_domain
        _prepare_project(self.root)
        self._start_gate6(self.root)
        gov = self.gov
        high = _register(
            self.root, round_n=5, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-5.md")
        self.assertNotIn("error", high, high)
        high_guidance = high.get("next_round_guidance") or ""
        self.assertIn("evidence-append --type 换路径", high_guidance)
        _payload, high_row = self._execute_task_guidance(
            self.root, high_guidance, "REVIEW-{0}-R5".format(TASK))
        accepted, _rejected = gb.verified_task_line_path_records(
            gov, TASK)
        self.assertIn(
            "REVIEW-{0}-R5".format(TASK),
            [item["trigger_review"] for item in accepted
             if item.get("kind") == "boundary"], accepted)
        violations, _d, _s = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])
        self.assertFalse(
            [item for item in violations
             if "触发轮没有通过核验" in item.get("reason", "")
             or "字段非法" in item.get("reason", "")],
            violations)

        low = _register(
            self.root, round_n=4, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-4.md")
        self.assertNotIn("error", low, low)
        guidance = low.get("next_round_guidance") or ""
        self._assert_no_switch_command(guidance)
        self.assertTrue(
            "早于已接受的边界" in guidance or "倒序" in guidance,
            guidance)
        self.assertIn("loop status", guidance)
        self.assertEqual("ok", low["path_window"].get("state"),
                         low["path_window"])
        self.assertEqual(0, low["path_window"].get("switches"),
                         low["path_window"])

    def test_k4_4_r5_unformed_then_r4_shared_verifier_accepts(self):
        from checks import review_domain
        _prepare_project(self.root)
        self._start_gate6(self.root)
        gov = self.gov
        high = _register(
            self.root, round_n=5, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-5.md")
        self.assertNotIn("error", high, high)
        self.assertIn("evidence-append --type 换路径",
                      high.get("next_round_guidance") or "")
        accepted, _rejected = gb.verified_task_line_path_records(
            gov, TASK)
        self.assertFalse(
            [item for item in accepted
             if item.get("kind") == "boundary"], accepted)

        low = _register(
            self.root, round_n=4, result="BLOCKED", unit_id=TASK,
            gate_id=None, record_only=True, reviewer="Code Reviewer",
            report_name="observation-4.md")
        self.assertNotIn("error", low, low)
        guidance = low.get("next_round_guidance") or ""
        self.assertIn("evidence-append --type 换路径", guidance)
        _payload, low_row = self._execute_task_guidance(
            self.root, guidance, "REVIEW-{0}-R4".format(TASK))
        accepted, _rejected = gb.verified_task_line_path_records(
            gov, TASK)
        self.assertIn(
            "REVIEW-{0}-R4".format(TASK),
            [item["trigger_review"] for item in accepted
             if item.get("kind") == "boundary"], accepted)
        violations, _d, _s = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])
        self.assertFalse(
            [item for item in violations
             if "触发轮没有通过核验" in item.get("reason", "")
             or "字段非法" in item.get("reason", "")],
            violations)

    def test_k4_4_normal_task_sequence_switch_then_count_restarts(self):
        from checks import review_domain
        _prepare_project(self.root)
        self._start_gate6(self.root)
        gov = self.gov
        for round_n in (0, 1, 2):
            summary = _register(
                self.root, round_n=round_n, result="NEEDS_CHANGE",
                gate_id="G6", unit_id=TASK, reviewer="Code Reviewer")
            self.assertNotIn("error", summary, summary)
        limit = _register(
            self.root, round_n=3, result="NEEDS_CHANGE",
            gate_id="G6", unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", limit, limit)
        guidance = limit.get("next_round_guidance") or ""
        self.assertIn("evidence-append --type 换路径", guidance)
        _payload, row_id = self._execute_task_guidance(
            self.root, guidance, "REVIEW-{0}-R3".format(TASK))
        violations, _d, _s = review_domain._review_limit_path_face(
            gov, task_ids=[TASK])
        self.assertFalse(
            [item for item in violations
             if "触发轮没有通过核验" in item.get("reason", "")
             or "字段非法" in item.get("reason", "")],
            violations)
        next_round = _register(
            self.root, round_n=4, result="NEEDS_CHANGE",
            gate_id="G6", unit_id=TASK, reviewer="Code Reviewer")
        self.assertNotIn("error", next_round, next_round)
        window = next_round["path_window"]
        self.assertEqual("task", window.get("line"), window)
        self.assertEqual("ok", window.get("state"), window)
        self.assertEqual(1, window.get("nc"), window)
        self.assertEqual(1, window.get("switches"), window)


class Round6ReworkTests(Fix717TestCase):
    """Review round 6 rework: M6-01/M6-02/N6-01/N6-02."""

    def _start_gate(self, root, unit_id=TASK, gate="G6", task=None,
                    tier="inner"):
        loop_workflow.start(
            root, unit_id=unit_id, task=task or unit_id, tier=tier,
            gate=gate, goal="Deliver " + unit_id,
            acceptance="The specified behavior is observed")

    def _parked_entry(self, gate="G6"):
        line = "{0}:{1}".format(TASK, gate)
        return {
            line: {
                "trigger_id": "park-token",
                "parked_at": "2026-12-27T00:00:00",
                "handoff": {
                    "trigger_id": "park-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _unit_goal_face(self, root, unit_id=TASK):
        import governance_readers
        status = governance_readers.loop_state(root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == unit_id)
        return (unit.get("review_line") or {}).get("goal") or {}

    def _assert_three_entries_unverified(self, root, gov, expected_field,
                                         expected_tokens=()):
        state = review_record.goal_line_parked_state(gov, TASK, "G6")
        self.assertEqual("unverified", state.get("state"), state)
        detail = str(state.get("detail") or "")
        self.assertIn("goal artifact shape invalid", detail)
        self.assertIn(expected_field, detail)
        for token in expected_tokens:
            self.assertIn(token, detail)
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("command_refused",
                         refused.get("code") or refused.get("status"), refused)
        self.assertEqual("line_parked_unverified",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        self.assertIn(expected_field, str(refused.get("error") or ""))
        face = self._unit_goal_face(root)
        self.assertEqual("unverified", face.get("state"), face)
        self.assertIn(expected_field, str(face.get("detail") or ""))
        cli_status = _loop_status(root)
        cli_unit = next(item for item in cli_status["units"]
                        if item["flow_unit_id"] == TASK)
        cli_face = (cli_unit.get("review_line") or {}).get("goal") or {}
        self.assertEqual("unverified", cli_face.get("state"), cli_face)
        self.assertIn(expected_field, str(cli_face.get("detail") or ""))
        ledger = gov / "authority-ledger" / "events.jsonl"
        evidence = gov / "evidence-log.md"
        ledger_before = ledger.read_bytes() if ledger.exists() else None
        evidence_before = evidence.read_bytes()
        summary = _register(
            root, round_n=0, result="BLOCKED", gate_id="G6",
            unit_id=TASK, reviewer="Code Reviewer")
        self.assertIn("error", summary, summary)
        self.assertEqual("command_refused",
                         summary.get("code") or summary.get("status"), summary)
        self.assertEqual("line_parked_unverified",
                         (summary.get("details") or {}).get("cause_key"),
                         summary)
        self.assertIn(expected_field, str(summary.get("error") or ""))
        ledger_after = ledger.read_bytes() if ledger.exists() else None
        self.assertEqual(ledger_before, ledger_after)
        self.assertEqual(evidence_before, evidence.read_bytes())
        self.assertEqual(
            [], list(gov.glob("review-*R0*.md")),
            "a refused registration must not write a review receipt")

    def test_m6_01_recorded_at_invalid_types_three_entries(self):
        for label, value in (("object", {"invalid": True}),
                             ("array", [1])):
            with self.subTest(kind=label):
                root = self.root / ("m601-" + label)
                root.mkdir()
                _prepare_project(root)
                self._start_gate(root)
                gov = Path(root) / ".governance"
                _write_goal_artifact(
                    root, path_state={
                        "line_parked": self._parked_entry(),
                        "line_paths": {
                            TASK + ":G6": [{
                                "path_id": "p1",
                                "recorded_at": value}]}})
                self._assert_three_entries_unverified(
                    root, gov, "recorded_at",
                    expected_tokens=(TASK + ":G6", "[0]"))

    def test_m6_01_other_consumed_fields_validated(self):
        cases = (
            ("parked",
             {"line_parked": self._parked_entry(), "parked": "yes"},
             "path_state.parked", ()),
            ("switch-pending",
             {"line_parked": self._parked_entry(),
              "switch_pending": "yes"},
             "path_state.switch_pending", ()),
            ("trigger-review",
             {"line_parked": self._parked_entry(),
              "line_paths": {TASK + ":G6": [{
                  "path_id": "p1",
                  "recorded_at": "2026-12-27T09:00:00",
                  "trigger_review": {"round": 3}}]}},
             "trigger_review", (TASK + ":G6", "[0]")),
            ("line-parked-trigger-id",
             {"line_parked": {
                 TASK + ":G6": {
                     "trigger_id": {"bad": True},
                     "parked_at": "2026-12-27T00:00:00",
                     "handoff": {
                         "trigger_id": "park-token",
                         "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}},
             "trigger_id", ()),
        )
        for label, path_state, field, tokens in cases:
            with self.subTest(case=label):
                root = self.root / ("m601-other-" + label)
                root.mkdir()
                _prepare_project(root)
                self._start_gate(root)
                gov = Path(root) / ".governance"
                _write_goal_artifact(root, path_state=path_state)
                self._assert_three_entries_unverified(
                    root, gov, field, expected_tokens=tokens)

    def test_m6_01_recorded_at_positive_controls(self):
        cases = (
            ("later", "2026-12-27T09:00:00", "open"),
            ("equal", "2026-12-27T00:00:00", "parked"),
            ("earlier", "2026-12-26T23:59:59", "parked"),
            ("missing", None, "parked"),
        )
        for label, recorded_at, expected in cases:
            with self.subTest(case=label):
                root = self.root / ("m601-pos-" + label)
                root.mkdir()
                _prepare_project(root)
                self._start_gate(root)
                gov = Path(root) / ".governance"
                record = {"path_id": "p1"}
                if recorded_at is not None:
                    record["recorded_at"] = recorded_at
                _write_goal_artifact(
                    root, path_state={
                        "line_parked": self._parked_entry(),
                        "line_paths": {TASK + ":G6": [record]}})
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual(expected, state.get("state"), state)
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                face = self._unit_goal_face(root)
                if expected == "open":
                    self.assertIsNone(refused, refused)
                    self.assertEqual("see goal-bridge",
                                     face.get("state"), face)
                    summary = _register(
                        root, round_n=0, result="NEEDS_CHANGE",
                        gate_id="G6", unit_id=TASK,
                        reviewer="Code Reviewer")
                    self.assertNotIn("error", summary, summary)
                    self.assertEqual("ok",
                                     summary["path_window"].get("state"),
                                     summary["path_window"])
                else:
                    self.assertIsNotNone(refused, refused)
                    self.assertEqual(
                        "line_parked",
                        (refused.get("details") or {}).get("cause_key"),
                        refused)
                    self.assertEqual("parked", face.get("state"), face)
                    summary = _register(
                        root, round_n=0, result="BLOCKED",
                        gate_id="G6", unit_id=TASK,
                        reviewer="Code Reviewer")
                    self.assertIn("error", summary, summary)
                    self.assertEqual(
                        "line_parked",
                        (summary.get("details") or {}).get("cause_key"),
                        summary)

    def _seed_window_ledger(self, root, task_id, boundary_round=None):
        gov = Path(root) / ".governance"
        _prepare_project(root)
        path_state = {}
        if boundary_round is not None:
            path_state["line_paths"] = {
                task_id + ":G6": [{
                    "path_id": "p1",
                    "trigger_review": "REVIEW-{0}-R{1}".format(
                        task_id, boundary_round),
                    "recorded_at": "2026-12-27T00:00:00"}]}
        _write_goal_artifact(root, task_ref=task_id, path_state=path_state)
        for round_n in range(4):
            _seed_review_event_on(
                gov, task_id, round_n, "NEEDS_CHANGE", gate="G6")
        return gov

    def test_m6_02_window_uses_caller_snapshot_all_contracts(self):
        import goal_bridge as gb
        cases = (
            ("task", TASK, TASK, "task", "ok"),
            ("alias", "FIX-690", "FIX-690.c3m", "alias", "ok"),
            ("third", "FIX-690.c3m", "FIX-690.c3m", "third",
             "not_applicable"),
        )
        for label, task_id, raw_task_id, contract, face_state in cases:
            with self.subTest(case=label):
                root = self.root / ("m602-" + label)
                root.mkdir()
                gov = self._seed_window_ledger(root, task_id,
                                               boundary_round=3)
                snapshot = review_record._goal_line_snapshot(gov, task_id)
                captured = []
                scan_calls = []
                original_line_records = gb.line_path_records

                def spy(*args, **kwargs):
                    captured.append(kwargs.get("snapshot"))
                    return original_line_records(*args, **kwargs)

                # Sequential different-result stub: a second read in this
                # window judgment would return a different snapshot (empty
                # artifacts) and be observable in both the call count and
                # the captured object identity.
                def different_scan(*args, **kwargs):
                    scan_calls.append((args, kwargs))
                    return {
                        "status": "ok",
                        "directory": str(gov / "goal-bridge"),
                        "artifacts": [],
                        "unreadable": [],
                        "detail": "",
                        "path": "",
                        "field": "",
                    }

                with mock.patch.object(gb, "line_path_records",
                                       side_effect=spy), \
                        mock.patch.object(
                            gb, "_scan_task_artifacts",
                            side_effect=different_scan), \
                        mock.patch.object(
                            review_record, "_goal_line_snapshot",
                            side_effect=AssertionError(
                                "fallback snapshot read in window")):
                    face, window = review_record._path_window_output(
                        evidence_dir=gov, task_id=task_id,
                        raw_task_id=raw_task_id, task_contract=contract,
                        line_gate="G6", round_n=4,
                        result_norm="NEEDS_CHANGE", limit=3,
                        snapshot=snapshot)
                self.assertEqual(face_state, face.get("state"), face)
                self.assertEqual([], scan_calls)
                self.assertEqual(1, len(captured), captured)
                self.assertIs(snapshot, captured[0])
                self.assertTrue((window or {}).get("ok"), window)
                self.assertEqual(0, window.get("nc"), window)
                self.assertEqual(3, window.get("window_start"), window)
                if contract != "third":
                    self.assertEqual("goal:G6", face.get("line"), face)
                    self.assertEqual(1, face.get("nc"), face)
                    self.assertEqual(1, face.get("switches"), face)
                else:
                    self.assertEqual("alias:" + raw_task_id,
                                     face.get("line"), face)

    def test_m6_02_third_input_limit_guidance_uses_snapshot(self):
        import goal_bridge as gb
        root = self.root / "m602-third-register"
        root.mkdir()
        _prepare_project(root)
        self._start_gate(root, unit_id="FIX-690.c3m", gate="G6")
        gov = Path(root) / ".governance"
        for round_n in range(3):
            _seed_review_event_on(
                gov, "FIX-690.c3m", round_n, "NEEDS_CHANGE", gate="G6")
        original_window = review_record._path_window_output

        def window_with_no_second_read(*args, **kwargs):
            # Guard only the window judgment's own read: the pre-commit
            # snapshot and post-commit guidance stages are separate
            # transactions and may legitimately read again.
            with mock.patch.object(
                    gb, "_scan_task_artifacts",
                    side_effect=AssertionError(
                        "second shared read in third window")):
                return original_window(*args, **kwargs)

        with mock.patch.object(
                review_record, "_path_window_output",
                side_effect=window_with_no_second_read):
            summary = _register(
                root, task_id="FIX-690.c3m", round_n=3,
                result="NEEDS_CHANGE", gate_id="G6",
                unit_id="FIX-690.c3m", reviewer="Code Reviewer")
        self.assertNotIn("error", summary, summary)
        self.assertEqual("not_applicable",
                         summary["path_window"].get("state"),
                         summary["path_window"])
        guidance = summary.get("next_round_guidance") or ""
        self.assertIn("PREFIX-NNN", guidance)
        self.assertIn("FIX-690.c3m", guidance)

    def test_n6_01_loop_state_shared_snapshot_and_refresh(self):
        import governance_readers
        root = self.root / "n601-status"
        root.mkdir()
        _prepare_project(root)
        self._start_gate(root, unit_id=TASK, gate="G6", task=TASK)
        self._start_gate(root, unit_id=TASK + "-b", gate="G2", task=TASK,
                         tier="setup")
        gov = Path(root) / ".governance"
        _write_goal_artifact(
            root, task_ref=TASK,
            path_state={"line_parked": self._parked_entry("G6")})
        original_snapshot = review_record._goal_line_snapshot
        calls = []
        snapshots = []

        def spy(gov_dir, task_id):
            result = original_snapshot(gov_dir, task_id)
            calls.append(task_id)
            snapshots.append(result)
            return result

        with mock.patch.object(review_record, "_goal_line_snapshot",
                               side_effect=spy):
            status = governance_readers.loop_state(root)
            self.assertEqual([TASK], calls)
            faces = {}
            for unit in status["units"]:
                unit_id = unit["flow_unit_id"]
                faces[unit_id] = (
                    (unit.get("review_line") or {}).get("goal") or {})
            self.assertEqual("parked", faces[TASK].get("state"),
                             faces[TASK])
            self.assertEqual("see goal-bridge",
                             faces[TASK + "-b"].get("state"),
                             faces[TASK + "-b"])
            _write_goal_artifact(
                root, task_ref=TASK,
                path_state={"line_parked": self._parked_entry("G2")})
            status2 = governance_readers.loop_state(root)
            self.assertEqual([TASK, TASK], calls)
            self.assertEqual(2, len(snapshots))
            self.assertIsNot(snapshots[0], snapshots[1])
            faces2 = {}
            for unit in status2["units"]:
                unit_id = unit["flow_unit_id"]
                faces2[unit_id] = (
                    (unit.get("review_line") or {}).get("goal") or {})
            self.assertEqual("see goal-bridge",
                             faces2[TASK].get("state"), faces2[TASK])
            self.assertEqual("parked",
                             faces2[TASK + "-b"].get("state"),
                             faces2[TASK + "-b"])


class Round7ReworkTests(Fix717TestCase):
    """Review round 7 rework: K5-K9 (M7-01, M7-02, N7-01)."""

    def _start_gate6(self, root, unit_id=TASK, gate="G6"):
        loop_workflow.start(
            root, unit_id=unit_id, task=unit_id, tier="inner", gate=gate,
            goal="Deliver " + unit_id,
            acceptance="The specified behavior is observed")

    def _parked_entry(self, gate="G6", parked_at="2026-12-27T00:00:00"):
        line = "{0}:{1}".format(TASK, gate)
        return {
            line: {
                "trigger_id": "park-token",
                "parked_at": parked_at,
                "handoff": {
                    "trigger_id": "park-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _goal_face_cli(self, root, unit_id=TASK):
        status = _loop_status(root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == unit_id)
        return (unit.get("review_line") or {}).get("goal") or {}

    def _assert_refused_three_entries(self, root, gov, expected_field,
                                      expected_tokens=(), *,
                                      artifact_path=None):
        state = review_record.goal_line_parked_state(gov, TASK, "G6")
        self.assertEqual("unverified", state.get("state"), state)
        detail = str(state.get("detail") or "")
        self.assertIn(expected_field, detail)
        if artifact_path is not None:
            self.assertIn(str(artifact_path), detail)
        for token in expected_tokens:
            self.assertIn(token, detail)
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("command_refused",
                         refused.get("code") or refused.get("status"), refused)
        self.assertEqual("line_parked_unverified",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        self.assertIn(expected_field, str(refused.get("error") or ""))
        face = self._goal_face_cli(root)
        self.assertEqual("unverified", face.get("state"), face)
        self.assertIn(expected_field, str(face.get("detail") or ""))
        ledger = gov / "authority-ledger" / "events.jsonl"
        evidence = gov / "evidence-log.md"
        ledger_before = ledger.read_bytes() if ledger.exists() else None
        evidence_before = evidence.read_bytes()
        summary = _register(
            root, round_n=0, result="BLOCKED", gate_id="G6",
            unit_id=TASK, reviewer="Code Reviewer")
        self.assertIn("error", summary, summary)
        self.assertEqual("command_refused",
                         summary.get("code") or summary.get("status"), summary)
        self.assertEqual("line_parked_unverified",
                         (summary.get("details") or {}).get("cause_key"),
                         summary)
        self.assertIn(expected_field, str(summary.get("error") or ""))
        ledger_after = ledger.read_bytes() if ledger.exists() else None
        self.assertEqual(ledger_before, ledger_after)
        self.assertEqual(evidence_before, evidence.read_bytes())
        self.assertEqual([], list(gov.glob("review-*R0*.md")))

    def _time_project(self, root, *, parked_at, recorded_at,
                      include_parked_at=True):
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        entry = self._parked_entry(parked_at=parked_at)[TASK + ":G6"]
        if not include_parked_at:
            entry.pop("parked_at", None)
        record = {"path_id": "p1"}
        if recorded_at is not None:
            record["recorded_at"] = recorded_at
        artifact_path, _artifact = _write_goal_artifact(
            root, path_state={
                "line_parked": {TASK + ":G6": entry},
                "line_paths": {TASK + ":G6": [record]}})
        return gov, artifact_path

    def test_m7_01_invalid_time_strings_three_entries(self):
        for label, value in (("not-a-time", "not-a-time"),
                             ("empty", ""),
                             ("date-only", "2026-12-27")):
            with self.subTest(case=label):
                root = self.root / ("m701-invalid-" + label)
                root.mkdir()
                gov, artifact_path = self._time_project(
                    root, parked_at="2026-12-27T00:00:00",
                    recorded_at=value)
                self._assert_refused_three_entries(
                    root, gov, "recorded_at",
                    expected_tokens=(TASK + ":G6", "[0]"),
                    artifact_path=artifact_path)

    def test_m7_01_invalid_parked_at_both_directions(self):
        for label, value in (("not-a-time", "not-a-time"),
                             ("empty", ""),
                             ("date-only", "2026-12-27")):
            with self.subTest(case="parked-" + label):
                root = self.root / ("m701-parked-" + label)
                root.mkdir()
                gov, artifact_path = self._time_project(
                    root, parked_at=value,
                    recorded_at="2026-12-27T09:00:00")
                self._assert_refused_three_entries(
                    root, gov, "parked_at",
                    expected_tokens=(TASK + ":G6",),
                    artifact_path=artifact_path)
        # Missing parked_at cannot prove recovery order either.
        with self.subTest(case="parked-missing"):
            root = self.root / "m701-parked-missing"
            root.mkdir()
            gov, artifact_path = self._time_project(
                root, parked_at="2026-12-27T00:00:00",
                recorded_at="2026-12-27T09:00:00",
                include_parked_at=False)
            self._assert_refused_three_entries(
                root, gov, "parked_at",
                expected_tokens=(TASK + ":G6",),
                artifact_path=artifact_path)

    def test_m7_01_valid_time_formats_positive(self):
        cases = (
            ("naive-later", "2026-12-27T00:00:00",
             "2026-12-27T09:00:00", "open"),
            ("offset-later", "2026-12-27T00:00:00+08:00",
             "2026-12-27T01:00:00+08:00", "open"),
            ("offset-equal-z", "2026-12-27T00:00:00+08:00",
             "2026-12-26T16:00:00Z", "parked"),
            ("offset-earlier", "2026-12-27T00:00:00+08:00",
             "2026-12-26T15:59:59Z", "parked"),
            ("precision-later", "2026-12-27T00:00:00",
             "2026-12-27T00:00:00.500000", "open"),
            ("missing-recorded-at", "2026-12-27T00:00:00",
             None, "parked"),
        )
        for label, parked_at, recorded_at, expected in cases:
            with self.subTest(case=label):
                root = self.root / ("m701-pos-" + label)
                root.mkdir()
                gov, _artifact_path = self._time_project(
                    root, parked_at=parked_at, recorded_at=recorded_at)
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual(expected, state.get("state"), state)
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                face = self._goal_face_cli(root)
                if expected == "open":
                    self.assertIsNone(refused, refused)
                    self.assertEqual("see goal-bridge",
                                     face.get("state"), face)
                else:
                    self.assertIsNotNone(refused, refused)
                    self.assertEqual(
                        "line_parked",
                        (refused.get("details") or {}).get("cause_key"),
                        refused)
                    self.assertEqual("parked", face.get("state"), face)

    def test_m7_02_tree_stop_status_shape_and_positive_controls(self):
        for label, value in (("array", ["PENDING"]),
                             ("object", {"state": "PENDING"})):
            with self.subTest(case="invalid-" + label):
                root = self.root / ("m702-invalid-" + label)
                root.mkdir()
                _prepare_project(root)
                self._start_gate6(root)
                gov = Path(root) / ".governance"
                artifact_path, _artifact = _write_goal_artifact(
                    root, tree_stop={"status": value},
                    path_state={"line_parked": self._parked_entry()})
                scan = gb._scan_task_artifacts(gov, TASK)
                self.assertEqual("shape_invalid", scan.get("status"), scan)
                self.assertEqual("tree_stop.status", scan.get("field"), scan)
                self.assertIn(str(artifact_path), str(scan.get("detail") or ""))
                self.assertIn("tree_stop.status",
                              str(scan.get("detail") or ""))
                self._assert_refused_three_entries(
                    root, gov, "tree_stop.status",
                    artifact_path=artifact_path)
        for label, value, pending in (
                ("pending", "PENDING", True),
                ("settled", "SETTLED", False),
                ("missing", None, False)):
            with self.subTest(case="positive-" + label):
                root = self.root / ("m702-pos-" + label)
                root.mkdir()
                _prepare_project(root)
                self._start_gate6(root)
                gov = Path(root) / ".governance"
                extra = {} if value is None else {"tree_stop": {"status": value}}
                _write_goal_artifact(
                    root, path_state={"line_parked": self._parked_entry()},
                    **extra)
                state = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual("parked", state.get("state"), state)
                self.assertEqual(pending, state.get("tree_stop_pending"),
                                 state)
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                self.assertIsNotNone(refused, refused)
                self.assertEqual(
                    "line_parked",
                    (refused.get("details") or {}).get("cause_key"), refused)
                face = self._goal_face_cli(root)
                self.assertEqual("parked", face.get("state"), face)
                self.assertEqual(pending, face.get("tree_stop_pending"),
                                 face)

    def _seed_window_ledger(self, root, task_id, boundary_round=3):
        gov = Path(root) / ".governance"
        _prepare_project(root)
        _write_goal_artifact(
            root, task_ref=task_id, path_state={
                "line_paths": {
                    task_id + ":G6": [{
                        "path_id": "p1",
                        "trigger_review": "REVIEW-{0}-R{1}".format(
                            task_id, boundary_round),
                        "recorded_at": "2026-12-27T00:00:00"}]}})
        for round_n in range(4):
            _seed_review_event_on(
                gov, task_id, round_n, "NEEDS_CHANGE", gate="G6")
        return gov

    def test_n7_01_window_no_snapshot_single_read_and_failure(self):
        import goal_bridge as gb
        cases = (
            ("task", TASK, TASK, "task", "ok"),
            ("alias", "FIX-690", "FIX-690.c3m", "alias", "ok"),
            ("third", "FIX-690.c3m", "FIX-690.c3m", "third",
             "not_applicable"),
        )
        for label, task_id, raw_task_id, contract, face_state in cases:
            with self.subTest(case=label):
                root = self.root / ("n701-" + label)
                root.mkdir()
                gov = self._seed_window_ledger(root, task_id)
                original_snapshot = review_record._goal_line_snapshot
                snapshot_calls = []
                snapshots = []

                def snapshot_spy(gov_dir, tid):
                    result = original_snapshot(gov_dir, tid)
                    snapshot_calls.append((gov_dir, tid))
                    snapshots.append(result)
                    return result

                captured = []
                original_line_records = gb.line_path_records

                def line_records_spy(*args, **kwargs):
                    captured.append(kwargs.get("snapshot"))
                    return original_line_records(*args, **kwargs)

                with mock.patch.object(
                        review_record, "_goal_line_snapshot",
                        side_effect=snapshot_spy), \
                        mock.patch.object(
                            gb, "line_path_records",
                            side_effect=line_records_spy):
                    face, window = review_record._path_window_output(
                        evidence_dir=gov, task_id=task_id,
                        raw_task_id=raw_task_id, task_contract=contract,
                        line_gate="G6", round_n=4,
                        result_norm="NEEDS_CHANGE", limit=3)
                self.assertEqual(1, len(snapshot_calls), snapshot_calls)
                self.assertEqual(face_state, face.get("state"), face)
                self.assertEqual(1, len(captured), captured)
                self.assertIs(snapshots[0], captured[0])
                self.assertTrue((window or {}).get("ok"), window)
                self.assertEqual(0, window.get("nc"), window)
                self.assertEqual(3, window.get("window_start"), window)
        # A failed snapshot produces an internal no-conclusion window.
        root = self.root / "n701-failure"
        root.mkdir()
        gov = self._seed_window_ledger(root, TASK)
        failed = {
            "status": "enumeration_failed",
            "directory": str(gov / "goal-bridge"),
            "artifacts": [], "unreadable": [],
            "detail": "fixture snapshot unreadable",
            "path": "", "field": "",
        }
        captured = []
        with mock.patch.object(
                review_record, "_goal_line_snapshot", return_value=failed), \
                mock.patch.object(
                    gb, "line_path_records",
                    side_effect=lambda *a, **k: captured.append(k)):
            face, window = review_record._path_window_output(
                evidence_dir=gov, task_id=TASK, raw_task_id=TASK,
                task_contract="task", line_gate="G6", round_n=4,
                result_norm="NEEDS_CHANGE", limit=3)
        self.assertEqual("no_conclusion", face.get("state"), face)
        self.assertFalse((window or {}).get("ok"), window)
        self.assertIn("fixture snapshot unreadable",
                      str((window or {}).get("detail") or ""))
        self.assertEqual([], captured)

    def test_k6_typed_accessors_fail_closed_direct_snapshot(self):
        root = self.root / "k6-direct"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        artifact_path, artifact = _write_goal_artifact(root)
        def make_snapshot(data):
            return {
                "status": "ok",
                "directory": str(gov / "goal-bridge"),
                "artifacts": [(artifact_path, data)],
                "unreadable": [], "detail": "", "path": "", "field": "",
            }

        # goal_line_parked_state consumes tree_stop.status through the API.
        parked_data = json.loads(json.dumps(artifact))
        parked_data["path_state"]["line_parked"] = self._parked_entry()
        parked_data["tree_stop"] = {"status": ["PENDING"]}
        state = review_record.goal_line_parked_state(
            gov, TASK, "G6", snapshot=make_snapshot(parked_data))
        self.assertEqual("unverified", state.get("state"), state)
        self.assertIn(str(artifact_path), str(state.get("detail") or ""))
        self.assertIn("tree_stop.status", str(state.get("detail") or ""))

        # _line_marker_state consumes line_pending trigger fields through API.
        # N8-01: use the artifact's REAL goal_id and establish a legal pending
        # control for that same goal before the invalid marker subcases.  The
        # old TASK-as-goal_id calls returned unverified on the goal mismatch
        # before reading any marker field.
        real_goal_id = artifact["goal_id"]
        legal_marker = {
            "trigger_id": "tid",
            "trigger_review": "REVIEW-{0}-R3".format(TASK)}
        legal_data = json.loads(json.dumps(artifact))
        legal_data["path_state"]["line_pending"] = {
            TASK + ":G6": legal_marker}
        marker = review_record._line_marker_state(
            real_goal_id, TASK, "G6", governance_dir=gov,
            snapshot=make_snapshot(legal_data))
        self.assertEqual(("pending", "tid", "REVIEW-{0}-R3".format(TASK)),
                         marker)
        marker_cases = (
            ("trigger_id_object",
             {"trigger_id": {"bad": True},
              "trigger_review": "REVIEW-{0}-R3".format(TASK)}),
            ("trigger_review_object",
             {"trigger_id": "tid", "trigger_review": {"bad": True}}),
            ("entry_not_object", "not-an-object"),
        )
        for case_name, marker_entry in marker_cases:
            with self.subTest(case=case_name):
                marker_data = json.loads(json.dumps(artifact))
                marker_data["path_state"]["line_pending"] = {
                    TASK + ":G6": marker_entry}
                marker = review_record._line_marker_state(
                    real_goal_id, TASK, "G6", governance_dir=gov,
                    snapshot=make_snapshot(marker_data))
                self.assertEqual("unverified", marker[0], marker)

        parked_at_data = json.loads(json.dumps(artifact))
        parked_at_data["path_state"]["line_parked"] = {
            TASK + ":G6": {"trigger_id": "t",
                           "parked_at": {"bad": True},
                           "handoff": {"trigger_id": "t",
                                       "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}
        state = review_record.goal_line_parked_state(
            gov, TASK, "G6", snapshot=make_snapshot(parked_at_data))
        self.assertEqual("unverified", state.get("state"), state)
        self.assertIn("parked_at", str(state.get("detail") or ""))

        pending_trigger_data = json.loads(json.dumps(artifact))
        pending_trigger_data["path_state"]["line_parked"] = self._parked_entry()
        pending_trigger_data["path_state"]["pending_switch"] = {
            "trigger_id": {"bad": True}}
        pending_trigger_data["path_state"]["switch_pending"] = True
        state = review_record.goal_line_parked_state(
            gov, TASK, "G6", snapshot=make_snapshot(pending_trigger_data))
        self.assertEqual("unverified", state.get("state"), state)
        self.assertIn("pending_switch.trigger_id",
                      str(state.get("detail") or ""))

        usable = review_record._usable_goal_line(
            TASK, governance_dir=gov, snapshot=make_snapshot(artifact))
        self.assertEqual(("ok", "goal-fix717"), usable)
        bad_state = json.loads(json.dumps(artifact))
        bad_state["state"] = 7
        self.assertEqual(
            ("unreadable", None),
            review_record._usable_goal_line(
                TASK, governance_dir=gov, snapshot=make_snapshot(bad_state)))

        # _path_window_output consumes record.trigger_review through API.
        window_data = json.loads(json.dumps(artifact))
        window_data["path_state"]["line_paths"] = {
            TASK + ":G6": [{"path_id": "p1",
                            "trigger_review": {"bad": True},
                            "recorded_at": "2026-12-27T09:00:00"}]}
        face, window = review_record._path_window_output(
            evidence_dir=gov, task_id=TASK, raw_task_id=TASK,
            task_contract="task", line_gate="G6", round_n=4,
            result_norm="NEEDS_CHANGE", limit=3,
            snapshot=make_snapshot(window_data))
        self.assertEqual("no_conclusion", face.get("state"), face)
        self.assertFalse((window or {}).get("ok"), window)
        self.assertIn("trigger_review", str((window or {}).get("detail") or ""))


    def test_k5_shape_fields_rejected_with_locations(self):
        root = self.root / "k5-shape"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        key = TASK + ":G6"
        base_state = _default_path_state()
        base_state["paths"][0].update({
            "stagnation_evidence": "", "ended_reason": None,
            "work_rounds": 0, "accepted_results": 0})
        base_state["pending_switch"] = {"trigger_id": "pending-token"}
        base_state["handoff"] = {"trigger_id": "handoff-token"}
        base_state["line_parked"] = self._parked_entry()
        base_state["line_paths"] = {key: [{
            "path_id": "p1", "line_key": key, "switch_type": "narrow-step",
            "idea": "try smaller", "stagnation_evidence": "",
            "unresolved_findings": "finding", "trigger_id": "tid",
            "trigger_review": "REVIEW-{0}-R3".format(TASK),
            "recorded_at": "2026-12-27T09:00:00",
            "trigger_reason": "review_segment_limit",
            "attempted_paths": []}]}
        base_state["line_path_history"] = {key: [{
            "path_id": "p0", "line_key": key, "switch_type": "narrow-step",
            "idea": "earlier", "stagnation_evidence": "",
            "unresolved_findings": "finding", "trigger_id": "tid0",
            "trigger_review": "REVIEW-{0}-R1".format(TASK),
            "recorded_at": "2026-12-27T00:00:00",
            "trigger_reason": "review_segment_limit",
            "attempted_paths": []}]}
        base_state["line_switch_index"] = {key: 1}
        artifact_path, base_artifact = _write_goal_artifact(
            root, tree_stop={"status": "PENDING"}, path_state=base_state)
        record_base = "path_state.line_paths[{0!r}][0]".format(key)
        history_base = "path_state.line_path_history[{0!r}][0]".format(key)
        parked_base = "path_state.line_parked[{0!r}]".format(key)
        cases = [
            ("state", "state", lambda d: d.__setitem__("state", 7)),
            ("goal_id", "goal_id", lambda d: d.__setitem__("goal_id", 7)),
            ("revision", "revision", lambda d: d.__setitem__("revision", "1")),
            ("tree_stop", "tree_stop", lambda d: d.__setitem__("tree_stop", [])),
            ("tree_stop.status", "tree_stop.status",
             lambda d: d["tree_stop"].__setitem__("status", [])),
            ("path_state", "path_state",
             lambda d: d.__setitem__("path_state", [])),
            ("current_path_id", "path_state.current_path_id",
             lambda d: d["path_state"].__setitem__("current_path_id", 7)),
            ("paths", "path_state.paths",
             lambda d: d["path_state"].__setitem__("paths", {})),
            ("paths.item", "path_state.paths[0]",
             lambda d: d["path_state"]["paths"].__setitem__(0, 7)),
            ("paths.path_id", "path_state.paths[0].path_id",
             lambda d: d["path_state"]["paths"][0].__setitem__("path_id", 7)),
            ("paths.switch_type", "path_state.paths[0].switch_type",
             lambda d: d["path_state"]["paths"][0].__setitem__("switch_type", 7)),
            ("paths.idea", "path_state.paths[0].idea",
             lambda d: d["path_state"]["paths"][0].__setitem__("idea", 7)),
            ("paths.work_rounds", "path_state.paths[0].work_rounds",
             lambda d: d["path_state"]["paths"][0].__setitem__("work_rounds", "0")),
            ("paths.accepted_results", "path_state.paths[0].accepted_results",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "accepted_results", "0")),
            ("paths.ended_reason", "path_state.paths[0].ended_reason",
             lambda d: d["path_state"]["paths"][0].__setitem__("ended_reason", 7)),
            ("paths.stagnation_evidence",
             "path_state.paths[0].stagnation_evidence",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "stagnation_evidence", 7)),
            ("pending_switch", "path_state.pending_switch",
             lambda d: d["path_state"].__setitem__("pending_switch", [])),
            ("pending_switch.trigger_id",
             "path_state.pending_switch.trigger_id",
             lambda d: d["path_state"]["pending_switch"].__setitem__(
                 "trigger_id", 7)),
            ("handoff", "path_state.handoff",
             lambda d: d["path_state"].__setitem__("handoff", [])),
            ("handoff.trigger_id", "path_state.handoff.trigger_id",
             lambda d: d["path_state"]["handoff"].__setitem__("trigger_id", 7)),
            ("parked", "path_state.parked",
             lambda d: d["path_state"].__setitem__("parked", "yes")),
            ("switch_pending", "path_state.switch_pending",
             lambda d: d["path_state"].__setitem__("switch_pending", "yes")),
            ("line_parked", "path_state.line_parked",
             lambda d: d["path_state"].__setitem__("line_parked", [])),
            ("line_parked.entry", parked_base,
             lambda d: d["path_state"]["line_parked"].__setitem__(key, 7)),
            ("line_parked.trigger_id", parked_base + ".trigger_id",
             lambda d: d["path_state"]["line_parked"][key].__setitem__(
                 "trigger_id", 7)),
            ("line_parked.trigger_review", parked_base + ".trigger_review",
             lambda d: d["path_state"]["line_parked"][key].__setitem__(
                 "trigger_review", 7)),
            ("line_parked.handoff", parked_base + ".handoff",
             lambda d: d["path_state"]["line_parked"][key].__setitem__(
                 "handoff", [])),
            ("line_parked.handoff.trigger_id",
             parked_base + ".handoff.trigger_id",
             lambda d: d["path_state"]["line_parked"][key]["handoff"]
             .__setitem__("trigger_id", 7)),
            ("line_parked.handoff.trigger_review",
             parked_base + ".handoff.trigger_review",
             lambda d: d["path_state"]["line_parked"][key]["handoff"]
             .__setitem__("trigger_review", 7)),
            ("line_parked.parked_at", parked_base + ".parked_at",
             lambda d: d["path_state"]["line_parked"][key].__setitem__(
                 "parked_at", 7)),
            ("line_paths", "path_state.line_paths",
             lambda d: d["path_state"].__setitem__("line_paths", [])),
            ("line_paths.entry", "path_state.line_paths[{0!r}]".format(key),
             lambda d: d["path_state"]["line_paths"].__setitem__(key, 7)),
            ("line_paths.record", record_base,
             lambda d: d["path_state"]["line_paths"][key].__setitem__(0, 7)),
            ("record.path_id", record_base + ".path_id",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "path_id", 7)),
            ("record.line_key", record_base + ".line_key",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "line_key", 7)),
            ("record.idea", record_base + ".idea",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "idea", 7)),
            ("record.stagnation_evidence", record_base + ".stagnation_evidence",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "stagnation_evidence", 7)),
            ("record.unresolved_findings",
             record_base + ".unresolved_findings",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "unresolved_findings", 7)),
            ("record.trigger_id", record_base + ".trigger_id",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "trigger_id", 7)),
            ("record.trigger_review", record_base + ".trigger_review",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "trigger_review", 7)),
            ("record.recorded_at", record_base + ".recorded_at",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "recorded_at", 7)),
            ("record.switch_type", record_base + ".switch_type",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "switch_type", 7)),
            ("record.trigger_reason", record_base + ".trigger_reason",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "trigger_reason", 7)),
            ("record.attempted_paths", record_base + ".attempted_paths",
             lambda d: d["path_state"]["line_paths"][key][0].__setitem__(
                 "attempted_paths", {})),
            ("line_path_history.entry",
             "path_state.line_path_history[{0!r}]".format(key),
             lambda d: d["path_state"]["line_path_history"].__setitem__(key, 7)),
            ("line_path_history.record", history_base,
             lambda d: d["path_state"]["line_path_history"][key].__setitem__(0, 7)),
            ("line_path_history.trigger_review",
             history_base + ".trigger_review",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "trigger_review", 7)),
            ("line_path_history.path_id", history_base + ".path_id",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "path_id", 7)),
            ("line_path_history.line_key", history_base + ".line_key",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "line_key", 7)),
            ("line_path_history.idea", history_base + ".idea",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "idea", 7)),
            ("line_path_history.stagnation_evidence",
             history_base + ".stagnation_evidence",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "stagnation_evidence", 7)),
            ("line_path_history.unresolved_findings",
             history_base + ".unresolved_findings",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "unresolved_findings", 7)),
            ("line_path_history.trigger_id", history_base + ".trigger_id",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "trigger_id", 7)),
            ("line_path_history.recorded_at", history_base + ".recorded_at",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "recorded_at", 7)),
            ("line_path_history.switch_type", history_base + ".switch_type",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "switch_type", 7)),
            ("line_path_history.trigger_reason",
             history_base + ".trigger_reason",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "trigger_reason", 7)),
            ("line_path_history.attempted_paths",
             history_base + ".attempted_paths",
             lambda d: d["path_state"]["line_path_history"][key][0].__setitem__(
                 "attempted_paths", {})),
            ("line_switch_index", "path_state.line_switch_index",
             lambda d: d["path_state"].__setitem__("line_switch_index", [])),
            ("line_switch_index.value",
             "path_state.line_switch_index[{0!r}]".format(key),
             lambda d: d["path_state"]["line_switch_index"].__setitem__(key, "1")),
        ]
        for label, expected_field, mutate in cases:
            with self.subTest(case=label):
                data = json.loads(json.dumps(base_artifact))
                mutate(data)
                artifact_path.write_text(
                    json.dumps(data), encoding="utf-8")
                scan = gb._scan_task_artifacts(gov, TASK)
                self.assertEqual("shape_invalid", scan.get("status"),
                                 (label, scan))
                self.assertEqual(expected_field, scan.get("field"),
                                 (label, scan))
                detail = str(scan.get("detail") or "")
                self.assertIn(str(artifact_path), detail)
                self.assertIn(expected_field, detail)
        # task_ref is consumed by goal_path_switch_judgment through the
        # typed accessor (the reader only binds artifacts whose task_ref
        # stringifies to the requested task).
        bad_task = json.loads(json.dumps(base_artifact))
        bad_task["task_ref"] = 7
        problem = gb._goal_artifact_shape_problem(bad_task)
        self.assertIsNotNone(problem)
        self.assertEqual("task_ref", problem[0])


    def test_k6_summary_pending_and_parked_fields_fail_closed(self):
        root = self.root / "k6-summary"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        artifact_path, artifact = _write_goal_artifact(root)
        key = TASK + ":G6"
        base_pending = {
            "trigger_id": "tid",
            "trigger_review": "REVIEW-{0}-R3".format(TASK),
            "trigger_source": "review_limit",
            "unresolved_findings": "finding",
            "path_window": {"trigger_review": "REVIEW-{0}-R3".format(TASK),
                            "nc": 3},
        }
        for field, value in (("trigger_source", {"bad": True}),
                             ("unresolved_findings", {"bad": True}),
                             ("path_window", ["bad"])):
            with self.subTest(case="pending-" + field):
                data = json.loads(json.dumps(artifact))
                marker = json.loads(json.dumps(base_pending))
                marker[field] = value
                data["path_state"]["line_pending"] = {key: marker}
                summary = gb._line_review_summary(
                    data, artifact_path=str(artifact_path))
                entry = summary["line_pending"][key]
                self.assertIn("unverified", entry, entry)
                self.assertIn(field, entry["unverified"])
        base_handoff = {
            "trigger_id": "tid",
            "trigger_review": "REVIEW-{0}-R3".format(TASK),
            "trigger_source": "review_limit",
            "unresolved_findings": "finding",
        }
        for field, value in (("trigger_source", {"bad": True}),
                             ("unresolved_findings", {"bad": True})):
            with self.subTest(case="parked-" + field):
                data = json.loads(json.dumps(artifact))
                handoff = json.loads(json.dumps(base_handoff))
                handoff[field] = value
                data["path_state"]["line_parked"] = {
                    key: {"trigger_id": "tid",
                          "parked_at": "2026-12-27T00:00:00",
                          "handoff": handoff}}
                summary = gb._line_review_summary(
                    data, artifact_path=str(artifact_path))
                entry = summary["line_parked"][key]
                self.assertIn("unverified", entry, entry)
                self.assertIn(field, entry["unverified"])


def _ny_local_instants(value):
    """Deterministic US Eastern candidate instants for a naive wall time.

    Tests use this as a seam because the Windows test host carries no IANA
    tzdata; production uses ``datetime.astimezone()`` with no argument at
    the event's own date (see goal_bridge._goal_local_naive_instants).
    """
    from datetime import datetime, timedelta, timezone
    year = value.year
    march = datetime(year, 3, 1)
    start_day = 1 + ((6 - march.weekday()) % 7) + 7
    start = datetime(year, 3, start_day, 2, 0)
    nov = datetime(year, 11, 1)
    end_day = 1 + ((6 - nov.weekday()) % 7)
    end = datetime(year, 11, end_day, 2, 0)
    wall = value.replace(tzinfo=None, fold=0)
    if start <= wall < start + timedelta(hours=1):
        return ()
    if end - timedelta(hours=1) <= wall < end:
        return (
            wall.replace(tzinfo=timezone(timedelta(hours=-4))
                         ).astimezone(timezone.utc),
            wall.replace(tzinfo=timezone(timedelta(hours=-5))
                         ).astimezone(timezone.utc),
        )
    offset = (timedelta(hours=-4)
              if start + timedelta(hours=1) <= wall
              < end - timedelta(hours=1) else timedelta(hours=-5))
    return (wall.replace(tzinfo=timezone(offset)).astimezone(timezone.utc),)


class Round8ReworkTests(Fix717TestCase):
    """Review round 8 rework: M8-01..03, contract diffs, N8-01/N8-02."""

    GOAL_ID = "goal-fix717"

    def _start_gate6(self, root, unit_id=TASK, gate="G6"):
        loop_workflow.start(
            root, unit_id=unit_id, task=unit_id, tier="inner", gate=gate,
            goal="Deliver " + unit_id,
            acceptance="The specified behavior is observed")

    def _parked_entry(self, gate="G6", parked_at="2026-12-27T00:00:00"):
        line = "{0}:{1}".format(TASK, gate)
        return {
            line: {
                "trigger_id": "park-token",
                "parked_at": parked_at,
                "handoff": {
                    "trigger_id": "park-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _write_ny_sitecustomize(self, root):
        import inspect
        site_dir = Path(root) / "_ny_site"
        site_dir.mkdir()
        source = inspect.getsource(_ny_local_instants)
        (site_dir / "sitecustomize.py").write_text(
            "import sys\n"
            "sys.path.insert(0, {0!r})\n"
            "import goal_bridge\n"
            "{1}\n"
            "goal_bridge._goal_local_naive_instants = _ny_local_instants\n"
            .format(str(_INFRA_DIR), source),
            encoding="utf-8")
        return site_dir

    def _run_cli_with_site(self, root, site_dir, *argv):
        env = os.environ.copy()
        old = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (str(site_dir) + os.pathsep + old
                             if old else str(site_dir))
        return subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(root), *argv],
            cwd=str(root), capture_output=True, encoding="utf-8", env=env)

    def _loop_status_with_site(self, root, site_dir, unit_id=None):
        argv = ["loop", "status", "--json"]
        if unit_id:
            argv += ["--unit", unit_id]
        proc = self._run_cli_with_site(root, site_dir, *argv)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def _goal_face_with_site(self, root, site_dir, unit_id=TASK):
        status = self._loop_status_with_site(root, site_dir)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == unit_id)
        return (unit.get("review_line") or {}).get("goal") or {}

    def _time_project(self, root, *, parked_at, recorded_at):
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        entry = self._parked_entry(parked_at=parked_at)[TASK + ":G6"]
        record = {"path_id": "p1", "recorded_at": recorded_at}
        artifact_path, _artifact = _write_goal_artifact(
            root, path_state={
                "line_parked": {TASK + ":G6": entry},
                "line_paths": {TASK + ":G6": [record]}})
        return gov, artifact_path

    def test_m8_01_mixed_timezone_event_date_offsets(self):
        # New York event-date offsets: July UTC-4, December UTC-5.  Both
        # mixed directions cover earlier/equal/later and both seasons;
        # the July equal/later and December cases also fail the old
        # read-time-offset implementation on this UTC+8 host.
        cases = (
            ("naive-recorded-earlier-jul", "2026-07-01T17:00:00Z",
             "2026-07-01T12:00:00", -1, "parked"),
            ("naive-recorded-equal-jul", "2026-07-01T16:00:00Z",
             "2026-07-01T12:00:00", 0, "parked"),
            ("naive-recorded-later-jul", "2026-07-01T10:00:00Z",
             "2026-07-01T12:00:00", 1, "open"),
            ("naive-parked-earlier-jul", "2026-07-01T12:00:00",
             "2026-07-01T15:00:00Z", -1, "parked"),
            ("naive-parked-equal-jul", "2026-07-01T12:00:00",
             "2026-07-01T16:00:00Z", 0, "parked"),
            ("naive-parked-later-jul", "2026-07-01T12:00:00",
             "2026-07-01T17:00:00Z", 1, "open"),
            ("naive-recorded-later-dec", "2026-12-01T10:00:00Z",
             "2026-12-01T12:00:00", 1, "open"),
            ("naive-parked-earlier-dec", "2026-12-01T12:00:00",
             "2026-12-01T16:00:00Z", -1, "parked"),
        )
        with mock.patch.object(gb, "_goal_local_naive_instants",
                               _ny_local_instants, create=True):
            for label, parked_at, recorded_at, sign, state_expected in cases:
                with self.subTest(case=label):
                    root = self.root / ("m801-" + label)
                    root.mkdir()
                    gov, _artifact_path = self._time_project(
                        root, parked_at=parked_at, recorded_at=recorded_at)
                    sign_got = gb.goal_compare_times(
                        parked_at, recorded_at,
                        earlier_field="path_state.line_parked[{0!r}]"
                                      ".parked_at".format(TASK + ":G6"),
                        later_field="path_state.line_paths[{0!r}][0]"
                                    ".recorded_at".format(TASK + ":G6"))
                    self.assertEqual(sign, sign_got, (label, sign_got))
                    state = review_record.goal_line_parked_state(
                        gov, TASK, "G6")
                    self.assertEqual(state_expected, state.get("state"), state)
                    refused = review_record.line_parked_guard(
                        TASK, "G6", 0, governance_dir=gov)
                    if state_expected == "open":
                        self.assertIsNone(refused, refused)
                    else:
                        self.assertIsNotNone(refused, refused)
                        self.assertEqual(
                            "line_parked",
                            (refused.get("details") or {}).get("cause_key"),
                            refused)

    def test_m8_01_dst_fold_and_gap_unverifiable_three_entries(self):
        cases = (
            ("fall-back-fold", "2026-11-01T06:00:00Z",
             "2026-11-01T01:30:00"),
            ("spring-forward-gap", "2026-03-08T07:00:00Z",
             "2026-03-08T02:30:00"),
        )
        with mock.patch.object(gb, "_goal_local_naive_instants",
                               _ny_local_instants, create=True):
            for label, parked_at, recorded_at in cases:
                with self.subTest(case=label):
                    root = self.root / ("m801-dst-" + label)
                    root.mkdir()
                    gov, artifact_path = self._time_project(
                        root, parked_at=parked_at, recorded_at=recorded_at)
                    site_dir = self._write_ny_sitecustomize(root)
                    artifact_before = artifact_path.read_bytes()
                    ledger = gov / "authority-ledger" / "events.jsonl"
                    evidence = gov / "evidence-log.md"
                    ledger_before = (ledger.read_bytes()
                                     if ledger.exists() else None)
                    evidence_before = evidence.read_bytes()
                    state = review_record.goal_line_parked_state(
                        gov, TASK, "G6")
                    self.assertEqual("unverified", state.get("state"), state)
                    detail = str(state.get("detail") or "")
                    self.assertIn("recorded_at", detail)
                    self.assertIn(str(artifact_path), detail)
                    refused = review_record.line_parked_guard(
                        TASK, "G6", 0, governance_dir=gov)
                    self.assertIsNotNone(refused, refused)
                    self.assertEqual(
                        "line_parked_unverified",
                        (refused.get("details") or {}).get("cause_key"),
                        refused)
                    self.assertIn("recorded_at",
                                  str(refused.get("error") or ""))
                    face = self._goal_face_with_site(root, site_dir)
                    self.assertEqual("unverified", face.get("state"), face)
                    self.assertIn("recorded_at",
                                  str(face.get("detail") or ""))
                    summary = _register(
                        root, round_n=0, result="BLOCKED", gate_id="G6",
                        unit_id=TASK, reviewer="Code Reviewer")
                    self.assertIn("error", summary, summary)
                    self.assertEqual(
                        "line_parked_unverified",
                        (summary.get("details") or {}).get("cause_key"),
                        summary)
                    self.assertIn("recorded_at",
                                  str(summary.get("error") or ""))
                    self.assertEqual(artifact_before,
                                     artifact_path.read_bytes())
                    ledger_after = (ledger.read_bytes()
                                    if ledger.exists() else None)
                    self.assertEqual(ledger_before, ledger_after)
                    self.assertEqual(evidence_before,
                                     evidence.read_bytes())
                    self.assertEqual([], list(gov.glob("review-*R0*.md")))

    def _bad_work_rounds_artifact(self, root, *, state="RUNNING",
                                  path_state=None):
        _prepare_project(root)
        artifact_path, _artifact = _write_goal_artifact(
            root, state=state, path_state=path_state)
        data = json.loads(artifact_path.read_text(encoding="utf-8"))
        data["path_state"]["paths"][0]["work_rounds"] = "0"
        artifact_path.write_text(json.dumps(data), encoding="utf-8")
        return artifact_path, data

    def test_m8_02_bad_field_mutations_structured_no_write(self):
        switch_state = {
            "switch_pending": True,
            "pending_switch": {"trigger_id": "tok", "reason": "fixture"},
        }
        parked_state = {
            "parked": True,
            "handoff": {"handoff_id": "h1", "trigger_id": "tok",
                        "trigger_review": "REVIEW-{0}-R3".format(TASK)},
        }
        entries = (
            ("record",
             ["goal-bridge", "--action", "record", "--goal", self.GOAL_ID,
              "--rounds", "1"],
             "RUNNING", None),
            ("checkpoint",
             ["goal-bridge", "--action", "checkpoint", "--goal",
              self.GOAL_ID, "--task", TASK],
             "RUNNING", None),
            ("ruling-abort",
             ["goal-bridge", "--action", "ruling", "--goal", self.GOAL_ID,
              "--decision", "abort"],
             "RUNNING", None),
            ("path-switch-target",
             ["goal-bridge", "--action", "path-switch", "--goal",
              self.GOAL_ID, "--path-id", "path-2", "--switch-type",
              "narrow-step", "--idea", "Try a smaller verified step",
              "--stagnation-evidence", "trigger_id=tok",
              "--unresolved-findings", "Still failing"],
             "RUNNING", switch_state),
            ("path-switch-line",
             ["goal-bridge", "--action", "path-switch", "--goal",
              self.GOAL_ID, "--line-key", TASK + ":G6", "--path-id",
              "path-2", "--switch-type", "narrow-step", "--idea",
              "Try a smaller verified step", "--stagnation-evidence",
              "trigger_id=tok trigger_review=REVIEW-{0}-R3".format(TASK),
              "--unresolved-findings", "Still failing"],
             "RUNNING", None),
            ("handoff-note",
             ["goal-bridge", "--action", "handoff-note", "--goal",
              self.GOAL_ID, "--user-decision-category", "要什么",
              "--user-decision-why", "Only the user owns the outcome",
              "--user-decision-question", "Which outcome should we target?"],
             "PARKED", parked_state),
        )
        for label, argv, state, extra_ps in entries:
            with self.subTest(case=label):
                root = self.root / ("m802-bad-" + label)
                root.mkdir()
                artifact_path, _data = self._bad_work_rounds_artifact(
                    root, state=state, path_state=extra_ps)
                before = artifact_path.read_bytes()
                proc = _run_cli(root, *argv)
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout)
                self.assertNotIn("Traceback", proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertTrue(payload.get("error"), payload)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                detail = str(payload.get("detail") or "")
                self.assertIn("path_state.paths[0].work_rounds", detail)
                self.assertIn(str(artifact_path), detail)
                self.assertEqual(before, artifact_path.read_bytes(),
                                 (label, "artifact bytes changed"))
        # DSH's direct lock-internal call must close the same field error
        # before any business save and return a structured result.
        root = self.root / "m802-bad-dsh-locked"
        root.mkdir()
        artifact_path, artifact = self._bad_work_rounds_artifact(root)
        before = artifact_path.read_bytes()
        gov = Path(root) / ".governance"
        result = gb._record_execution_locked(
            self.GOAL_ID, artifact_path, rounds=1, tokens=None, seconds=None,
            cost=None, in_flight=False, task_ref="", governance_dir=gov,
            config=None, usage_source="host", artifact=artifact)
        self.assertTrue(result.get("error"), result)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                         result.get("code"), result)
        self.assertIn("path_state.paths[0].work_rounds",
                      str(result.get("detail") or ""))
        self.assertEqual(before, artifact_path.read_bytes())

    def test_m8_02_normal_mutations_keep_contract(self):
        # checkpoint
        root = self.root / "m802-ok-checkpoint"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root)
        proc = _run_cli(root, "goal-bridge", "--action", "checkpoint",
                        "--goal", self.GOAL_ID, "--task", TASK)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        for key in ("goal_id", "state", "revision", "artifact_path",
                    "budget_consumption", "path_budget", "progress_summary",
                    "path_state"):
            self.assertIn(key, payload)
        self.assertEqual("RUNNING", payload["state"])
        self.assertEqual(TASK, json.loads(
            path.read_text(encoding="utf-8"))["task_ref"])
        # ruling abort
        root = self.root / "m802-ok-ruling"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root)
        proc = _run_cli(root, "goal-bridge", "--action", "ruling",
                        "--goal", self.GOAL_ID, "--decision", "abort")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("BLOCKED", payload["state"])
        self.assertEqual("abort", payload["decision"])
        self.assertIn("progress_summary", payload)
        self.assertEqual("BLOCKED", json.loads(
            path.read_text(encoding="utf-8"))["state"])
        # record
        root = self.root / "m802-ok-record"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root)
        proc = _run_cli(root, "goal-bridge", "--action", "record",
                        "--goal", self.GOAL_ID, "--rounds", "1")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload.get("allowed"))
        self.assertEqual("RUNNING", payload["state"])
        self.assertIn("path_review", payload)
        self.assertIn("path_state", payload)
        self.assertEqual("RUNNING", json.loads(
            path.read_text(encoding="utf-8"))["state"])
        # target-level path-switch
        root = self.root / "m802-ok-switch"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(
            root, path_state={
                "switch_pending": True,
                "pending_switch": {"trigger_id": "tok", "reason": "fixture"}})
        proc = _run_cli(root, "goal-bridge", "--action", "path-switch",
                        "--goal", self.GOAL_ID, "--path-id", "path-2",
                        "--switch-type", "narrow-step", "--idea",
                        "Try a smaller verified step", "--stagnation-evidence",
                        "trigger_id=tok",
                        "--unresolved-findings", "Still failing")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("RUNNING", payload["state"])
        self.assertEqual("path-2", payload["current_path_id"])
        self.assertEqual(2, len(payload["path_state"]["paths"]))
        self.assertIn("progress_summary", payload)
        self.assertEqual("path-2", json.loads(
            path.read_text(encoding="utf-8"))
            ["path_state"]["current_path_id"])
        # handoff-note
        root = self.root / "m802-ok-handoff"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(
            root, state="PARKED", path_state={
                "parked": True,
                "handoff": {"handoff_id": "h1", "trigger_id": "tok",
                            "trigger_review": "REVIEW-{0}-R3".format(TASK)}})
        proc = _run_cli(root, "goal-bridge", "--action", "handoff-note",
                        "--goal", self.GOAL_ID, "--user-decision-category",
                        "要什么", "--user-decision-why",
                        "Only the user owns the outcome",
                        "--user-decision-question",
                        "Which outcome should we target?")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("PARKED", payload["state"])
        self.assertEqual("tok", payload["handoff"]["trigger_id"])
        self.assertEqual("要什么", payload["handoff"]
                         ["needs_user_decision"]["category"])
        self.assertIn("progress_summary", payload)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("要什么", artifact["path_state"]["handoff"]
                         ["needs_user_decision"]["category"])
        # line-level path-switch success: preserved normal keys and record.
        root = self.root / "m802-ok-line-switch"
        root.mkdir()
        gov = _prepare_project(root)
        key = TASK + ":G6"
        for round_n in range(3):
            _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        marker = {"trigger_id": "tok",
                  "trigger_review": "REVIEW-{0}-R2".format(TASK),
                  "trigger_source": "review_limit"}
        path, _artifact = _write_goal_artifact(
            root, path_state={"line_pending": {key: marker}})
        proc = _run_cli(root, "goal-bridge", "--action", "path-switch",
                        "--goal", self.GOAL_ID, "--line-key", key,
                        "--path-id", "path-2", "--switch-type", "narrow-step",
                        "--idea", "Try a smaller verified step",
                        "--stagnation-evidence",
                        "trigger_id=tok trigger_review=REVIEW-{0}-R2".format(
                            TASK),
                        "--unresolved-findings", "Still failing")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("RUNNING", payload["state"])
        self.assertEqual(key, payload["line_key"])
        self.assertEqual(1, payload["line_switch_index"])
        self.assertEqual("path-2", payload["line_path"]["path_id"])
        self.assertEqual({}, payload["line_pending"])
        self.assertEqual({}, payload["line_parked"])
        self.assertIn("progress_summary", payload)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, len(artifact["path_state"]["line_paths"][key]))
        self.assertNotIn(key, artifact["path_state"]["line_pending"])

    def test_m8_02_normal_refusal_traces_preserved(self):
        # A blocked goal's record refusal keeps its unauthorized_attempts
        # trace exactly (the business refusal write still happens).
        root = self.root / "m802-trace-blocked"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root, state="BLOCKED")
        refused = gb.record_execution(
            self.GOAL_ID, rounds=1,
            governance_dir=Path(root) / ".governance")
        self.assertEqual(gb.CODE_BLOCKED, refused.get("code"), refused)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("BLOCKED", artifact["state"])
        self.assertEqual(1, len(artifact["unauthorized_attempts"]))
        self.assertEqual("execution",
                         artifact["unauthorized_attempts"][0].get("kind"))
        # A parked review line's record refusal keeps its refusal_history
        # trace (the per-line refusal write still happens).
        root = self.root / "m802-trace-parked-line"
        root.mkdir()
        _prepare_project(root)
        key = TASK + ":G6"
        entry = {
            "trigger_id": "tok", "parked_at": "2026-12-27T00:00:00",
            "handoff": {"trigger_id": "tok",
                        "trigger_review": "REVIEW-{0}-R3".format(TASK)}}
        path, _artifact = _write_goal_artifact(
            root, path_state={"line_parked": {key: entry}})
        refused = gb.record_execution(
            self.GOAL_ID, rounds=1, task_ref=TASK, line_key=key,
            governance_dir=Path(root) / ".governance")
        self.assertEqual(gb.CODE_PATH_SWITCH_REQUIRED,
                         refused.get("code"), refused)
        self.assertEqual(key, refused.get("line_key"), refused)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, artifact["path_state"]["refusals"])
        self.assertEqual(1, len(artifact["path_state"]["refusal_history"]))
        self.assertEqual("execution",
                         artifact["path_state"]["refusal_history"][0]
                         .get("kind"))

    def test_m8_03_status_raw_shape_before_normalization(self):
        root = self.root / "m803-bad-paths"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        entry = self._parked_entry()["{0}:G6".format(TASK)]
        artifact_path, _artifact = _write_goal_artifact(
            root, path_state={
                "line_parked": {TASK + ":G6": entry},
                "line_paths": {TASK + ":G6": [{"path_id": "p1"}]}})
        data = json.loads(artifact_path.read_text(encoding="utf-8"))
        data["path_state"]["paths"] = {}
        artifact_path.write_text(json.dumps(data), encoding="utf-8")
        before = artifact_path.read_bytes()
        # goal-bridge status JSON
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID)
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload.get("error"), payload)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, payload.get("code"),
                         payload)
        detail = str(payload.get("detail") or "")
        self.assertIn("path_state.paths", detail)
        self.assertIn(str(artifact_path), detail)
        self.assertNotEqual("RUNNING", payload.get("state"))
        # goal-bridge status --text (error envelope, no fake normal face)
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID, "--text")
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("path_state.paths", str(payload.get("detail") or ""))
        self.assertIn(str(artifact_path), str(payload.get("detail") or ""))
        self.assertNotIn("state=RUNNING", proc.stdout)
        # loop status --json
        status = _loop_status(root)
        unit = next(item for item in status["units"]
                    if item["flow_unit_id"] == TASK)
        face = (unit.get("review_line") or {}).get("goal") or {}
        self.assertEqual("unverified", face.get("state"), face)
        self.assertIn("path_state.paths", str(face.get("detail") or ""))
        # real registration guard / registration
        state = review_record.goal_line_parked_state(gov, TASK, "G6")
        self.assertEqual("unverified", state.get("state"), state)
        refused = review_record.line_parked_guard(
            TASK, "G6", 0, governance_dir=gov)
        self.assertIsNotNone(refused, refused)
        self.assertEqual("line_parked_unverified",
                         (refused.get("details") or {}).get("cause_key"),
                         refused)
        self.assertIn("path_state.paths", str(refused.get("error") or ""))
        ledger = gov / "authority-ledger" / "events.jsonl"
        evidence = gov / "evidence-log.md"
        ledger_before = ledger.read_bytes() if ledger.exists() else None
        evidence_before = evidence.read_bytes()
        summary = _register(root, round_n=0, result="BLOCKED",
                            gate_id="G6", unit_id=TASK,
                            reviewer="Code Reviewer")
        self.assertIn("error", summary, summary)
        self.assertEqual("line_parked_unverified",
                         (summary.get("details") or {}).get("cause_key"),
                         summary)
        self.assertEqual(ledger_before,
                         ledger.read_bytes() if ledger.exists() else None)
        self.assertEqual(evidence_before, evidence.read_bytes())
        self.assertEqual(before, artifact_path.read_bytes())
        self.assertEqual([], list(gov.glob("review-*R0*.md")))

    def test_m8_03_status_positive_historical_controls(self):
        # Existing legal default path state / legal empty collections.
        root = self.root / "m803-pos-default"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        path, _artifact = _write_goal_artifact(root)
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload)
        self.assertEqual("RUNNING", payload["state"])
        self.assertEqual("path-1", payload["path_state"]["current_path_id"])
        self.assertEqual({}, payload["line_review"]["line_parked"])
        self.assertEqual({}, payload["line_review"]["line_pending"])
        self.assertEqual({}, payload["line_review"]["line_switch_index"])
        # Read-only status/judgment must not fill defaults into the caller's
        # in-memory raw path_state/path objects either.
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["path_state"]["paths"][0].pop("attempted_paths", None)
        raw_before = json.loads(json.dumps(raw))
        gb.goal_path_switch_judgment(raw, artifact_path=str(path))
        gb._line_review_summary(raw, artifact_path=str(path))
        self.assertEqual(raw_before, raw)
        # Historical artifact with only line collections (no paths list).
        root = self.root / "m803-pos-line-only"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        entry = self._parked_entry()["{0}:G6".format(TASK)]
        path, _artifact = _write_goal_artifact(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["path_state"] = {
            "current_path_id": "path-1",
            "line_parked": {TASK + ":G6": entry},
            "line_paths": {TASK + ":G6": [{"path_id": "p1"}]},
            "line_pending": {},
            "line_switch_index": {TASK + ":G6": 1},
        }
        path.write_text(json.dumps(data), encoding="utf-8")
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload)
        self.assertIn(TASK + ":G6", payload["line_review"]["line_parked"])
        self.assertIn(TASK + ":G6", payload["path_state"]["line_parked"])
        self.assertEqual({TASK + ":G6": 1},
                         payload["line_review"]["line_switch_index"])
        # Empty paths list plus line collections is a legal compatibility
        # default, not an error.
        root = self.root / "m803-pos-empty-paths"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        path, _artifact = _write_goal_artifact(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["path_state"]["paths"] = []
        data["path_state"]["line_parked"] = {TASK + ":G6": entry}
        path.write_text(json.dumps(data), encoding="utf-8")
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload)
        self.assertIn(TASK + ":G6", payload["line_review"]["line_parked"])
        self.assertEqual("path-1", payload["path_state"]["current_path_id"])

    def test_contract_revision_null_unified(self):
        root = self.root / "contract-revision-null"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root, revision=None)
        scan = gb._scan_task_artifacts(Path(root) / ".governance", TASK)
        self.assertEqual("ok", scan.get("status"), scan)
        payload = gb.goal_status(self.GOAL_ID,
                                 governance_dir=Path(root) / ".governance")
        self.assertNotIn("error", payload)
        self.assertIsNone(payload["revision"])
        self.assertIsNone(payload["artifact_revision"])
        proc = _run_cli(root, "goal-bridge", "--action", "status",
                        "--goal", self.GOAL_ID, "--text")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("revision=None", proc.stdout)

    def test_contract_line_pending_null_and_switch_index_values(self):
        root = self.root / "contract-pending-null"
        root.mkdir()
        _prepare_project(root)
        self._start_gate6(root)
        gov = Path(root) / ".governance"
        path, _artifact = _write_goal_artifact(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["path_state"]["line_pending"] = None
        path.write_text(json.dumps(data), encoding="utf-8")
        marker = review_record._line_marker_state(
            self.GOAL_ID, TASK, "G6", governance_dir=gov)
        self.assertEqual(("none", None, None), marker)
        judgment = gb.goal_path_switch_judgment(
            data, governance_dir=gov, artifact_path=str(path))
        self.assertIn("whole", judgment)
        summary = gb._line_review_summary(data, artifact_path=str(path))
        self.assertEqual({}, summary["line_pending"])
        payload = gb.goal_status(self.GOAL_ID, governance_dir=gov)
        self.assertNotIn("error", payload)
        self.assertEqual({}, payload["line_review"]["line_pending"])
        # Explicit null is legal historical compatibility for ALL readers;
        # a non-object non-null collection remains unverified/error.
        bad = json.loads(json.dumps(data))
        bad["path_state"]["line_pending"] = []
        self.assertEqual("unverified", review_record._line_marker_state(
            self.GOAL_ID, TASK, "G6", governance_dir=gov,
            snapshot={"status": "ok", "directory": str(gov / "goal-bridge"),
                      "artifacts": [(path, bad)], "unreadable": [],
                      "detail": "", "path": "", "field": ""})[0])
        # line_switch_index values must be validated by the status entry,
        # not only by the bound-artifact loader.
        for label, value in (("string", "1"), ("negative", -1)):
            with self.subTest(case="index-" + label):
                root = self.root / ("contract-index-" + label)
                root.mkdir()
                _prepare_project(root)
                path, _artifact = _write_goal_artifact(root)
                data = json.loads(path.read_text(encoding="utf-8"))
                data["path_state"]["line_switch_index"] = {
                    TASK + ":G6": value}
                path.write_text(json.dumps(data), encoding="utf-8")
                proc = _run_cli(root, "goal-bridge", "--action", "status",
                                "--goal", self.GOAL_ID)
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertTrue(payload.get("error"), payload)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                detail = str(payload.get("detail") or "")
                self.assertIn("line_switch_index[{0!r}]".format(
                    TASK + ":G6"), detail)
                self.assertIn(str(path), detail)




class Round9ReworkTests(Fix717TestCase):
    """Review round 9 rework: M9-01..04, A-D structure, N9-01..03."""

    GOAL_ID = "goal-fix717"
    LINE = TASK + ":G6"

    def _start_gate6(self, root, unit_id=TASK, gate="G6"):
        loop_workflow.start(
            root, unit_id=unit_id, task=unit_id, tier="inner", gate=gate,
            goal="Deliver " + unit_id,
            acceptance="The specified behavior is observed")

    def _parked_entry(self, gate="G6", parked_at="2026-12-27T00:00:00",
                      line=None, token="park-token"):
        line = line or "{0}:{1}".format(TASK, gate)
        return {
            line: {
                "trigger_id": token,
                "parked_at": parked_at,
                "handoff": {
                    "trigger_id": token,
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _write_historical_artifact(self, root, shape):
        path, _artifact = _write_goal_artifact(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["path_state"] = self._historical_state(shape)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def _historical_state(self, shape):
        line1, line2 = TASK + ":G6", TASK + ":G5"
        state = {
            "current_path_id": "path-1",
            "refusals": 2,
            "refusal_history": [
                {"kind": "prior", "state": "RUNNING",
                 "at": "2026-12-27T00:00:00"}],
            "line_parked": {
                line1: self._parked_entry(gate="G6")[line1],
                line2: self._parked_entry(gate="G5", token="park-2")[line2],
            },
            "line_paths": {
                line1: [{"path_id": "p1"}],
                line2: [{"path_id": "p2"}],
            },
            "line_path_history": {line1: [{"path_id": "p0"}]},
            "line_pending": {
                TASK + ":G4": {
                    "trigger_id": "pending-token",
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}},
            "line_switch_index": {line1: 1, line2: 2},
        }
        if shape == "no-paths":
            pass
        elif shape == "empty-paths":
            state["paths"] = []
        else:
            raise AssertionError(shape)
        return state

    def test_m9_01_historical_line_state_preserved_across_writes(self):
        for shape in ("no-paths", "empty-paths"):
            with self.subTest(shape=shape, entry="checkpoint"):
                root = self.root / ("m901-checkpoint-" + shape)
                root.mkdir()
                _prepare_project(root)
                path = self._write_historical_artifact(root, shape)
                proc = _run_cli(
                    root, "goal-bridge", "--action", "checkpoint",
                    "--goal", self.GOAL_ID, "--task", TASK)
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                saved = json.loads(path.read_text(encoding="utf-8"))
                for label, artifact in (("response", payload["path_state"]),
                                        ("saved", saved["path_state"])):
                    self.assertIn(self.LINE, artifact["line_parked"], label)
                    self.assertIn(TASK + ":G5", artifact["line_parked"], label)
                    self.assertEqual(
                        {"path_id": "p1"},
                        artifact["line_paths"][self.LINE][0], label)
                    self.assertEqual(
                        {"path_id": "p0"},
                        artifact["line_path_history"][self.LINE][0], label)
                    self.assertIn(TASK + ":G4", artifact["line_pending"], label)
                    self.assertEqual(
                        {self.LINE: 1, TASK + ":G5": 2},
                        artifact["line_switch_index"], label)
                    self.assertEqual(2, artifact["refusals"], label)
                    self.assertEqual(
                        "prior",
                        artifact["refusal_history"][0]["kind"], label)
                    self.assertEqual("path-1", artifact["current_path_id"], label)
                    self.assertEqual("path-1",
                                     artifact["paths"][0]["path_id"], label)

            with self.subTest(shape=shape, entry="same-line-record"):
                root = self.root / ("m901-record-" + shape)
                root.mkdir()
                _prepare_project(root)
                path = self._write_historical_artifact(root, shape)
                proc = _run_cli(
                    root, "goal-bridge", "--action", "record",
                    "--goal", self.GOAL_ID, "--task", TASK,
                    "--gate", "G6", "--rounds", "1")
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(gb.CODE_PATH_SWITCH_REQUIRED,
                                 payload.get("code"), payload)
                saved = json.loads(path.read_text(encoding="utf-8"))
                path_state = saved["path_state"]
                self.assertIn(self.LINE, path_state["line_parked"])
                self.assertIn(TASK + ":G5", path_state["line_parked"])
                self.assertEqual({"path_id": "p1"},
                                 path_state["line_paths"][self.LINE][0])
                self.assertEqual({self.LINE: 1, TASK + ":G5": 2},
                                 path_state["line_switch_index"])
                self.assertEqual(3, path_state["refusals"])
                self.assertEqual(2, len(path_state["refusal_history"]))
                self.assertEqual("execution",
                                 path_state["refusal_history"][-1]["kind"])
                self.assertIn(TASK + ":G4", path_state["line_pending"])
                self.assertEqual("path-1",
                                 path_state["current_path_id"])

            with self.subTest(shape=shape, entry="no-new-info"):
                root = self.root / ("m901-noinfo-" + shape)
                root.mkdir()
                _prepare_project(root)
                path = self._write_historical_artifact(root, shape)
                before = path.read_bytes()
                proc = _run_cli(
                    root, "goal-bridge", "--action", "path-switch",
                    "--goal", self.GOAL_ID, "--line-key", self.LINE,
                    "--path-id", "path-2", "--switch-type", "narrow-step",
                    "--idea", "Try a smaller verified step",
                    "--stagnation-evidence",
                    "trigger_id=park-token trigger_review=REVIEW-{0}-R3"
                    .format(TASK),
                    "--unresolved-findings", "Still failing")
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                self.assertIn("parked_recovery_requires_new_information",
                              str(payload.get("detail") or ""))
                self.assertEqual(before, path.read_bytes())

            with self.subTest(shape=shape, entry="new-info-only-target-line"):
                root = self.root / ("m901-newinfo-" + shape)
                root.mkdir()
                _prepare_project(root)
                evd_id = _add_new_evd(root)
                path = self._write_historical_artifact(root, shape)
                proc = _run_cli(
                    root, "goal-bridge", "--action", "path-switch",
                    "--goal", self.GOAL_ID, "--line-key", self.LINE,
                    "--path-id", "path-2", "--switch-type", "narrow-step",
                    "--idea", "Try a smaller verified step",
                    "--stagnation-evidence",
                    "trigger_id=park-token trigger_review=REVIEW-{0}-R3 {1}"
                    .format(TASK, evd_id),
                    "--unresolved-findings", "Still failing")
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                saved = json.loads(path.read_text(encoding="utf-8"))
                path_state = saved["path_state"]
                self.assertNotIn(self.LINE, path_state["line_parked"])
                self.assertIn(TASK + ":G5", path_state["line_parked"])
                self.assertEqual(2, path_state["line_switch_index"][self.LINE])
                self.assertEqual(2, path_state["line_switch_index"][TASK + ":G5"])
                self.assertEqual(2, len(path_state["line_paths"][self.LINE]))
                self.assertEqual({"path_id": "p2"},
                                 path_state["line_paths"][TASK + ":G5"][0])
                self.assertEqual({"path_id": "p0"},
                                 path_state["line_path_history"][self.LINE][0])
                self.assertEqual(2, path_state["refusals"])
                self.assertEqual(1, len(path_state["refusal_history"]))
                self.assertIn(TASK + ":G4", path_state["line_pending"])
                self.assertEqual("path-1", path_state["current_path_id"])
                self.assertEqual(2, payload["revision"])

    def _bound_artifact(self, root, *, revision, state="RUNNING",
                        path_state=None):
        _prepare_project(root)
        self._start_gate6(root)
        path_state = path_state or _default_path_state()
        intent = "Deliver " + TASK
        import hashlib
        return _write_goal_artifact(
            root, state=state, revision=revision, path_state=path_state,
            budget_config={"rounds": {
                "limit": 10, "warn_ratio": 0.6, "danger_ratio": 0.8,
                "source": "default"}},
            original_intent=intent,
            intent_sha256=hashlib.sha256(intent.encode("utf-8")).hexdigest(),
            contract_sha256="a" * 64, ledger={},
            created_at="2026-12-27T00:00:00",
            updated_at="2026-12-27T00:00:00")

    def test_m9_02_revision_null_contracts_all_entries(self):
        # Ordinary null revision: record succeeds and reports null, no coercion.
        root = self.root / "m902-null-record"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(root, revision=None)
        proc = _run_cli(
            root, "goal-bridge", "--action", "record",
            "--goal", self.GOAL_ID, "--rounds", "1")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload.get("allowed"), payload)
        self.assertIsNone(payload.get("artifact_revision"))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(saved["revision"])
        # Ordinary null revision through line path-switch: structured error,
        # no traceback, bytes unchanged.
        root = self.root / "m902-null-line-switch"
        root.mkdir()
        gov = _prepare_project(root)
        self._start_gate6(root)
        for round_n in range(3):
            _seed_review_event(gov, TASK, round_n, "NEEDS_CHANGE", gate="G6")
        marker = {"trigger_id": "tok",
                  "trigger_review": "REVIEW-{0}-R2".format(TASK),
                  "trigger_source": "review_limit"}
        path, _artifact = _write_goal_artifact(
            root, revision=None,
            path_state={"line_pending": {self.LINE: marker}})
        before = path.read_bytes()
        proc = _run_cli(
            root, "goal-bridge", "--action", "path-switch",
            "--goal", self.GOAL_ID, "--line-key", self.LINE,
            "--path-id", "path-2", "--switch-type", "narrow-step",
            "--idea", "Try a smaller verified step",
            "--stagnation-evidence",
            "trigger_id=tok trigger_review=REVIEW-{0}-R2".format(TASK),
            "--unresolved-findings", "Still failing")
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, payload.get("code"), payload)
        detail = str(payload.get("detail") or "")
        self.assertIn("revision", detail)
        self.assertIn(str(path), detail)
        self.assertEqual(before, path.read_bytes())
        # Target path-switch also refuses revision increment structurally.
        root = self.root / "m902-null-target-switch"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(
            root, revision=None,
            path_state={"switch_pending": True,
                        "pending_switch": {"trigger_id": "tok",
                                           "reason": "fixture"}})
        before = path.read_bytes()
        proc = _run_cli(
            root, "goal-bridge", "--action", "path-switch",
            "--goal", self.GOAL_ID, "--path-id", "path-2",
            "--switch-type", "narrow-step",
            "--idea", "Try a smaller verified step",
            "--stagnation-evidence", "trigger_id=tok",
            "--unresolved-findings", "Still failing")
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, payload.get("code"), payload)
        self.assertIn("revision", str(payload.get("detail") or ""))
        self.assertEqual(before, path.read_bytes())

        # Bound revision null/negative: scanner, status JSON/text, loop face,
        # registration guard all agree with the main loader.
        for label, revision in (("null", None), ("negative", -1)):
            with self.subTest(bound=label):
                root = self.root / ("m902-bound-" + label)
                root.mkdir()
                path_state = _default_path_state()
                path_state["line_parked"] = self._parked_entry(line=self.LINE)
                gov = Path(root) / ".governance"
                path, _artifact = self._bound_artifact(
                    root, revision=revision, path_state=path_state)
                before = path.read_bytes()
                scan = gb._scan_task_artifacts(gov, TASK)
                self.assertEqual("shape_invalid", scan.get("status"), scan)
                self.assertEqual("revision", scan.get("field"), scan)
                self.assertIn(str(path), str(scan.get("detail") or ""))
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID)
                self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                self.assertIn("revision", str(payload.get("detail") or ""))
                self.assertIn(str(path), str(payload.get("detail") or ""))
                self.assertNotEqual("RUNNING", payload.get("state"))
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID, "--text")
                self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertIn("revision", str(payload.get("detail") or ""))
                self.assertIn(str(path), str(payload.get("detail") or ""))
                self.assertNotIn("state=RUNNING", proc.stdout)
                status = _loop_status(root)
                unit = next(item for item in status["units"]
                            if item["flow_unit_id"] == TASK)
                face = (unit.get("review_line") or {}).get("goal") or {}
                self.assertEqual("unverified", face.get("state"), face)
                self.assertIn("revision", str(face.get("detail") or ""))
                self.assertIn(str(path), str(face.get("detail") or ""))
                state_face = review_record.goal_line_parked_state(
                    gov, TASK, "G6")
                self.assertEqual("unverified", state_face.get("state"),
                                 state_face)
                self.assertIn("revision", str(state_face.get("detail") or ""))
                refused = review_record.line_parked_guard(
                    TASK, "G6", 0, governance_dir=gov)
                self.assertIsNotNone(refused, refused)
                self.assertEqual(
                    "line_parked_unverified",
                    (refused.get("details") or {}).get("cause_key"), refused)
                self.assertIn("revision", str(refused.get("error") or ""))
                summary = _register(
                    root, round_n=0, result="BLOCKED", gate_id="G6",
                    unit_id=TASK, reviewer="Code Reviewer")
                self.assertIn("error", summary, summary)
                self.assertEqual(
                    "line_parked_unverified",
                    (summary.get("details") or {}).get("cause_key"), summary)
                self.assertEqual(before, path.read_bytes())

    def test_m9_03_consumed_fields_raw_validation(self):
        # Missing current_path_id is legal with a documented default rule:
        # present => string; missing => first path path_id, then path-1.
        for label, path_id in (("existing", "p-existing"), ("default", "path-1")):
            with self.subTest(missing_current=label):
                root = self.root / ("m903-current-" + label)
                root.mkdir()
                _prepare_project(root)
                path, _artifact = _write_goal_artifact(root)
                data = json.loads(path.read_text(encoding="utf-8"))
                data["path_state"]["paths"][0]["path_id"] = path_id
                data["path_state"].pop("current_path_id", None)
                self.assertIsNone(gb._goal_artifact_shape_problem(data))
                path.write_text(json.dumps(data), encoding="utf-8")
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID)
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertNotIn("error", payload)
                self.assertEqual(path_id,
                                 payload["path_state"]["current_path_id"])
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID, "--text")
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertIn("path=" + path_id, proc.stdout)
                proc = _run_cli(
                    root, "goal-bridge", "--action", "record",
                    "--goal", self.GOAL_ID, "--rounds", "1")
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(path_id,
                                 saved["path_state"]["current_path_id"])

        cases = (
            ("refusals-string", "path_state.refusals",
             lambda d: d["path_state"].__setitem__("refusals", "0")),
            ("refusals-bad-string", "path_state.refusals",
             lambda d: d["path_state"].__setitem__("refusals", "not-an-integer")),
            ("refusal-history-string", "path_state.refusal_history",
             lambda d: d["path_state"].__setitem__("refusal_history", "bad")),
            ("round-limit-extensions-string",
             "path_state.round_limit_extensions",
             lambda d: d["path_state"].__setitem__(
                 "round_limit_extensions", "bad")),
            ("last-recovery-revision-string",
             "path_state.last_recovery_revision",
             lambda d: d["path_state"].__setitem__(
                 "last_recovery_revision", "1")),
            ("no-result-streak-string", "progress_watermark.no_result_streak",
             lambda d: d.__setitem__(
                 "progress_watermark", {"no_result_streak": "0"})),
            ("path-start-usage-list",
             "path_state.paths[0].path_start_usage",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "path_start_usage", ["bad"])),
            ("budget-allowance-list",
             "path_state.paths[0].budget_allowance",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "budget_allowance", ["bad"])),
            ("budget-lines-list", "path_state.paths[0].budget_lines",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "budget_lines", ["bad"])),
            ("budget-triggered-list",
             "path_state.paths[0].budget_triggered",
             lambda d: d["path_state"]["paths"][0].__setitem__(
                 "budget_triggered", ["bad"])),
            ("rules-version-int", "rules_version",
             lambda d: d.__setitem__("rules_version", 7)),
            ("budget-consumption-list", "budget_consumption",
             lambda d: d.__setitem__("budget_consumption", [])),
            ("scope-ruling-list", "scope_ruling",
             lambda d: d.__setitem__("scope_ruling", [])),
            ("unauthorized-attempts-object", "unauthorized_attempts",
             lambda d: d.__setitem__("unauthorized_attempts", {})),
            ("current-path-id-int", "path_state.current_path_id",
             lambda d: d["path_state"].__setitem__("current_path_id", 7)),
        )
        for label, expected_field, mutate in cases:
            with self.subTest(case=label):
                root = self.root / ("m903-" + label)
                root.mkdir()
                _prepare_project(root)
                path, _artifact = _write_goal_artifact(
                    root, budget_config={"tokens": {
                        "limit": 1000, "warn_ratio": 0.6,
                        "danger_ratio": 0.8, "source": "default"}})
                data = json.loads(path.read_text(encoding="utf-8"))
                mutate(data)
                problem = gb._goal_artifact_shape_problem(data)
                self.assertIsNotNone(problem, label)
                self.assertEqual(expected_field, problem[0], (label, problem))
                path.write_text(json.dumps(data), encoding="utf-8")
                before = path.read_bytes()
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID)
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                detail = str(payload.get("detail") or "")
                self.assertIn(expected_field, detail)
                self.assertIn(str(path), detail)
                self.assertNotEqual("RUNNING", payload.get("state"))
                proc = _run_cli(
                    root, "goal-bridge", "--action", "status",
                    "--goal", self.GOAL_ID, "--text")
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                detail = str(payload.get("detail") or "")
                self.assertIn(expected_field, detail)
                self.assertIn(str(path), detail)
                self.assertNotIn("state=RUNNING", proc.stdout)
                proc = _run_cli(
                    root, "goal-bridge", "--action", "record",
                    "--goal", self.GOAL_ID, "--rounds", "1")
                self.assertEqual(2, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 payload.get("code"), payload)
                detail = str(payload.get("detail") or "")
                self.assertIn(expected_field, detail)
                self.assertIn(str(path), detail)
                self.assertEqual(before, path.read_bytes(), label)

        # Legal artifact still writes the refusal trace per contract.
        root = self.root / "m903-positive-refusal"
        root.mkdir()
        _prepare_project(root)
        path, _artifact = _write_goal_artifact(
            root, path_state={"line_parked": {
                self.LINE: self._parked_entry(line=self.LINE)[self.LINE]}})
        proc = _run_cli(
            root, "goal-bridge", "--action", "record",
            "--goal", self.GOAL_ID, "--task", TASK, "--gate", "G6",
            "--rounds", "1")
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, saved["path_state"]["refusals"])
        self.assertEqual(1, len(saved["path_state"]["refusal_history"]))
        self.assertEqual("execution",
                         saved["path_state"]["refusal_history"][0]["kind"])

    def _dsh_setup(self, root):
        _prepare_project(root)
        import hashlib
        objective = "完成真实用户旅程。\n  保留原始空格。 "
        contract = {
            "release_version": "1.0", "artifact": "product.txt",
            "entrypoint": "/", "producer": "builder",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user can complete the main journey"}}
        budget = {"max_rounds": 10, "max_tokens": 1000, "max_seconds": 60}
        profile = {
            "schema_version": 1,
            "intent_sha256": hashlib.sha256(
                objective.encode("utf-8")).hexdigest(),
            "budget": budget, "contract": contract}
        profile_path = Path(root) / ".governance" / "dsh-goal.json"
        profile_path.write_text(json.dumps(profile), encoding="utf-8")
        request = {
            "schema_version": 1, "action": "admit",
            "session_id": "native-session",
            "goal_id": "native-goal-fix717", "revision": 1,
            "objective": objective, "max_rounds": 10,
            "usage": {"rounds": 0}}
        return request, profile_path

    def _native(self, root, request):
        env = os.environ.copy()
        for switch in ("GOVERNANCE_GOAL_BRIDGE",
                       "GOVERNANCE_GOAL_BRIDGE_DISABLED"):
            env.pop(switch, None)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "dsh_goal_native.py"),
             "--project-root", str(root)],
            input=json.dumps(request).encode("utf-8"),
            capture_output=True, env=env, timeout=30)
        self.assertEqual(0, proc.returncode,
                         proc.stdout.decode("utf-8", "replace")
                         + proc.stderr.decode("utf-8", "replace"))
        self.assertNotIn(b"Traceback", proc.stderr)
        return json.loads(proc.stdout)

    def test_m9_04_dsh_bad_fields_no_save_before_projection(self):
        for state_name in ("BLOCKED", "CHECKPOINTED", "PARKED"):
            with self.subTest(entry="non-running-" + state_name):
                root = self.root / ("m904-" + state_name)
                root.mkdir()
                request, _profile = self._dsh_setup(root)
                admitted = self._native(root, request)
                self.assertEqual(("ALLOW", "ADMITTED"),
                                 (admitted["status"], admitted["code"]))
                path = Path(root) / ".governance" / "goal-bridge" / (
                    request["goal_id"] + ".json")
                data = json.loads(path.read_text(encoding="utf-8"))
                data["state"] = state_name
                data["path_state"]["paths"][0]["work_rounds"] = "0"
                path.write_text(json.dumps(data), encoding="utf-8")
                before = path.read_bytes()
                result = self._native(root, {**request, "revision": 2,
                                              "usage": {"rounds": 2}})
                self.assertEqual(("HOLD", "STATE_INVALID"),
                                 (result["status"], result["code"]), result)
                self.assertEqual(2, result["revision"])
                self.assertEqual(before, path.read_bytes())

        # Tree-stop save entry: bad bound field rejected before tree report.
        root = self.root / "m904-tree-stop"
        root.mkdir()
        request, _profile = self._dsh_setup(root)
        admitted = self._native(root, {**request,
                                       "usage": {"rounds": 1, "tokens": 600,
                                                 "seconds": 5}})
        self.assertEqual("ALLOW", admitted["status"], admitted)
        path = Path(root) / ".governance" / "goal-bridge" / (
            request["goal_id"] + ".json")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["path_state"]["paths"][0]["work_rounds"] = "0"
        path.write_text(json.dumps(data), encoding="utf-8")
        before = path.read_bytes()
        tree = {
            "id": "ab" * 16,
            "observation": {"sessions": 2, "open_steps": 1,
                            "missing_sessions": 0, "missing_usage": 0,
                            "flush_failures": 0}}
        result = self._native(root, {
            **request, "action": "tree-stop", "revision": 1,
            "tree": tree,
            "usage": {"rounds": 1, "tokens": 1025, "seconds": 59}})
        self.assertEqual(("HOLD", "STATE_INVALID"),
                         (result["status"], result["code"]), result)
        self.assertEqual(before, path.read_bytes())

        # Positive controls: normal native revision advance and legal HOLD.
        root = self.root / "m904-positive"
        root.mkdir()
        request, _profile = self._dsh_setup(root)
        first = self._native(root, request)
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (first["status"], first["code"]))
        second = self._native(root, {**request, "revision": 2,
                                     "usage": {"rounds": 2}})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (second["status"], second["code"]))
        path = Path(root) / ".governance" / "goal-bridge" / (
            request["goal_id"] + ".json")
        self.assertEqual(2, json.loads(
            path.read_text(encoding="utf-8"))["native_dsh"]["revision"])
        before = path.read_bytes()
        stale = self._native(root, {**request, "revision": 1,
                                    "usage": {"rounds": 3}})
        self.assertEqual(("HOLD", "STALE_REVISION"),
                         (stale["status"], stale["code"]), stale)
        self.assertEqual(before, path.read_bytes())
        # Valid tree action still saves through the common final gate.
        root = self.root / "m904-positive-tree"
        root.mkdir()
        request, _profile = self._dsh_setup(root)
        admitted = self._native(root, {**request,
                                       "usage": {"rounds": 1, "tokens": 600,
                                                 "seconds": 5}})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (admitted["status"], admitted["code"]))
        reminder = self._native(root, {
            **request, "action": "tree-stop", "revision": 1,
            "tree": tree,
            "usage": {"rounds": 2, "tokens": 1025, "seconds": 59}})
        self.assertEqual(("ALLOW", "TREE_BUDGET_REMINDER"),
                         (reminder["status"], reminder["code"]), reminder)
        self.assertIn("PROGRESS_UNAVAILABLE_REMINDER_ONLY",
                      reminder.get("disclosures", []))

    def test_n9_01_production_tz_real_rules(self):
        if os.name == "nt":
            tz = "EST5EDT,M3.2.0/2,M11.1.0/2"
        elif Path("/usr/share/zoneinfo/America/New_York").is_file():
            tz = "America/New_York"
        else:
            self.skipTest("system lacks real IANA tzdata for America/New_York")
        env = os.environ.copy()
        env["TZ"] = tz
        for switch in ("GOVERNANCE_GOAL_BRIDGE",
                       "GOVERNANCE_GOAL_BRIDGE_DISABLED"):
            env.pop(switch, None)
        # Independent host capability probe: standard library only, never
        # imports or calls the production time conversion under test.
        # Skip only when the host itself cannot resolve a DST rule and
        # fold-distinct offsets; once the probe passes, every production
        # result below is asserted and any difference fails the test.
        probe_script = (
            "import json\n"
            "from datetime import datetime\n"
            "def offset(text, fold=0):\n"
            "    value = datetime.fromisoformat(text).replace(fold=fold)\n"
            "    delta = value.astimezone().utcoffset()\n"
            "    return None if delta is None else delta.total_seconds()\n"
            "print(json.dumps({\n"
            "    'july': offset('2026-07-01T12:00:00'),\n"
            "    'dec': offset('2026-12-01T12:00:00'),\n"
            "    'fold0': offset('2026-11-01T01:30:00', 0),\n"
            "    'fold1': offset('2026-11-01T01:30:00', 1),\n"
            "}))\n")
        probe = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", probe_script],
            capture_output=True, encoding="utf-8", env=env, timeout=30)
        host_dst = False
        if probe.returncode == 0:
            try:
                probe_data = json.loads(probe.stdout)
            except ValueError:
                probe_data = {}
            host_dst = (
                probe_data.get("july") is not None
                and probe_data.get("dec") is not None
                and probe_data.get("fold0") is not None
                and probe_data.get("fold1") is not None
                and probe_data["july"] != probe_data["dec"]
                and probe_data["fold0"] != probe_data["fold1"])
        if not host_dst:
            self.skipTest(
                "host lacks DST/fold timezone rule support for TZ=" + tz +
                ": " + (probe.stdout + probe.stderr).strip())
        script = (
            "import json, sys\n"
            "sys.path.insert(0, " + repr(str(_INFRA_DIR)) + ")\n"
            "from datetime import datetime\n"
            "import goal_bridge as gb\n"
            "def instants(text):\n"
            "    return [item.isoformat() for item in "
            "gb._goal_local_naive_instants(datetime.fromisoformat(text))]\n"
            "out = {}\n"
            "out['july'] = instants('2026-07-01T12:00:00')\n"
            "out['dec'] = instants('2026-12-01T12:00:00')\n"
            "out['fold'] = instants('2026-11-01T01:30:00')\n"
            "out['gap'] = instants('2026-03-08T02:30:00')\n"
            "try:\n"
            "    gb.goal_compare_times('2026-11-01T01:30:00',"
            "'2026-11-01T06:00:00Z', earlier_field='parked_at', "
            "later_field='recorded_at', artifact_path='artifact.json')\n"
            "    out['ambiguous'] = None\n"
            "except gb.GoalFieldError as exc:\n"
            "    out['ambiguous'] = {'field': exc.field, "
            "'path': exc.artifact_path, 'detail': exc.detail}\n"
            "out['consistent_earlier'] = gb.goal_compare_times("
            "'2026-11-01T01:30:00', '2026-11-01T07:00:00Z', "
            "earlier_field='a', later_field='b')\n"
            "out['consistent_later'] = gb.goal_compare_times("
            "'2026-11-01T07:00:00Z', '2026-11-01T01:30:00', "
            "earlier_field='a', later_field='b')\n"
            "out['naive_naive'] = gb.goal_compare_times("
            "'2026-11-01T01:30:00', '2026-11-01T03:00:00', "
            "earlier_field='a', later_field='b')\n"
            "print(json.dumps(out))\n")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script],
            capture_output=True, encoding="utf-8", env=env, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(["2026-07-01T16:00:00+00:00"], data["july"])
        self.assertEqual(["2026-12-01T17:00:00+00:00"], data["dec"])
        self.assertEqual(["2026-11-01T05:30:00+00:00",
                          "2026-11-01T06:30:00+00:00"], data["fold"])
        self.assertEqual([], data["gap"])
        ambiguous = data["ambiguous"]
        self.assertIsNotNone(ambiguous)
        self.assertEqual("parked_at", ambiguous["field"])
        self.assertEqual("artifact.json", ambiguous["path"])
        self.assertIn("cannot be ordered unambiguously", ambiguous["detail"])
        self.assertEqual(1, data["consistent_earlier"])
        self.assertEqual(-1, data["consistent_later"])
        self.assertEqual(1, data["naive_naive"])

    def test_n9_03_single_view_per_status_projection(self):
        root = self.root / "n903-single-view"
        root.mkdir()
        _prepare_project(root)
        _write_goal_artifact(root)
        calls = []
        original = gb._goal_path_artifact_view

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return original(*args, **kwargs)

        with mock.patch.object(gb, "_goal_path_artifact_view", side_effect=spy):
            payload = gb.goal_status(
                self.GOAL_ID, governance_dir=Path(root) / ".governance")
        self.assertNotIn("error", payload)
        self.assertEqual(1, len(calls), calls)

    def _artifact_guard_violations(self, infra_dir):
        """指定字段的直接访问守护：AST 检查六个模块中非校验入口对
        schema 字段名的直接读取/写入（get/pop/setdefault、下标读写，
        含函数内局部别名），未列在具体字段/访问允许清单中的命中即违规。

        字段集合动态取自 goal_bridge._GOAL_ARTIFACT_SCHEMA，与第六节 B
        读取表及 schema 叶子同源。"""
        import ast
        accessor_or_normalizer = {
            "goal_field_checked", "goal_field_str", "goal_field_bool",
            "goal_field_int", "goal_field_number", "goal_field_dict",
            "goal_field_list", "goal_field_nullable",
            "goal_field_optional_str", "_goal_field_read",
            "_goal_artifact_shape_problem", "_goal_artifact_special_problem",
            "_schema_problem", "_schema_value_problem",
            "_goal_artifact_shape_error", "_validate_path_state",
            "_validate_bound_artifact", "_validate_scope_rulings",
            "_validate_scope_ruling_limits", "_bound_usage", "_usage_values",
            "_load_artifact", "_trim", "_normalize_path_state",
            "_as_path_state", "_goal_path_artifact_view", "_fresh_path_state",
            "_new_artifact", "_new_path_record", "_new_line_path_record",
            "_validate_goal_artifact_for_write", "_sync_artifact_in_place",
            "_goal_revision_value", "_increment_goal_revision",
            "_current_path", "_watermark_unit_entry", "_budget_spec_number",
            "_budget_float_value", "_validate_adapter_round_limit_edit",
            "_validate_native_dsh", "_validate_direct_work",
            "_validate_tree_stop", "_validate_tree_observation",
            "_validate_obligations", "_goal_finite_number_ok",
            "_schema_finite_number_ok",
        }
        allowlist = {
            ('dsh_goal_native.py', '_run_locked'): ('范围外，依赖加载边界与 _save 门禁',
                {('get', 'contract_sha256'), ('get', 'native_dsh'), ('get', 'tree_stop'), ('read', 'budget_config'), ('read', 'contract_sha256'), ('read', 'direct_work'), ('read', 'native_dsh'), ('read', 'obligations'), ('read', 'original_intent'), ('read', 'state'), ('read', 'task_ref'), ('write', 'budget_config'), ('write', 'direct_work'), ('write', 'native_dsh')}),
            ('dsh_goal_native.py', '_snapshot'): ('范围外，依赖加载边界与 _save 门禁',
                {('get', 'current_path_id'), ('get', 'parked'), ('get', 'switch_pending'), ('read', 'budget_config'), ('read', 'checkpoint_materialized'), ('read', 'contract_sha256'), ('read', 'obligations'), ('read', 'state'), ('read', 'tree_stop')}),
            ('dsh_goal_native.py', '_tree_report'): ('范围外，依赖加载边界与 _save 门禁',
                {('get', 'path_has_accepted'), ('get', 'tree_stop'), ('read', 'budget_config'), ('read', 'budget_triggered'), ('read', 'state'), ('setdefault', 'usage_source'), ('write', 'budget_consumption'), ('write', 'tree_stop')}),
            ('goal_bridge.py', '_accepted_after_marker'): ('运行时进度/门禁记录视图，非持久化工件本体',
                {('read', 'approved_count'), ('read', 'completed')}),
            ('goal_bridge.py', '_advance_watermark'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'progress_watermark')}),
            ('goal_bridge.py', '_append_history'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'transition_history')}),
            ('goal_bridge.py', '_apply_new_limits'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'budget_consumption')}),
            ('goal_bridge.py', '_apply_new_limits_legacy'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'budget_consumption')}),
            ('goal_bridge.py', '_baseline_watermark'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'progress_watermark')}),
            ('goal_bridge.py', '_bound_artifact_problem'): ('加载/写入共用绑定工件校验（单一实现，位于加载与 _save 最终门禁内）',
                {('get', 'checkpoint_materialized'), ('get', 'contract_sha256'), ('get', 'intent_sha256'), ('get', 'original_intent'), ('get', 'resumed_revision'), ('get', 'schema_version'), ('read', 'direct_work'), ('read', 'native_dsh'), ('read', 'revision'), ('read', 'schema_version'), ('read', 'state'), ('read', 'status'), ('read', 'tree_stop')}),
            ('goal_bridge.py', '_cancel_switch_by_progress'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'ended_at'), ('write', 'ended_reason'), ('write', 'last_recovery_revision'), ('write', 'pending_switch'), ('write', 'reopened_at'), ('write', 'switch_pending')}),
            ('goal_bridge.py', '_check_completion'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'contract_sha256')}),
            ('goal_bridge.py', '_delivery_pass'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('get', 'contract_sha256')}),
            ('goal_bridge.py', '_gate_event_refs'): ('运行时进度/门禁记录视图，非持久化工件本体',
                {('get', 'decision'), ('get', 'evidence_ref'), ('get', 'gate'), ('get', 'result')}),
            ('goal_bridge.py', '_park_line'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'parked_at'), ('setdefault', 'line_parked'), ('write', 'line_pending')}),
            ('goal_bridge.py', '_path_budget_summary'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('get', 'path_id')}),
            ('goal_bridge.py', '_path_trigger'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('get', 'path_id'), ('write', 'consecutive_empty_paths'), ('write', 'empty_segment_path_ids'), ('write', 'ended_at'), ('write', 'ended_reason'), ('write', 'handoff'), ('write', 'parked'), ('write', 'pending_switch'), ('write', 'switch_pending')}),
            ('goal_bridge.py', '_progress_snapshot'): ('运行时进度/门禁记录视图，非持久化工件本体',
                {('get', 'contract_sha256'), ('read', 'approved_count'), ('read', 'completed'), ('read', 'gate_count'), ('read', 'review_active')}),
            ('goal_bridge.py', '_record_accepted'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'accepted_results'), ('write', 'consecutive_empty_paths'), ('write', 'empty_segment_path_ids'), ('write', 'path_has_accepted')}),
            ('goal_bridge.py', '_record_execution_locked_impl'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'contract_sha256'), ('setdefault', 'usage_source'), ('write', 'budget_consumption'), ('write', 'budget_triggered'), ('write', 'refusal_history'), ('write', 'refusals'), ('write', 'task_ref'), ('write', 'unauthorized_attempts'), ('write', 'work_rounds')}),
            ('goal_bridge.py', '_record_line_path_switch_locked'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'line_parked'), ('write', 'line_paths'), ('write', 'line_pending'), ('write', 'line_switch_index')}),
            ('goal_bridge.py', '_record_path_switch_locked'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'checkpoint_materialized'), ('write', 'current_path_id'), ('write', 'empty_segment_path_ids'), ('write', 'ended_at'), ('write', 'ended_reason'), ('write', 'handoff'), ('write', 'handoff_history'), ('write', 'last_recovery_revision'), ('write', 'parked'), ('write', 'path_has_accepted'), ('write', 'paths'), ('write', 'pending_switch'), ('write', 'progress_watermark'), ('write', 'stagnation_evidence'), ('write', 'switch_pending')}),
            ('goal_bridge.py', '_record_ruling_locked'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'checkpoint_materialized'), ('write', 'checkpoint_materialized'), ('write', 'handoff'), ('write', 'handoff_history'), ('write', 'last_recovery_revision'), ('write', 'parked'), ('write', 'pending_switch'), ('write', 'rules_version'), ('write', 'switch_pending'), ('write', 'unauthorized_attempts')}),
            ('goal_bridge.py', '_record_ruling_locked_legacy'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'checkpoint_materialized'), ('write', 'checkpoint_materialized'), ('write', 'rules_version'), ('write', 'scope_ruling'), ('write', 'unauthorized_attempts')}),
            ('goal_bridge.py', '_record_scope_ruling'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'scope_ruling'), ('write', 'scope_ruling_history')}),
            ('goal_bridge.py', '_refresh_path_budget'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'budget_allowance'), ('read', 'budget_lines'), ('read', 'budget_triggered'), ('read', 'path_start_usage'), ('read', 'paths')}),
            ('goal_bridge.py', '_reopen_current_path_window'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('read', 'budget_allowance'), ('read', 'budget_lines'), ('read', 'budget_triggered'), ('read', 'path_start_usage'), ('write', 'consecutive_empty_paths'), ('write', 'empty_segment_path_ids'), ('write', 'ended_at'), ('write', 'ended_reason'), ('write', 'path_has_accepted'), ('write', 'reopened_at')}),
            ('goal_bridge.py', '_resume_from_park'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'ended_at'), ('write', 'ended_reason'), ('write', 'handoff'), ('write', 'handoff_history'), ('write', 'last_recovery_revision'), ('write', 'parked'), ('write', 'reopened_at')}),
            ('goal_bridge.py', '_review_limit_trigger'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'line_pending')}),
            ('goal_bridge.py', '_rules_version_disclosure'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'rules_version'), ('write', 'transition_history')}),
            ('goal_bridge.py', '_save'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'updated_at')}),
            ('goal_bridge.py', '_scan_task_artifacts'): ('原始文件按 task_ref 字符串匹配（非字符串跳过并记文件级诊断），随后仍走完整 schema 校验',
                {('get', 'task_ref')}),
            ('goal_bridge.py', '_scope_unit_ids'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('get', 'contract_sha256')}),
            ('goal_bridge.py', '_source_disclosures'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('get', 'usage_source')}),
            ('goal_bridge.py', '_status_from_artifact'): ('状态投影读取 schema 已约束的 native_dsh 版本',
                {('read', 'native_dsh')}),
            ('goal_bridge.py', '_transition'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'state'), ('write', 'transition_history')}),
            ('goal_bridge.py', '_write_checkpoint_locked'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'checkpoint_materialized'), ('write', 'ledger'), ('write', 'obligations'), ('write', 'rules_version'), ('write', 'task_ref')}),
            ('goal_bridge.py', '_write_checkpoint_locked_legacy'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'checkpoint_materialized'), ('write', 'ledger'), ('write', 'obligations'), ('write', 'rules_version'), ('write', 'task_ref')}),
            ('goal_bridge.py', 'bind_intent'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'checkpoint_materialized')}),
            ('goal_bridge.py', 'reconcile_line_markers'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'line_path_history'), ('write', 'line_paths'), ('write', 'line_pending'), ('write', 'line_switch_index'), ('write', 'trigger_id')}),
            ('goal_bridge.py', 'record_advance_round_limit_edit'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'round_limit_extensions')}),
            ('goal_bridge.py', 'record_handoff_note'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'needs_user_decision')}),
            ('goal_bridge.py', 'refusal_row'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'refusal_history'), ('write', 'refusals')}),
            ('goal_bridge.py', 'refuse_resume'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'unauthorized_attempts')}),
            ('goal_bridge.py', 'refuse_state'): ('规范化/变异工作副本（位于加载与 _save 最终门禁内）',
                {('write', 'unauthorized_attempts')}),
            ('goal_bridge.py', 'render_status_text'): ('状态文本渲染读取 handoff 运行时视图',
                {('get', 'handoff_id')}),
            ('goal_bridge.py', 'verified_task_line_path_records'): ('已校验行路径记录投影读取 trigger_review',
                {('get', 'trigger_review')}),
            ('governance_readers.py', '_learning_view'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'kind')}),
            ('governance_readers.py', '_project_loop_state'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'kind'), ('read', 'units'), ('write', 'state')}),
            ('governance_readers.py', '_project_wip'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'state'), ('read', 'units')}),
            ('governance_readers.py', '_summarize_materials'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'evidence')}),
            ('governance_readers.py', '_task_line_review_face'): ('循环/评审状态运行时视图，非目标工件字段',
                {('get', 'trigger_review')}),
            ('governance_readers.py', 'capacity'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'state')}),
            ('governance_readers.py', 'render_task_parked_guidance'): ('循环/评审状态运行时视图，非目标工件字段',
                {('read', 'trigger_review')}),
            ('loop_workflow.py', '_gate_review_locked'): ('评审记录运行时行/循环状态，非目标工件字段',
                {('get', 'reason'), ('read', 'decision'), ('read', 'evidence_ref'), ('read', 'gate'), ('read', 'result')}),
            ('review_record.py', '_existing_gate_review'): ('评审记录运行时行/循环状态，非目标工件字段',
                {('read', 'evidence_ref'), ('read', 'gate'), ('read', 'result')}),
            ('review_record.py', '_render_limit_guidance'): ('评审记录运行时行/循环状态，非目标工件字段',
                {('get', 'trigger_review')}),
        }
        def collect_schema_fields(schema):
            found = set()

            def walk(node):
                kind = node.get("kind")
                if kind in ("nullable", "special"):
                    walk(node["inner"])
                elif kind == "object":
                    for name, child in node.get("fields", {}).items():
                        found.add(name)
                        walk(child)
                elif kind == "map":
                    walk(node["values"])
                elif kind == "array":
                    walk(node["items"])

            walk(schema)
            return found

        field_names = collect_schema_fields(gb._GOAL_ARTIFACT_SCHEMA)
        self.assertTrue(field_names)
        container = re.compile(
            r"(^artifact$|path_state|^ps$|^path$|^paths$|^current$|loaded|"
            r"^data$|^view|status_path_state|^entry$|^handoff$|^pending$|"
            r"^parked_map$|^line_pending$|^line_parked$|^line_index$)")

        def base_name(node):
            while isinstance(node, ast.Attribute):
                node = node.value
            if isinstance(node, ast.Subscript):
                return base_name(node.value)
            if isinstance(node, ast.Name):
                return node.id
            return ""

        violations = []
        for filename in ("goal_bridge.py", "review_record.py",
                         "governance_readers.py", "loop_workflow.py",
                         "task_line_events.py", "dsh_goal_native.py"):
            source = (Path(infra_dir) / filename).read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                function = node.name
                if function in accessor_or_normalizer:
                    continue
                aliases = {}
                changed = True
                while changed:
                    changed = False
                    for sub in ast.walk(node):
                        if (isinstance(sub, ast.Assign)
                                and len(sub.targets) == 1
                                and isinstance(sub.targets[0], ast.Name)
                                and isinstance(sub.value, ast.Name)):
                            target = sub.targets[0].id
                            value = sub.value.id
                            root = aliases.get(value, value)
                            if (container.search(root)
                                    and aliases.get(target) != root):
                                aliases[target] = root
                                changed = True
                        elif (isinstance(sub, ast.Assign)
                              and len(sub.targets) == 1
                              and isinstance(sub.targets[0], ast.Name)
                              and isinstance(sub.value, ast.Subscript)
                              and isinstance(sub.value.slice, ast.Constant)
                              and isinstance(sub.value.slice.value, str)):
                            target = sub.targets[0].id
                            root = base_name(sub.value)
                            root = aliases.get(root, root)
                            if (container.search(root)
                                    and aliases.get(target) != root):
                                aliases[target] = root
                                changed = True
                for sub in ast.walk(node):
                    field = None
                    access = None
                    if (isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr in ("get", "pop", "setdefault")
                            and sub.args
                            and isinstance(sub.args[0], ast.Constant)
                            and isinstance(sub.args[0].value, str)
                            and sub.args[0].value in field_names):
                        root = base_name(sub.func.value)
                        root = aliases.get(root, root)
                        if container.search(root):
                            field = sub.args[0].value
                            access = sub.func.attr
                    elif (isinstance(sub, ast.Subscript)
                          and isinstance(sub.slice, ast.Constant)
                          and isinstance(sub.slice.value, str)
                          and sub.slice.value in field_names):
                        root = base_name(sub.value)
                        root = aliases.get(root, root)
                        if container.search(root):
                            field = sub.slice.value
                            access = ("write" if isinstance(sub.ctx, ast.Store)
                                      else "read")
                    if field is None:
                        continue
                    key = (filename, function)
                    allowed = allowlist.get(key)
                    if allowed is None or (access, field) not in allowed[1]:
                        violations.append(
                            (filename, getattr(sub, "lineno", 0), function,
                             field))
        return sorted(set(violations))

    def test_d_static_guard_no_untyped_artifact_field_access(self):
        violations = self._artifact_guard_violations(_INFRA_DIR)
        self.assertEqual([], violations, violations)
        files = ("goal_bridge.py", "review_record.py",
                 "governance_readers.py", "loop_workflow.py",
                 "task_line_events.py", "dsh_goal_native.py")

        def run_injected(insert_code, label):
            temp_infra = self.root / ("guard-temp-" + label)
            temp_infra.mkdir()
            for filename in files:
                shutil.copy2(_INFRA_DIR / filename, temp_infra / filename)
            source = (temp_infra / "goal_bridge.py").read_text(encoding="utf-8")
            marker = (
                'def goal_status(goal_id, *, governance_dir, state_dir=None,\n'
                '                config=None) -> dict:\n'
                '    """Machine-readable bridge state for one goal."""\n')
            self.assertIn(marker, source)
            injected = marker + insert_code + "\n"
            (temp_infra / "goal_bridge.py").write_text(
                source.replace(marker, injected, 1), encoding="utf-8")
            return self._artifact_guard_violations(temp_infra)

        def assert_detected(insert_code, label, field="refusals"):
            red = run_injected(insert_code, label)
            self.assertIn(("goal_bridge.py", "goal_status", field),
                          [(item[0], item[2], item[3]) for item in red],
                          (label, red))

        assert_detected(
            '    _untyped_probe = artifact.get("refusals")',
            "get")
        assert_detected(
            '    _untyped_probe = artifact.pop("refusals", None)',
            "pop")
        assert_detected(
            '    _untyped_probe = artifact.setdefault("refusals", [])',
            "setdefault")
        assert_detected(
            '    artifact["refusals"] = []',
            "write")
        assert_detected(
            '    _alias_probe = artifact\n'
            '    _untyped_probe = _alias_probe["refusals"]',
            "alias")
        assert_detected(
            '    _untyped_probe = artifact.get("accepted_at_park")',
            "schema-field", field="accepted_at_park")
        # Negative injections: typed accessor calls (direct and via a local
        # alias) are the approved boundary and must not be flagged.
        for label, code in (
                ("typed", '    _typed_probe = goal_field_checked(artifact, '
                          '"refusals", "path_state.refusals", "int")'),
                ("typed-alias", '    _alias = artifact\n'
                                '    _typed_probe = goal_field_checked('
                                '_alias, "refusals", '
                                '"path_state.refusals", "int")')):
            red = run_injected(code, label)
            self.assertEqual([], red, (label, red))


class Round10ReworkTests(Fix717TestCase):
    """Review round 10 rework: M10-01..04, declarative schema A-D, N10-02..04."""

    GOAL_ID = "goal-fix717"
    LINE = TASK + ":G6"
    LEAF_KINDS = (
        "string", "nullable_string", "nonnegative_int", "finite_number",
        "nonnegative_finite_number", "boolean", "enum")

    def _start_gate6(self, root, unit_id=TASK, gate="G6"):
        loop_workflow.start(
            root, unit_id=unit_id, task=unit_id, tier="inner", gate=gate,
            goal="Deliver " + unit_id,
            acceptance="The specified behavior is observed")

    def _parked_entry(self, gate="G6", parked_at="2026-12-27T00:00:00",
                      line=None, token="park-token"):
        line = line or "{0}:{1}".format(TASK, gate)
        return {
            line: {
                "trigger_id": token,
                "parked_at": parked_at,
                "handoff": {
                    "trigger_id": token,
                    "trigger_review": "REVIEW-{0}-R3".format(TASK)}}}

    def _bound_data(self, *, revision=1, state="RUNNING", path_state=None):
        import hashlib
        intent = "Deliver " + TASK
        data = {
            "schema_version": 1, "goal_id": self.GOAL_ID,
            "task_ref": TASK, "state": state, "revision": revision,
            "rules_version": _ACTIVE_VERSION,
            "budget_config": {"rounds": {
                "limit": 10, "warn_ratio": 0.6,
                "danger_ratio": 0.8, "source": "default"}},
            "budget_consumption": {}, "ledger": {},
            "obligations": [], "scope_ruling": {},
            "transition_history": [], "unauthorized_attempts": [],
            "checkpoint_materialized": False,
            "path_state": path_state or _default_path_state(),
            "original_intent": intent,
            "intent_sha256": hashlib.sha256(
                intent.encode("utf-8")).hexdigest(),
            "contract_sha256": "a" * 64,
            "created_at": "2026-12-27T00:00:00",
            "updated_at": "2026-12-27T00:00:00",
        }
        return data

    def _bound_leaf_baseline(self):
        data = self._bound_data()
        data["native_dsh"] = {
            "session_id": "session-1", "revision": 2,
            "profile_sha256": "b" * 64}
        data["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "SETTLED",
            "dimensions": ["tokens"], "resumed_revision": 2,
            "observation": {
                "sessions": 1, "open_steps": 0, "missing_sessions": 0,
                "missing_usage": 0, "flush_failures": 0}}
        data["direct_work"] = {
            "work_package_id": "WP-1", "criterion_id": "CR-1",
            "preflight_receipt_sha256": "c" * 64}
        return data

    def _ordinary_data(self):
        return {
            "schema_version": 1, "goal_id": self.GOAL_ID,
            "task_ref": TASK, "state": "RUNNING", "revision": 1,
            "rules_version": _ACTIVE_VERSION, "budget_config": {},
            "budget_consumption": {}, "scope_ruling": {},
            "unauthorized_attempts": [], "obligations": [],
            "checkpoint_materialized": False,
            "transition_history": [], "path_state": _default_path_state(),
        }

    def _write_data(self, root, data, goal_id=None):
        goal_id = goal_id or self.GOAL_ID
        path = (Path(root) / ".governance" / "goal-bridge" /
                (goal_id + ".json"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=True),
                        encoding="utf-8")
        return path

    def _dsh_setup(self, root):
        _prepare_project(root)
        import hashlib
        objective = "完成真实用户旅程。\n  保留原始空格。 "
        contract = {
            "release_version": "1.0", "artifact": "product.txt",
            "entrypoint": "/", "producer": "builder",
            "verifier": "independent-qa",
            "criteria": {"journey": "The user can complete the main journey"}}
        budget = {"max_rounds": 10, "max_tokens": 1000, "max_seconds": 60}
        profile = {
            "schema_version": 1,
            "intent_sha256": hashlib.sha256(
                objective.encode("utf-8")).hexdigest(),
            "budget": budget, "contract": contract}
        profile_path = Path(root) / ".governance" / "dsh-goal.json"
        profile_path.write_text(json.dumps(profile), encoding="utf-8")
        request = {
            "schema_version": 1, "action": "admit",
            "session_id": "native-session",
            "goal_id": "native-goal-fix717", "revision": 1,
            "objective": objective, "max_rounds": 10,
            "usage": {"rounds": 0}}
        return request, profile_path

    def _native(self, root, request):
        env = os.environ.copy()
        for switch in ("GOVERNANCE_GOAL_BRIDGE",
                       "GOVERNANCE_GOAL_BRIDGE_DISABLED"):
            env.pop(switch, None)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(_INFRA_DIR / "dsh_goal_native.py"),
             "--project-root", str(root)],
            input=json.dumps(request).encode("utf-8"),
            capture_output=True, env=env, timeout=30)
        self.assertEqual(0, proc.returncode,
                         proc.stdout.decode("utf-8", "replace")
                         + proc.stderr.decode("utf-8", "replace"))
        self.assertNotIn(b"Traceback", proc.stderr)
        return json.loads(proc.stdout)

    def _write_runtime(self, root, units):
        gov = Path(root) / ".governance"
        gov.mkdir(parents=True, exist_ok=True)
        (gov / "flow-unit-runtime.json").write_text(
            json.dumps({"flow_units": units}), encoding="utf-8")

    def _progress_unit(self, unit_id=None, *, approved=1):
        unit_id = unit_id or self.GOAL_ID
        return {
            "flow_unit_id": unit_id, "task_id": TASK,
            "runtime_status": "active", "gate_history": [
                {"gate": "G9", "result": "APPROVED",
                 "decision": "advance", "actor": "reviewer",
                 "evidence_ref": "review.log"}
                for _ in range(approved)],
            "gate_state": {"gate_id": "G9", "status": "pending",
                           "last_result": "APPROVED"},
            "loop_state": {"last_gate_result": "APPROVED"},
        }

    # ── M10-01: accepted baselines are fully typed and fail closed ─────

    def test_m10_01_accepted_baselines_strict_and_resume_positive(self):
        baseline_marker = {
            "delivery_pass": False,
            "units": {self.GOAL_ID: {
                "gate_count": 1, "approved_count": 1,
                "completed": False, "review_active": False,
                "last_result": "APPROVED"}}}
        for label, units in (
                ("units-array", ["bad"]),
                ("unit-entry-array", {self.GOAL_ID: ["bad"]}),
                ("gate-count-string", {self.GOAL_ID: {
                    "gate_count": "bad", "approved_count": 1,
                    "completed": False}}),
                ("approved-count-array", {self.GOAL_ID: {
                    "gate_count": 1, "approved_count": [1],
                    "completed": False}}),
                ("completed-string", {self.GOAL_ID: {
                    "gate_count": 1, "approved_count": 1,
                    "completed": "yes"}})):
            with self.subTest(entry="parked-" + label):
                root = self.root / ("m1001-park-" + label)
                _prepare_project(root)
                self._write_runtime(root, [self._progress_unit()])
                path_state = _default_path_state()
                path_state.update({
                    "parked": True,
                    "handoff": {
                        "handoff_id": "h" * 16,
                        "trigger_id": "trig-park",
                        "parked_at": "2026-12-27T00:00:00",
                        "accepted_at_park": {
                            "delivery_pass": False, "units": units},
                    },
                })
                data = self._bound_data(
                    state="PARKED", path_state=path_state)
                path = self._write_data(root, data)
                before = path.read_bytes()
                result = gb.record_execution(
                    self.GOAL_ID, rounds=2,
                    governance_dir=Path(root) / ".governance")
                self.assertIn("error", result, result)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 result.get("code"), result)
                detail = str(result.get("detail") or "")
                self.assertIn("path_state.handoff.accepted_at_park.units",
                              detail)
                self.assertIn(str(path), detail)
                self.assertEqual(before, path.read_bytes())
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual("PARKED", saved["state"])
                self.assertTrue(saved["path_state"]["parked"])

        # accepted_at_trigger uses the same nested unit validation.
        for label, marker in (
                ("trigger-units-array", {"units": ["bad"]}),
                ("trigger-count-string", {"units": {self.GOAL_ID: {
                    "approved_count": "bad", "completed": False}}})):
            with self.subTest(entry=label):
                root = self.root / ("m1001-trigger-" + label)
                _prepare_project(root)
                self._write_runtime(root, [self._progress_unit()])
                path_state = _default_path_state()
                path_state.update({
                    "switch_pending": True,
                    "pending_switch": {
                        "trigger_id": "trig-1", "reason": "fixture",
                        "accepted_at_trigger": marker},
                })
                data = self._bound_data(path_state=path_state)
                path = self._write_data(root, data)
                before = path.read_bytes()
                result = gb.record_execution(
                    self.GOAL_ID, rounds=2,
                    governance_dir=Path(root) / ".governance")
                self.assertIn("error", result, result)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 result.get("code"), result)
                detail = str(result.get("detail") or "")
                self.assertIn("path_state.pending_switch.accepted_at_trigger",
                              detail)
                self.assertIn(str(path), detail)
                self.assertEqual(before, path.read_bytes())

        # Positive: matching old baseline does not falsely resume; a real
        # new accepted result still resumes the parked goal.
        root = self.root / "m1001-positive"
        _prepare_project(root)
        self._write_runtime(root, [self._progress_unit(approved=1)])
        path_state = _default_path_state()
        path_state.update({
            "parked": True,
            "handoff": {
                "handoff_id": "h" * 16,
                "trigger_id": "trig-park",
                "parked_at": "2026-12-27T00:00:00",
                "accepted_at_park": baseline_marker,
            },
        })
        data = self._bound_data(state="PARKED", path_state=path_state)
        import hashlib
        contract = {
            "schema_version": 1, "goal_id": self.GOAL_ID,
            "release_version": "1.0", "artifact": "product.txt",
            "entrypoint": "/", "producer": "builder",
            "verifier": "independent-qa",
            "criteria": {"journey": "Main journey"}}
        contract_bytes = json.dumps(contract).encode("utf-8")
        (Path(root) / ".governance" / "delivery-contract.json").write_bytes(
            contract_bytes)
        data["contract_sha256"] = hashlib.sha256(
            contract_bytes).hexdigest()
        path = self._write_data(root, data)
        unchanged = gb.record_execution(
            self.GOAL_ID, rounds=2,
            governance_dir=Path(root) / ".governance")
        self.assertEqual(gb.CODE_GOAL_PARKED, unchanged.get("code"),
                         unchanged)
        still = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("PARKED", still["state"])
        self.assertTrue(still["path_state"]["parked"])
        self._write_runtime(root, [self._progress_unit(approved=2)])
        resumed = gb.record_execution(
            self.GOAL_ID, rounds=3,
            governance_dir=Path(root) / ".governance")
        self.assertNotIn("error", resumed, resumed)
        self.assertEqual("RUNNING", resumed.get("state"), resumed)
        self.assertEqual("accepted_after_park",
                         (resumed.get("path_review") or {}).get("reason"),
                         resumed)
        after = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("RUNNING", after["state"])
        self.assertFalse(after["path_state"]["parked"])
        self.assertEqual(after["revision"],
                         after["path_state"]["last_recovery_revision"])

    # ── M10-02: budget config values and numeric conversions are typed ──

    def test_m10_02_budget_fields_and_numeric_overflow_shared_gate(self):
        def set_limit(value):
            def mutate(data):
                data["budget_config"] = {"tokens": {
                    "limit": value, "warn_ratio": 0.6,
                    "danger_ratio": 0.8, "source": "default"}}
            return mutate

        def set_consumption(value):
            def mutate(data):
                data["budget_consumption"] = {"tokens": {
                    "used": value, "limit": 1000, "share": 0.0,
                    "zone": "safe", "source": "default"}}
            return mutate

        def set_scope(value, history=False):
            def mutate(data):
                ruling = {"decision": "continue",
                          "new_limits": {"tokens": value}}
                if history:
                    data["scope_ruling_history"] = [ruling]
                else:
                    data["scope_ruling"] = ruling
            return mutate

        cases = (
            ("limit-string", "budget_config['tokens'].limit",
             set_limit("bad")),
            ("limit-array", "budget_config['tokens'].limit",
             set_limit([1])),
            ("limit-bool", "budget_config['tokens'].limit",
             set_limit(True)),
            ("limit-huge", "budget_config['tokens'].limit",
             set_limit(10 ** 400)),
            ("consumption-huge", "budget_consumption['tokens'].used",
             set_consumption(10 ** 400)),
            ("scope-current-huge", "scope_ruling.new_limits['tokens']",
             set_scope(10 ** 400)),
            ("scope-history-array",
             "scope_ruling_history[0].new_limits['tokens']",
             set_scope([1], history=True)),
        )
        for label, expected_field, mutate in cases:
            for bound in (False, True):
                with self.subTest(case=label, bound=bound):
                    root = self.root / ("m1002-{0}-{1}".format(
                        label, "bound" if bound else "ordinary"))
                    _prepare_project(root)
                    data = (self._bound_data() if bound
                            else self._ordinary_data())
                    mutate(data)
                    path = self._write_data(root, data)
                    before = path.read_bytes()
                    gov = Path(root) / ".governance"
                    scan = gb._scan_task_artifacts(gov, TASK)
                    self.assertEqual("shape_invalid",
                                     scan.get("status"), scan)
                    self.assertEqual(expected_field, scan.get("field"),
                                     scan)
                    loaded, error = gb._load_artifact(
                        path, self.GOAL_ID, gb.DEFAULT_BUDGET_CONFIG)
                    self.assertIsNone(loaded, error)
                    self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                     error.get("code"), error)
                    self.assertIn(expected_field,
                                  str(error.get("detail") or ""))
                    for extra_args in ((), ("--text",)):
                        proc = _run_cli(
                            root, "goal-bridge", "--action", "status",
                            "--goal", self.GOAL_ID, *extra_args)
                        self.assertEqual(2, proc.returncode,
                                         proc.stdout + proc.stderr)
                        self.assertNotIn("Traceback",
                                         proc.stdout + proc.stderr)
                        payload = json.loads(proc.stdout)
                        self.assertEqual(
                            gb.CODE_SCHEMA_VIOLATION,
                            payload.get("code"), payload)
                        detail = str(payload.get("detail") or "")
                        self.assertIn(expected_field, detail)
                        self.assertIn(str(path), detail)
                    for action in ("checkpoint", "record"):
                        argv = ["goal-bridge", "--action", action,
                                "--goal", self.GOAL_ID]
                        if action == "record":
                            argv += ["--rounds", "1"]
                        proc = _run_cli(root, *argv)
                        self.assertEqual(2, proc.returncode,
                                         proc.stdout + proc.stderr)
                        self.assertNotIn("Traceback",
                                         proc.stdout + proc.stderr)
                        payload = json.loads(proc.stdout)
                        self.assertEqual(
                            gb.CODE_SCHEMA_VIOLATION,
                            payload.get("code"), payload)
                        self.assertIn(expected_field,
                                      str(payload.get("detail") or ""))
                    self.assertEqual(before, path.read_bytes())

        # Legal legacy config without source plus historical ruling limit
        # and an explicit nullable watermark usage still works everywhere.
        root = self.root / "m1002-legal-legacy"
        _prepare_project(root)
        data = self._ordinary_data()
        data["budget_config"] = {"tokens": {
            "limit": 3_000_000, "warn_ratio": 0.6,
            "danger_ratio": 1.5}}
        data["scope_ruling"] = None
        data["scope_ruling_history"] = [{
            "decision": "extend-budget", "authorized_by": "user",
            "decided_at": "before-abort",
            "new_limits": {"tokens": 3_000_000}}]
        data["progress_watermark"] = {
            "record_seq": 0, "rounds_used": None,
            "units": {}, "delivery_pass": False,
            "no_result_streak": 0, "usage": None}
        path = self._write_data(root, data)
        gov = Path(root) / ".governance"
        self.assertEqual("ok", gb._scan_task_artifacts(gov, TASK).get("status"))
        status = gb.goal_status(self.GOAL_ID, governance_dir=gov)
        self.assertNotIn("error", status, status)
        self.assertIn("USER_LIMIT_UNMEASURED:tokens",
                      status.get("disclosures") or [])
        self.assertEqual(0, gb._round_delta(
            data, {"gate_event": False, "accepted_new": False}, None, {}))
        checkpoint = gb.write_checkpoint(
            self.GOAL_ID, governance_dir=gov)
        self.assertNotIn("error", checkpoint, checkpoint)
        record = gb.record_execution(
            self.GOAL_ID, rounds=1, governance_dir=gov)
        self.assertNotIn("error", record, record)

    # ── M10-03: DSH pre-save validation and round-limit edit history ───

    def test_m10_03_dsh_round_limit_history_prevalidated_and_idempotent(self):
        valid_edit = {
            "reason": "resume_after_rounds_exhausted",
            "old_max_rounds": 10, "new_max_rounds": 20,
            "rounds_started": 10}
        bad_histories = (
            ("element", ["bad"],
             "path_state.paths[0].round_limit_extensions[0]"),
            ("count-string", [{
                "old_max_rounds": "10", "new_max_rounds": 20,
                "rounds_started": 10,
                "reason": "resume_after_rounds_exhausted"}],
             "path_state.paths[0].round_limit_extensions[0].old_max_rounds"),
            ("count-negative", [{
                "old_max_rounds": 10, "new_max_rounds": 20,
                "rounds_started": -1,
                "reason": "resume_after_rounds_exhausted"}],
             "path_state.paths[0].round_limit_extensions[0].rounds_started"),
            ("reason-array", [{
                "old_max_rounds": 10, "new_max_rounds": 20,
                "rounds_started": 10, "reason": ["bad"]}],
             "path_state.paths[0].round_limit_extensions[0].reason"),
        )
        for label, history, expected_field in bad_histories:
            with self.subTest(case=label):
                root = self.root / ("m1003-bad-" + label)
                root.mkdir()
                request, _profile = self._dsh_setup(root)
                admitted = self._native(root, request)
                self.assertEqual(("ALLOW", "ADMITTED"),
                                 (admitted["status"], admitted["code"]))
                path = (Path(root) / ".governance" / "goal-bridge" /
                        (request["goal_id"] + ".json"))
                data = json.loads(path.read_text(encoding="utf-8"))
                data["path_state"]["paths"][0][
                    "round_limit_extensions"] = history
                path.write_text(json.dumps(data), encoding="utf-8")
                before = path.read_bytes()
                result = self._native(root, {
                    **request, "revision": 2,
                    "usage": {"rounds": 2},
                    "adapter_round_limit_edit": valid_edit})
                self.assertEqual(("HOLD", "STATE_INVALID"),
                                 (result["status"], result["code"]), result)
                self.assertEqual(before, path.read_bytes())
                self.assertEqual(
                    1, json.loads(path.read_text(encoding="utf-8"))
                    ["native_dsh"]["revision"])

        # Positive: valid edit persisted, duplicate edit not appended.
        root = self.root / "m1003-positive"
        root.mkdir()
        request, _profile = self._dsh_setup(root)
        admitted = self._native(root, request)
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (admitted["status"], admitted["code"]))
        first = self._native(root, {
            **request, "revision": 2, "usage": {"rounds": 2},
            "adapter_round_limit_edit": valid_edit})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (first["status"], first["code"]), first)
        path = (Path(root) / ".governance" / "goal-bridge" /
                (request["goal_id"] + ".json"))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, len(saved["path_state"][
            "paths"][0]["round_limit_extensions"]))
        self.assertEqual(1, len(saved["path_state"][
            "round_limit_extensions"]))
        entry = saved["path_state"]["paths"][0][
            "round_limit_extensions"][0]
        self.assertEqual(10, entry["old_max_rounds"])
        self.assertEqual(20, entry["new_max_rounds"])
        self.assertEqual(10, entry["rounds_started"])
        self.assertEqual("resume_after_rounds_exhausted", entry["reason"])
        duplicate = self._native(root, {
            **request, "revision": 3, "usage": {"rounds": 3},
            "adapter_round_limit_edit": valid_edit})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (duplicate["status"], duplicate["code"]), duplicate)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, len(saved["path_state"][
            "paths"][0]["round_limit_extensions"]))
        self.assertEqual(1, len(saved["path_state"][
            "round_limit_extensions"]))

    def test_n10_03_tree_settle_real_entry_bad_and_positive(self):
        observation = {
            "sessions": 2, "open_steps": 1, "missing_sessions": 0,
            "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "ab" * 16, "observation": observation}
        tail = {**tree, "observation": {
            **observation, "open_steps": 0, "missing_usage": 1}}

        def prepare(root):
            root.mkdir()
            request, _profile = self._dsh_setup(root)
            admitted = self._native(root, {
                **request,
                "usage": {"rounds": 1, "tokens": 600, "seconds": 5}})
            self.assertEqual(("ALLOW", "ADMITTED"),
                             (admitted["status"], admitted["code"]))
            runtime = Path(root) / ".governance" / "flow-unit-runtime.json"
            payload = json.loads(runtime.read_text(encoding="utf-8"))
            payload["flow_units"].append({
                "flow_unit_id": "child-1",
                "parent_unit_id": request["goal_id"],
                "task_id": request["goal_id"],
                "runtime_status": "active", "gate_history": [],
                "gate_state": {"gate_id": "G9", "status": "pending",
                               "last_result": None},
                "loop_state": {"last_gate_result": None}})
            runtime.write_text(json.dumps(payload), encoding="utf-8")
            stopped = self._native(root, {
                **request, "action": "tree-stop", "revision": 1,
                "tree": tree,
                "usage": {"rounds": 1, "tokens": 1025, "seconds": 59}})
            self.assertEqual(("HOLD", "PATH_SWITCH_REQUIRED"),
                             (stopped["status"], stopped["code"]), stopped)
            return request, Path(root) / ".governance" / "goal-bridge" / (
                request["goal_id"] + ".json")

        root_bad = self.root / "n1003-bad-settle"
        request, path = prepare(root_bad)
        data = json.loads(path.read_text(encoding="utf-8"))
        # An invalid path round-limit history element is present only in
        # the artifact; the tree-settle entry must reject it at the load
        # boundary without saving a new tree tail.
        data["path_state"]["paths"][0]["round_limit_extensions"] = [
            {"at": 5}]
        path.write_text(json.dumps(data), encoding="utf-8")
        before = path.read_bytes()
        bad = self._native(root_bad, {
            **request, "action": "tree-settle", "revision": 1,
            "tree": tail,
            "usage": {"rounds": 1, "tokens": 1063, "seconds": 60}})
        self.assertEqual(("HOLD", "STATE_INVALID"),
                         (bad["status"], bad["code"]), bad)
        self.assertEqual(before, path.read_bytes())

        root_ok = self.root / "n1003-ok-settle"
        request, path = prepare(root_ok)
        before = path.read_bytes()
        settled = self._native(root_ok, {
            **request, "action": "tree-settle", "revision": 1,
            "tree": tail,
            "usage": {"rounds": 1, "tokens": 1063, "seconds": 60}})
        self.assertEqual(("HOLD", "TREE_TAIL_RECORDED"),
                         (settled["status"], settled["code"]), settled)
        self.assertNotEqual(before, path.read_bytes())
        self.assertEqual("INCOMPLETE",
                         settled["tree_stop"]["status"])

    # ── M10-04: read/write normalization symmetry and path dedup ───────

    def test_m10_04_read_write_normalization_empty_segment_identity(self):
        import copy
        for label, explicit_current in (
                ("explicit-current", True),
                ("derived-current", False)):
            with self.subTest(identity=label):
                root = self.root / ("m1004-" + label)
                _prepare_project(root)
                path_state = {
                    "paths": [{
                        "path_id": "p-existing",
                        "switch_type": "narrow-step",
                        "idea": "previous approach",
                        "work_rounds": 0, "accepted_results": 0,
                        "path_start_usage": {}, "budget_allowance": {},
                        "budget_triggered": {}}],
                    "switch_pending": True,
                    "pending_switch": {
                        "trigger_id": "tok", "reason": "fixture"},
                }
                if explicit_current:
                    path_state["current_path_id"] = "p-existing"
                data = self._ordinary_data()
                data["path_state"] = dict(path_state)
                path = self._write_data(root, data)
                original = json.loads(path.read_text(encoding="utf-8"))
                before = path.read_bytes()
                read_artifact = copy.deepcopy(original)
                read_ps = gb._as_path_state(read_artifact, copy_state=True)
                self.assertEqual(original, read_artifact)
                write_artifact = copy.deepcopy(original)
                write_ps = gb._as_path_state(write_artifact)
                for ps in (read_ps, write_ps):
                    self.assertEqual("p-existing", ps["current_path_id"])
                    self.assertEqual(["p-existing"],
                                     ps["empty_segment_path_ids"])
                gov = Path(root) / ".governance"
                status = gb.goal_status(self.GOAL_ID, governance_dir=gov)
                self.assertNotIn("error", status, status)
                self.assertEqual(["p-existing"],
                                 status["path_state"][
                                     "empty_segment_path_ids"])
                checkpoint = gb.write_checkpoint(
                    self.GOAL_ID, governance_dir=gov)
                self.assertNotIn("error", checkpoint, checkpoint)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual("p-existing",
                                 saved["path_state"]["current_path_id"])
                self.assertEqual(["p-existing"],
                                 saved["path_state"][
                                     "empty_segment_path_ids"])
                # Rewrite the exact original fixture for the real target
                # path-switch checks.
                path.write_bytes(before)
                duplicate = gb.record_path_switch(
                    self.GOAL_ID, path_id="path-2",
                    switch_type="narrow-step",
                    idea="Another narrow step",
                    stagnation_evidence="trigger_id=tok",
                    unresolved_findings="Still failing",
                    governance_dir=gov)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 duplicate.get("code"), duplicate)
                self.assertEqual(before, path.read_bytes())
                allowed = gb.record_path_switch(
                    self.GOAL_ID, path_id="path-2",
                    switch_type="probe-prototype",
                    idea="Probe the unknown",
                    stagnation_evidence="trigger_id=tok",
                    unresolved_findings="Still failing",
                    governance_dir=gov)
                self.assertNotIn("error", allowed, allowed)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(["p-existing", "path-2"],
                                 saved["path_state"][
                                     "empty_segment_path_ids"])
                self.assertEqual("path-2",
                                 saved["path_state"]["current_path_id"])

        # Explicit [] stays [] in both normalizers and checkpoint.
        root = self.root / "m1004-explicit-empty"
        _prepare_project(root)
        data = self._ordinary_data()
        data["path_state"] = {
            "current_path_id": "p-existing",
            "paths": [{"path_id": "p-existing", "switch_type": None}],
            "empty_segment_path_ids": [],
        }
        path = self._write_data(root, data)
        read_artifact = json.loads(path.read_text(encoding="utf-8"))
        gb._as_path_state(read_artifact, copy_state=True)
        write_artifact = json.loads(path.read_text(encoding="utf-8"))
        gb._as_path_state(write_artifact)
        self.assertEqual([], read_artifact["path_state"][
            "empty_segment_path_ids"])
        self.assertEqual([], write_artifact["path_state"][
            "empty_segment_path_ids"])
        gov = Path(root) / ".governance"
        self.assertNotIn("error", gb.write_checkpoint(
            self.GOAL_ID, governance_dir=gov))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual([],
                         saved["path_state"]["empty_segment_path_ids"])

    # ── A-D: declarative schema leaf samples and total validator ────────

    def _schema_leaves(self, schema=None):
        leaves = []

        def walk(node, steps, special):
            kind = node["kind"]
            if kind == "nullable":
                walk(node["inner"], steps, special)
                return
            if kind == "special":
                walk(node["inner"], steps, True)
                return
            if kind in self.LEAF_KINDS:
                leaves.append((tuple(steps), node, special))
                return
            if kind == "object":
                for name, child in node.get("fields", {}).items():
                    walk(child, list(steps) + [("field", name)], special)
                return
            if kind == "map":
                walk(node["values"],
                     list(steps) + [("map", node.get("key_sample", "key"))],
                     special)
                return
            if kind == "array":
                walk(node["items"],
                     list(steps) + [("index", 0)], special)
                return
            raise AssertionError(kind)

        walk(schema or gb._GOAL_ARTIFACT_SCHEMA, [], False)
        return leaves

    def _leaf_label(self, steps):
        label = ""
        for kind, value in steps:
            if kind == "field":
                label = label + "." + value if label else value
            elif kind == "map":
                label += "[{0!r}]".format(value)
            else:
                label += "[0]"
        return label

    def _legal_leaf(self, node):
        kind = node["kind"]
        if kind in ("string", "nullable_string"):
            return "x"
        if kind in ("nonnegative_int", "finite_number",
                    "nonnegative_finite_number"):
            return 0
        if kind == "boolean":
            return False
        if kind == "enum":
            return node["values"][0]
        raise AssertionError(kind)

    def _wrong_leaf(self, node):
        kind = node["kind"]
        if kind in ("string", "nullable_string"):
            return 123
        if kind == "nonnegative_int":
            return "not-an-int"
        if kind in ("finite_number", "nonnegative_finite_number"):
            return "not-a-number"
        if kind == "boolean":
            return "not-a-bool"
        if kind == "enum":
            return 123
        raise AssertionError(kind)

    def _boundary_leaf(self, node):
        kind = node["kind"]
        if kind in ("string", "nullable_string"):
            return "\ud800"
        if kind == "nonnegative_int":
            return -1
        if kind in ("finite_number", "nonnegative_finite_number"):
            return 10 ** 400
        if kind == "boolean":
            return 2
        if kind == "enum":
            values = node["values"]
            candidate = "__not_in_schema_enum__"
            while candidate in values:
                candidate += "_x"
            return candidate
        raise AssertionError(kind)

    def _new_container(self, kind):
        if kind in ("field", "map"):
            return {}
        if kind == "index":
            return []
        raise AssertionError(kind)

    def _container_ok(self, value, next_kind):
        if next_kind in ("field", "map"):
            return isinstance(value, dict)
        return isinstance(value, list)

    def _materialize(self, data, steps, leaf):
        cur = data
        for index, (kind, value) in enumerate(steps):
            last = index == len(steps) - 1
            if kind == "field":
                if last:
                    if value not in cur:
                        cur[value] = self._legal_leaf(leaf)
                    return
                nxt = steps[index + 1]
                if value not in cur or not self._container_ok(
                        cur[value], nxt[0]):
                    cur[value] = self._new_container(nxt[0])
                cur = cur[value]
            elif kind == "map":
                if last:
                    if value not in cur:
                        cur[value] = self._legal_leaf(leaf)
                    return
                nxt = steps[index + 1]
                if value not in cur or not self._container_ok(
                        cur[value], nxt[0]):
                    cur[value] = self._new_container(nxt[0])
                cur = cur[value]
            else:
                if last:
                    if not cur:
                        cur.append(self._legal_leaf(leaf))
                    return
                nxt = steps[index + 1]
                if not cur or not self._container_ok(cur[0], nxt[0]):
                    if cur:
                        cur[0] = self._new_container(nxt[0])
                    else:
                        cur.append(self._new_container(nxt[0]))
                cur = cur[0]

    def _set_leaf(self, data, steps, value):
        cur = data
        for index, (kind, key) in enumerate(steps):
            last = index == len(steps) - 1
            if kind == "field":
                if last:
                    cur[key] = value
                    return
                cur = cur[key]
            elif kind == "map":
                if last:
                    cur[key] = value
                    return
                cur = cur[key]
            else:
                if last:
                    cur[0] = value
                    return
                cur = cur[0]

    def _cmd_status(self, gov, *, text):
        import contextlib
        import io as _io
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf), \
                contextlib.redirect_stderr(buf):
            code = gb.cmd_goal_bridge(
                types.SimpleNamespace(
                    action="status", goal=self.GOAL_ID, text=text,
                    clear_obligations=False),
                governance_dir=gov)
        return code, buf.getvalue()

    def test_schema_mechanical_leaf_samples(self):
        import copy
        leaves = self._schema_leaves()
        self.assertGreater(len(leaves), 300)
        root = self.root / "schema-samples"
        root.mkdir()
        _prepare_project(root)
        gov = Path(root) / ".governance"
        path = gov / "goal-bridge" / (self.GOAL_ID + ".json")
        log_path = os.environ.get("SPG_R11_LEAF_LOG")
        report = []
        generic_count = special_count = 0
        generic_bad_ok = generic_legal_ok = 0
        special_ok = 0
        bound_roots = {
            "original_intent", "intent_sha256", "contract_sha256",
            "native_dsh", "tree_stop", "direct_work"}
        for steps, leaf, special in leaves:
            label = self._leaf_label(steps)
            first = steps[0][1] if steps and steps[0][0] == "field" else ""
            baseline = (self._bound_leaf_baseline() if first in bound_roots
                        else self._ordinary_data())
            if special:
                special_count += 1
                legal = copy.deepcopy(baseline)
                self._materialize(legal, steps, leaf)
                bad = copy.deepcopy(legal)
                self._set_leaf(bad, steps, self._wrong_leaf(leaf))
                boundary = copy.deepcopy(legal)
                self._set_leaf(boundary, steps, self._boundary_leaf(leaf))
                results = []
                for variant, mutated in (("wrong", bad),
                                         ("boundary", boundary)):
                    self._write_data(root, mutated)
                    summary = gb._line_review_summary(
                        json.loads(path.read_text(encoding="utf-8")),
                        artifact_path=str(path))
                    entry = (summary.get("line_pending") or {}).get(
                        "line-key") or {}
                    ok = "unverified" in entry
                    results.append(ok)
                    self.assertTrue(
                        ok, (label, variant, entry))
                    self.assertIn(
                        label, str(entry.get("unverified") or ""),
                        (label, variant, entry))
                self._write_data(root, legal)
                summary = gb._line_review_summary(
                    json.loads(path.read_text(encoding="utf-8")),
                    artifact_path=str(path))
                legal_ok = "unverified" not in (
                    (summary.get("line_pending") or {}).get("line-key") or {})
                self.assertTrue(legal_ok, (label, summary))
                special_ok += 1 if all(results) and legal_ok else 0
                report.append("{0}\tconsumer-special\tbad={1}\tlegal={2}"
                              .format(label, all(results), legal_ok))
                continue
            generic_count += 1
            legal = copy.deepcopy(baseline)
            self._materialize(legal, steps, leaf)
            # legal sample passes loader, scanner, JSON/text status and
            # one business entry.
            self._write_data(root, legal)
            loaded, error = gb._load_artifact(
                path, self.GOAL_ID, gb.DEFAULT_BUDGET_CONFIG)
            self.assertIsNone(error, (label, "legal-load", error))
            self.assertIsNotNone(loaded, label)
            scan = gb._scan_task_artifacts(gov, TASK)
            self.assertEqual("ok", scan.get("status"),
                             (label, "legal-scan", scan))
            code, out = self._cmd_status(gov, text=False)
            self.assertEqual(0, code, (label, "legal-json", out))
            payload = json.loads(out)
            self.assertNotIn("error", payload, (label, payload))
            code_text, out_text = self._cmd_status(gov, text=True)
            self.assertEqual(0, code_text, (label, "legal-text", out_text))
            self.assertIn("state=RUNNING", out_text, (label, out_text))
            business = gb.write_checkpoint(self.GOAL_ID, governance_dir=gov)
            self.assertNotIn("error", business,
                             (label, "legal-business", business))
            legal_ok = True
            generic_legal_ok += 1
            # wrong-type and out-of-range samples reject at every entry
            # and leave the artifact bytes untouched.
            for variant, bad_value in (
                    ("wrong", self._wrong_leaf(leaf)),
                    ("boundary", self._boundary_leaf(leaf))):
                bad = copy.deepcopy(legal)
                self._set_leaf(bad, steps, bad_value)
                self._write_data(root, bad)
                before = path.read_bytes()
                loaded_bad, error = gb._load_artifact(
                    path, self.GOAL_ID, gb.DEFAULT_BUDGET_CONFIG)
                self.assertIsNone(loaded_bad, (label, variant))
                self.assertIsNotNone(error, (label, variant))
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 error.get("code"), (label, variant, error))
                detail = str(error.get("detail") or "")
                self.assertIn(label, detail, (label, variant, detail))
                self.assertIn(str(path), detail, (label, variant, detail))
                scan_bad = gb._scan_task_artifacts(gov, TASK)
                if label == "task_ref":
                    # N11-01: a non-string task_ref cannot bind to any
                    # task, so the shared scanner skips it (a lone-surrogate
                    # string is just an unbound other-task value).
                    self.assertEqual("no_match", scan_bad.get("status"),
                                     (label, variant, scan_bad))
                    self.assertEqual([], scan_bad.get("artifacts"),
                                     (label, variant, scan_bad))
                    if variant == "wrong":
                        self.assertTrue(any(
                            str(path) == entry.get("path")
                            and "task_ref" in str(entry.get("error"))
                            for entry in scan_bad.get("unreadable") or []),
                            (label, variant, scan_bad))
                else:
                    self.assertEqual("shape_invalid",
                                     scan_bad.get("status"),
                                     (label, variant, scan_bad))
                    self.assertEqual(label, scan_bad.get("field"),
                                     (label, variant, scan_bad))
                for text in (False, True):
                    code_bad, out_bad = self._cmd_status(gov, text=text)
                    self.assertEqual(2, code_bad,
                                     (label, variant, text, out_bad))
                    self.assertNotIn("Traceback", out_bad,
                                     (label, variant, text))
                    payload_bad = json.loads(out_bad)
                    self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                     payload_bad.get("code"),
                                     (label, variant, text, payload_bad))
                    self.assertIn(label,
                                  str(payload_bad.get("detail") or ""),
                                  (label, variant, text, payload_bad))
                business_bad = gb.write_checkpoint(
                    self.GOAL_ID, governance_dir=gov)
                self.assertEqual(gb.CODE_SCHEMA_VIOLATION,
                                 business_bad.get("code"),
                                 (label, variant, business_bad))
                self.assertIn(label,
                              str(business_bad.get("detail") or ""),
                              (label, variant, business_bad))
                self.assertEqual(before, path.read_bytes(),
                                 (label, variant))
                generic_bad_ok += 1
            report.append("{0}\tloader\tbad=ok\tlegal=ok".format(label))
        summary = "LEAVES={0} GENERIC={1} SPECIAL={2} BAD={3} LEGAL={4} SPECIAL_OK={5}".format(
            len(leaves), generic_count, special_count, generic_bad_ok,
            generic_legal_ok, special_ok)
        report.append(summary)
        if log_path:
            Path(log_path).write_text("\n".join(report) + "\n",
                                      encoding="utf-8")

    def test_schema_validator_total_on_random_garbage(self):
        import random
        rng = random.Random(717)
        atoms = (
            None, True, False, 0, -1, 7, 10 ** 400, 1.5,
            float("inf"), float("-inf"), float("nan"), "", "x",
            "\ud800", "__bad__", [], {}, [1, "x"], {"k": None})

        def random_value(depth):
            if depth <= 0 or rng.random() < 0.35:
                return rng.choice(atoms)
            if rng.random() < 0.5:
                return [random_value(depth - 1)
                        for _ in range(rng.randrange(0, 4))]
            return {
                rng.choice(("a", "b", "tokens", "units", "line", "x",
                            "__bad__")): random_value(depth - 1)
                for _ in range(rng.randrange(0, 4))}

        samples = [random_value(rng.randrange(1, 8)) for _ in range(400)]
        for sample in samples:
            if isinstance(sample, dict):
                # mutate a real-looking artifact too: random nested garbage
                data = self._ordinary_data()
                data["path_state"]["line_parked"] = sample
                data["budget_config"] = sample
                data["progress_watermark"] = sample
                candidates = [sample, data]
            else:
                candidates = [sample]
            for candidate in candidates:
                problem = gb._goal_artifact_shape_problem(candidate)
                if problem is not None:
                    self.assertIsInstance(problem, tuple, problem)
                    self.assertEqual(2, len(problem), problem)
                    self.assertIsInstance(problem[0], str, problem)
                    self.assertIsInstance(problem[1], str, problem)
        # Deep nesting is reported as a located problem, not RecursionError.
        deep = 0
        for _ in range(3000):
            deep = [deep]
        problem = gb._goal_artifact_shape_problem(deep)
        self.assertIsNotNone(problem)
        self.assertIsInstance(problem[0], str)
        self.assertIsInstance(problem[1], str)

    def test_n10_01_guard_paired_negative_injections(self):
        """Paired negative injections for pop/setdefault/subscript-write and
        local aliases: non-schema keys and a plain non-artifact dict alias
        must not be reported by the specified-field direct-access guard."""
        files = ("goal_bridge.py", "review_record.py",
                 "governance_readers.py", "loop_workflow.py",
                 "task_line_events.py", "dsh_goal_native.py")

        def run_injected(insert_code, label):
            temp_infra = self.root / ("guard-neg-" + label)
            temp_infra.mkdir()
            for filename in files:
                shutil.copy2(_INFRA_DIR / filename, temp_infra / filename)
            source = (temp_infra / "goal_bridge.py").read_text(encoding="utf-8")
            marker = (
                'def goal_status(goal_id, *, governance_dir, state_dir=None,\n'
                '                config=None) -> dict:\n'
                '    """Machine-readable bridge state for one goal."""\n')
            self.assertIn(marker, source)
            (temp_infra / "goal_bridge.py").write_text(
                source.replace(marker, marker + insert_code + "\n", 1),
                encoding="utf-8")
            return Round9ReworkTests._artifact_guard_violations(
                self, temp_infra)

        for label, code in (
                ("pop-other-key",
                 '    _untyped_probe = artifact.pop('
                 '"not_a_schema_field", None)'),
                ("setdefault-other-key",
                 '    _untyped_probe = artifact.setdefault('
                 '"not_a_schema_field", [])'),
                ("write-other-key",
                 '    artifact["not_a_schema_field"] = []'),
                ("alias-plain-dict",
                 '    _plain_alias = {}\n'
                 '    _untyped_probe = _plain_alias["refusals"]')):
            red = run_injected(code, label)
            self.assertEqual([], red, (label, red))

    # ── N11-01: non-string task_ref is skipped, not a scan failure ─────

    def test_n11_01_nonstring_task_ref_skipped_with_diagnostic(self):
        for label, bad_ref in (("null", None), ("number", 123),
                               ("array", [])):
            with self.subTest(ref=label):
                root = self.root / ("n1101-" + label)
                _prepare_project(root)
                gov = Path(root) / ".governance"
                valid = self._ordinary_data()
                path = self._write_data(root, valid)
                baseline = gb._scan_task_artifacts(gov, TASK)
                self.assertEqual("ok", baseline.get("status"), baseline)
                self.assertEqual(
                    [str(path)],
                    [str(item[0]) for item in baseline["artifacts"]])
                other_before = gb._scan_task_artifacts(gov, "OTHER-001")
                self.assertEqual("no_match", other_before.get("status"),
                                 other_before)
                self.assertEqual([], other_before.get("unreadable"))
                bad = self._write_data(
                    root, {"task_ref": bad_ref, "goal_id": "unrelated"},
                    goal_id="unrelated")
                scan = gb._scan_task_artifacts(gov, TASK)
                self.assertEqual("ok", scan.get("status"), scan)
                self.assertEqual(
                    [str(path)],
                    [str(item[0]) for item in scan["artifacts"]])
                loaded, error = gb._load_artifact(
                    path, self.GOAL_ID, gb.DEFAULT_BUDGET_CONFIG)
                self.assertIsNone(error, error)
                self.assertIsNotNone(loaded)
                self.assertTrue(any(
                    str(bad) == entry.get("path")
                    and "task_ref" in str(entry.get("error"))
                    for entry in scan.get("unreadable") or []), scan)
                other_after = gb._scan_task_artifacts(gov, "OTHER-001")
                self.assertEqual("no_match", other_after.get("status"),
                                 other_after)
                self.assertTrue(any(
                    str(bad) == entry.get("path")
                    for entry in other_after.get("unreadable") or []),
                    other_after)

        # A bound task artifact with a bad field still fails with the
        # located shape problem.
        root = self.root / "n1101-bound-bad"
        _prepare_project(root)
        data = self._ordinary_data()
        data["state"] = "BROKEN"
        bad_bound = self._write_data(root, data)
        scan = gb._scan_task_artifacts(Path(root) / ".governance", TASK)
        self.assertEqual("shape_invalid", scan.get("status"), scan)
        self.assertEqual("state", scan.get("field"), scan)
        detail = str(scan.get("detail") or "")
        self.assertIn(str(bad_bound), detail)
        self.assertIn("state", detail)

    # ── N11-03: pending tree_stop requires settle before native resume ──

    def test_n11_03_tree_settle_required_before_resume(self):
        observation = {
            "sessions": 2, "open_steps": 1, "missing_sessions": 0,
            "missing_usage": 0, "flush_failures": 0}
        tree = {"id": "ab" * 16, "observation": observation}
        tail = {**tree, "observation": {
            **observation, "open_steps": 0, "missing_usage": 1}}
        root = self.root / "n1103-pending-resume"
        root.mkdir()
        request, _profile = self._dsh_setup(root)
        admitted = self._native(root, {
            **request, "usage": {"rounds": 1, "tokens": 600,
                                 "seconds": 5}})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (admitted["status"], admitted["code"]), admitted)
        gov = Path(root) / ".governance"
        path = gov / "goal-bridge" / (request["goal_id"] + ".json")
        runtime = gov / "flow-unit-runtime.json"
        payload = json.loads(runtime.read_text(encoding="utf-8"))
        for unit in payload["flow_units"]:
            if unit["flow_unit_id"] == request["goal_id"]:
                unit.setdefault("gate_history", []).append({
                    "gate": "G9", "tier": "middle", "iteration": 1,
                    "result": "NEEDS_CHANGE", "decision": "iterate",
                    "actor": "reviewer", "cas_version": 0,
                    "evidence_ref": "review.log"})
                unit["gate_state"]["last_result"] = "NEEDS_CHANGE"
                unit["loop_state"]["last_gate_result"] = "NEEDS_CHANGE"
                break
        else:
            raise AssertionError("native goal unit missing")
        runtime.write_text(json.dumps(payload), encoding="utf-8")
        stopped = self._native(root, {
            **request, "action": "tree-stop", "revision": 1,
            "tree": tree,
            "usage": {"rounds": 1, "tokens": 1025, "seconds": 59}})
        self.assertEqual(("HOLD", "PATH_SWITCH_REQUIRED"),
                         (stopped["status"], stopped["code"]), stopped)
        self.assertEqual("PENDING", stopped["tree_stop"]["status"])
        runtime_payload = json.loads(runtime.read_text(encoding="utf-8"))
        for unit in runtime_payload["flow_units"]:
            if unit["flow_unit_id"] == request["goal_id"]:
                for item in unit["gate_history"]:
                    item["result"] = "APPROVED"
                    item["decision"] = "advance"
                unit["gate_state"]["last_result"] = "APPROVED"
                unit["loop_state"]["last_gate_result"] = "APPROVED"
                break
        runtime.write_text(json.dumps(runtime_payload), encoding="utf-8")
        before = path.read_bytes()
        before_revision = json.loads(
            before.decode("utf-8"))["native_dsh"]["revision"]
        blocked = self._native(root, {
            **request, "revision": 2,
            "usage": {"rounds": 2, "tokens": 1025, "seconds": 59}})
        self.assertEqual(("HOLD", "TREE_SETTLE_REQUIRED"),
                         (blocked["status"], blocked["code"]), blocked)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(
            before_revision,
            json.loads(path.read_text(encoding="utf-8"))
            ["native_dsh"]["revision"])
        settled = self._native(root, {
            **request, "action": "tree-settle", "revision": 1,
            "tree": tail,
            "usage": {"rounds": 1, "tokens": 1063, "seconds": 60}})
        self.assertEqual(("HOLD", "TREE_TAIL_RECORDED"),
                         (settled["status"], settled["code"]), settled)
        self.assertEqual("INCOMPLETE", settled["tree_stop"]["status"])
        resumed = self._native(root, {
            **request, "revision": 2,
            "usage": {"rounds": 2, "tokens": 1063, "seconds": 60}})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (resumed["status"], resumed["code"]), resumed)
        loaded, error = gb._load_artifact(
            path, request["goal_id"], gb.DEFAULT_BUDGET_CONFIG)
        self.assertIsNone(error, error)
        self.assertIsNotNone(loaded)
        self.assertEqual(2, loaded["tree_stop"]["resumed_revision"])
        follow = self._native(root, {
            **request, "revision": 3,
            "usage": {"rounds": 2, "tokens": 1063, "seconds": 60}})
        self.assertEqual(("ALLOW", "ADMITTED"),
                         (follow["status"], follow["code"]), follow)

    def test_n11_03_write_gate_rejects_pending_tree_stop_resume(self):
        root = self.root / "n1103-write-gate"
        _prepare_project(root)
        data = self._bound_leaf_baseline()
        data["tree_stop"] = {
            "id": "ab" * 16, "revision": 1, "status": "PENDING",
            "dimensions": ["tokens"], "resumed_revision": 2,
            "observation": {
                "sessions": 1, "open_steps": 0, "missing_sessions": 0,
                "missing_usage": 0, "flush_failures": 0}}
        path = self._write_data(root, data)
        before = path.read_bytes()
        with self.assertRaises(gb.GoalFieldError) as raised:
            gb._save(path, data)
        self.assertEqual("tree_stop", raised.exception.field)
        self.assertIn("resume revision", raised.exception.reason)
        self.assertIn(str(path), raised.exception.detail)
        self.assertEqual(before, path.read_bytes())


if __name__ == "__main__":
    unittest.main()
