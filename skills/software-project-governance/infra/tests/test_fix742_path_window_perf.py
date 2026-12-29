"""FIX-742: path_window anchor checks share one authority-ledger read per projection.

FIX-720 compares every review record's ``- path_window:`` line with its ledger
anchor.  FIX-729 already shares ledger reads inside one read-only status pass,
but the anchor lookup still re-read and re-hashed the whole authority ledger for
each record.  These tests pin the read-sharing contract and the unchanged
tamper detection.
"""

import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import authority_ledger as al  # noqa: E402
import governance_readers  # noqa: E402
import loop_workflow  # noqa: E402
import review_record  # noqa: E402

TASKS = ("FIX-981", "FIX-982", "FIX-983")
EVIDENCE_HEADER = """# 当前项目证据记录

| id | task | type | description | basis | artifacts | actor | date | gate | conclusion |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""


def _prepare_project(root, tasks):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text(EVIDENCE_HEADER, encoding="utf-8")
    rows = "\n".join(
        "| P0 | {0} | task line | — | 1.0 | ⏳ 待执行 |".format(task)
        for task in tasks)
    (gov / "plan-tracker.md").write_text(
        "# Fixture\n\n### 优先级一览\n"
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n"
        "| --- | --- | --- | --- | --- | --- |\n" + rows + "\n",
        encoding="utf-8")
    return gov


def _register_unit(root, task):
    loop_workflow.start(
        root, unit_id=task, task=task, tier="inner", gate="G6",
        goal="Deliver " + task,
        acceptance="The specified behavior is observed")
    report = Path(root) / "observation-{0}.md".format(task)
    report.write_text(
        "Candidate observation {0}.\n**审查结论**: **NEEDS_CHANGE**\n".format(
            task), encoding="utf-8")
    summary = review_record.write_review_record(
        task_id=task, round_n=0, result="NEEDS_CHANGE",
        report_path=report.name, reviewer="Code Reviewer",
        unit_id=task, gate_id="G6", root=root, require_loop=True)
    if summary.get("error"):
        raise AssertionError(summary)
    return Path(summary["review_file"])


def _tamper_path_window(record_path):
    path = Path(record_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines)
                 if line.startswith("- path_window: "))
    face = json.loads(lines[index][len("- path_window: "):])
    face["nc"] = 99
    lines[index] = "- path_window: " + json.dumps(
        face, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rewrite_path_window_anchor(root, review_id, *, nc):
    path = Path(root) / ".governance/authority-ledger/events.jsonl"
    events = [json.loads(raw)
              for raw in path.read_text(encoding="utf-8").splitlines()
              if raw.strip()]
    changed = False
    for event in events:
        payload = event.get("payload")
        if (event.get("kind") == "review_recorded"
                and isinstance(payload, dict)
                and payload.get("review_id") == review_id):
            anchor = dict(payload.get("path_window") or {})
            anchor["nc"] = nc
            payload["path_window"] = anchor
            changed = True
    if not changed:
        raise AssertionError("no review event for " + review_id)
    previous = al.GENESIS_HASH
    for event in events:
        event["prev_hash"] = previous
        event["hash"] = al._event_hash(event)
        previous = event["hash"]
    path.write_text(
        "".join(al._canonical_event(event) + "\n" for event in events),
        encoding="utf-8", newline="\n")
    snapshot = path.with_name("snapshot.json")
    if snapshot.exists():
        snapshot.unlink()


def _anchor_checks(trust):
    return [item for item in trust.get("checks", [])
            if item.get("check") == "path_window_anchor"]


class Fix742PathWindowPerfTests(unittest.TestCase):
    def setUp(self):
        from checks import review_fuse

        patcher = mock.patch.object(
            review_fuse, "PATH_RECORD_EFFECTIVE_DATE", date(2026, 12, 27))
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def _project(self, tasks=TASKS):
        _prepare_project(self.root, tasks)
        return {task: _register_unit(self.root, task) for task in tasks}

    def _count_ledger_reads(self):
        calls = []
        original = al._read_events_raw

        def counted(events_path):
            calls.append(Path(events_path))
            return original(events_path)

        return calls, mock.patch.object(
            al, "_read_events_raw", side_effect=counted)

    def test_one_projection_reads_authority_ledger_once_for_all_reviews(self):
        records = self._project()
        calls, patch = self._count_ledger_reads()
        with patch:
            status = governance_readers.loop_state(self.root)
        self.assertEqual(len(TASKS), len(status["units"]))
        self.assertEqual(1, len(calls), calls)
        for task, record in records.items():
            with self.subTest(task=task):
                trust = review_record.verify_review_trust(
                    record, repo_root=self.root)
                self.assertEqual("CLEAN", trust["verdict"], trust)
                self.assertEqual([], _anchor_checks(trust))

    def test_each_projection_reopens_ledger_and_sees_ledger_change(self):
        tasks = TASKS[:2]
        records = self._project(tasks)
        first_calls, first_patch = self._count_ledger_reads()
        with first_patch:
            first = governance_readers.loop_state(self.root)
        self.assertEqual(len(tasks), len(first["units"]))
        self.assertEqual(1, len(first_calls), first_calls)

        _rewrite_path_window_anchor(
            self.root, "REVIEW-{0}-R0".format(tasks[0]), nc=42)
        second_calls, second_patch = self._count_ledger_reads()
        with second_patch:
            second = governance_readers.loop_state(self.root)
        self.assertEqual(len(tasks), len(second["units"]))
        self.assertEqual(1, len(second_calls), second_calls)

        changed = review_record.verify_review_trust(
            records[tasks[0]], repo_root=self.root)
        self.assertEqual("CONFLICT", changed["verdict"], changed)
        checks = _anchor_checks(changed)
        self.assertEqual(1, len(checks), changed)
        self.assertEqual("mismatch", checks[0].get("state"))
        unchanged = review_record.verify_review_trust(
            records[tasks[1]], repo_root=self.root)
        self.assertEqual("CLEAN", unchanged["verdict"], unchanged)

    def test_shared_ledger_context_still_detects_path_window_tamper(self):
        record = self._project((TASKS[0],))[TASKS[0]]
        _tamper_path_window(record)

        trust = review_record.verify_review_trust(
            record, repo_root=self.root)
        self.assertEqual("CONFLICT", trust["verdict"], trust)
        checks = _anchor_checks(trust)
        self.assertEqual(1, len(checks), trust)
        self.assertEqual("mismatch", checks[0].get("state"))
        self.assertIn("path_window", checks[0].get("detail", ""))

        ledger = al.LedgerWriter(self.root / ".governance")
        calls, patch = self._count_ledger_reads()
        with patch:
            shared = review_record.verify_review_trust(
                record, repo_root=self.root, ledger=ledger)
        self.assertEqual("CONFLICT", shared["verdict"], shared)
        self.assertEqual(1, len(_anchor_checks(shared)), shared)
        self.assertEqual("mismatch", _anchor_checks(shared)[0].get("state"))
        self.assertEqual([], calls)

        objects = review_record.PublishedReviewObjects(
            self.root, ledger.state["reviews"])
        calls, patch = self._count_ledger_reads()
        with patch:
            published = objects.verify_record(
                record, self.root, current_worktree=False, ledger=ledger)
        self.assertEqual("CONFLICT", published["verdict"], published)
        self.assertEqual("mismatch", _anchor_checks(published)[0].get("state"))
        self.assertEqual([], calls)

    def test_public_verify_record_remains_fresh_without_shared_context(self):
        record = self._project((TASKS[0],))[TASKS[0]]
        objects = review_record.PublishedReviewObjects(self.root, ())
        clean = objects.verify_record(record, self.root, current_worktree=False)
        self.assertEqual("CLEAN", clean["verdict"], clean)
        _tamper_path_window(record)
        tampered = objects.verify_record(
            record, self.root, current_worktree=False)
        self.assertEqual("CONFLICT", tampered["verdict"], tampered)
        self.assertEqual("mismatch", _anchor_checks(tampered)[0].get("state"))

    def test_status_fast_path_budget_keeps_project_and_product_counts(self):
        import bootstrap_aggregate as ba
        import goal_bridge as gb

        self._project(TASKS[:2])
        args = ba.build_arg_parser().parse_args(
            ["--project-root", str(self.root), "--format", "json"])
        args._status_fast_path = True
        calls, ledger_patch = self._count_ledger_reads()
        index_calls = []
        original_index = gb._read_goal_artifact_files

        def counted_index(base):
            index_calls.append(Path(base))
            return original_index(base)

        buffer = io.StringIO()
        with mock.patch.object(ba.time, "monotonic", return_value=100.0), \
                mock.patch.object(gb, "_read_goal_artifact_files",
                                  side_effect=counted_index), \
                ledger_patch, redirect_stdout(buffer):
            ba.cmd_governance_bootstrap(args)
        payload = json.loads(buffer.getvalue())
        self.assertEqual([], payload.get("deferred"), payload.get("deferred"))
        project = payload.get("project")
        self.assertIsInstance(project, dict)
        self.assertIn("permission_mode", project)
        self.assertIn("product_code_completed_tasks_in_scope", project)
        self.assertIn("product_code_completed_tasks_out_of_scope", project)
        self.assertEqual(0, project["product_code_completed_tasks_in_scope"])
        self.assertEqual(0, project["product_code_completed_tasks_out_of_scope"])
        self.assertEqual(0, payload.get("duration_ms"))
        self.assertEqual(1, len(calls), calls)
        self.assertEqual(1, len(index_calls), index_calls)

    def test_obligation_prior_index_matches_fold_state_and_is_pass_scoped(self):
        from checks import loop_receipts

        class FakeLedger:
            pass

        ledger = FakeLedger()
        ledger.events = [
            {"seq": 1, "kind": "recheck_obligation_registered",
             "transaction_id": "txn-0",
             "payload": {"obligation_id": "RECHECK-A-R1",
                         "task_id": "A", "gate_scope": "A-G6"}},
            {"seq": 2, "kind": "review_recorded", "actor": "review_record",
             "transaction_id": "txn-2",
             "payload": {"review_id": "R1", "task_id": "A", "round": 0}},
            {"seq": 3, "kind": "recheck_obligation_registered",
             "transaction_id": "txn-0",
             "payload": {"obligation_id": "RECHECK-B-R1",
                         "task_id": "B", "gate_scope": "B-G6"}},
            {"seq": 4, "kind": "recheck_obligation_cleared",
             "transaction_id": "txn-0",
             "payload": {"obligation_id": "RECHECK-A-R1",
                         "task_id": "A", "gate_scope": "A-G6"}},
            {"seq": 5, "kind": "review_recorded", "actor": "review_record",
             "transaction_id": "txn-5", "payload": ["malformed-payload"]},
            {"seq": 6, "kind": "recheck_obligation_registered",
             "transaction_id": "txn-0",
             "payload": {"obligation_id": "RECHECK-C-R1",
                         "task_id": "C", "gate_scope": "C-G6"}},
            {"seq": 7, "kind": "review_recorded", "actor": "review_record",
             "transaction_id": "txn-7",
             "payload": {"review_id": "R2", "task_id": "A", "round": 1}},
        ]
        index = loop_receipts._build_ledger_review_index(ledger)
        for seq in range(1, len(ledger.events) + 1):
            expected = al.fold_state(
                ledger.events[:seq - 1])["open_recheck_obligations"]
            actual = list(index["prior_open_obligations"][seq - 1])
            self.assertEqual(expected, actual, seq)

        original = loop_receipts._build_ledger_review_index
        calls = []

        def counted(target):
            calls.append(target)
            return original(target)

        with mock.patch.object(
                loop_receipts, "_build_ledger_review_index",
                side_effect=counted):
            with governance_readers.health_snapshot():
                first = loop_receipts._ledger_review_index(ledger)
                second = loop_receipts._ledger_review_index(ledger)
            self.assertIs(first, second)
            self.assertEqual(1, len(calls), calls)
            outside_a = loop_receipts._ledger_review_index(ledger)
            outside_b = loop_receipts._ledger_review_index(ledger)
        self.assertIsNot(outside_a, outside_b)
        self.assertEqual(3, len(calls), calls)

    def test_goal_artifact_index_matches_goal_bridge_and_reads_once_per_pass(self):
        import goal_bridge as gb
        from test_fix717_task_line_window import _write_goal_artifact

        root = self.root / "goal-index"
        root.mkdir()
        _prepare_project(root, ("TASK-A", "TASK-B", "TASK-C"))
        gov = root / ".governance"
        _write_goal_artifact(root, goal_id="goal-a", task_ref="TASK-A")
        _write_goal_artifact(root, goal_id="goal-b", task_ref="TASK-B",
                             state="PAUSED")
        _write_goal_artifact(root, goal_id="goal-c", task_ref="TASK-C",
                             state="BROKEN")
        _write_goal_artifact(root, goal_id="goal-bad", task_ref=7)
        (gov / "goal-bridge" / "broken.json").write_text(
            "{not json", encoding="utf-8")
        (gov / "goal-bridge" / "array.json").write_text(
            "[]", encoding="utf-8")
        tasks = ("TASK-A", "TASK-B", "TASK-C", "OTHER-001")
        expected = {task: gb._scan_task_artifacts(gov, task) for task in tasks}
        original_index = gb._read_goal_artifact_files
        calls = []

        def counted_index(base):
            calls.append(Path(base))
            return original_index(base)

        with mock.patch.object(
                gb, "_read_goal_artifact_files", side_effect=counted_index):
            with governance_readers.health_snapshot():
                for task in tasks:
                    shared = review_record._shared_goal_artifact_scan(gov, task)
                    self.assertEqual(expected[task], shared, task)
                again = review_record._shared_goal_artifact_scan(gov, "TASK-A")
                self.assertEqual(expected["TASK-A"], again)
            self.assertEqual(1, len(calls), calls)
            calls.clear()
            outside = review_record._shared_goal_artifact_scan(gov, "TASK-A")
            self.assertEqual(expected["TASK-A"], outside)
            self.assertEqual(1, len(calls), calls)
            _write_goal_artifact(root, goal_id="goal-a", task_ref="TASK-A",
                                 state="PAUSED")
            changed = review_record._shared_goal_artifact_scan(gov, "TASK-A")
            self.assertEqual(2, len(calls), calls)
            self.assertNotEqual(outside, changed)
            self.assertIn("PAUSED", str(changed))

    def test_verified_gate_sequence_uses_loaded_ledger_for_prefix_trust(self):
        from checks import loop_receipts, review_domain
        import loop_engine

        root = self.root / "gate-seq"
        root.mkdir()
        gov = _prepare_project(root, (TASKS[0],))
        plan_path = gov / "plan-tracker.md"
        evidence_path = gov / "evidence-log.md"
        task = TASKS[0]
        unit_id = "scope-unit"
        record_path = gov / "review-{0}-R0.md".format(task)
        record_path.write_text("# Prefix observation\n- report: report.md\n",
                               encoding="utf-8")
        entries = [
            {"id": "REVIEW-{0}-R0".format(task), "filename": record_path.name,
             "registered_round": 0, "conclusion": "APPROVED",
             "unit": unit_id, "gate": None},
            {"id": "REVIEW-{0}-R1".format(task),
             "filename": "review-{0}-R1.md".format(task),
             "registered_round": 1, "conclusion": "APPROVED",
             "unit": unit_id, "gate": "G6"},
            {"id": "REVIEW-{0}-R2".format(task),
             "filename": "review-{0}-R2.md".format(task),
             "registered_round": 2, "conclusion": "APPROVED",
             "unit": unit_id, "gate": "G7"},
        ]
        ledger_records = [
            {"review_id": "REVIEW-{0}-R0".format(task), "task_id": task,
             "round": 0, "verdict": "APPROVED", "reviewer": "QA",
             "observed_loop": {"unit": unit_id, "attempt": 0}},
            {"review_id": "REVIEW-{0}-R1".format(task), "task_id": task,
             "round": 1, "verdict": "APPROVED", "reviewer": "QA"},
            {"review_id": "REVIEW-{0}-R2".format(task), "task_id": task,
             "round": 2, "verdict": "APPROVED", "reviewer": "QA"},
        ]
        fake_ledger = types.SimpleNamespace(
            events=[], integrity={"ok": True},
            state={"reviews": ledger_records,
                   "open_recheck_obligations": []})
        trust_calls = []

        class _Objects:
            def verify_record(self, record_file, root_arg, *, current_worktree,
                              record_text=None, ledger=None):
                trust_calls.append({"ledger": ledger,
                                    "record_text": record_text,
                                    "current_worktree": current_worktree})
                return {"verdict": "CLEAN"}

        objects = _Objects()
        scan = types.SimpleNamespace(
            objects_for=lambda root_arg, ledger_arg: objects)
        history = [
            {"gate": "G2", "tier": "setup", "iteration": 0,
             "decision": "advance", "result": "APPROVED", "actor": "QA",
             "evidence_ref": "review-{0}-R1.md".format(task)},
            {"gate": "G6", "tier": "setup", "iteration": 0,
             "decision": "exit", "result": "APPROVED", "actor": "QA",
             "evidence_ref": "review-{0}-R2.md".format(task)},
        ]
        unit = {
            "flow_unit_id": unit_id, "task_id": task,
            "runtime_status": "completed",
            "entry_tier": "inner", "entry_gate": "G6",
            "gate_history": history,
            "loop_state": {"return_to": None, "loop_count": 0,
                           "active_loop_tier": "inner"},
            "gate_state": {"gate_id": "G6",
                           "evidence_refs": [history[-1]["evidence_ref"]]},
        }

        class _Sources:
            def plan_path(self):
                return plan_path

            def evidence_path(self):
                return evidence_path

        reads, ledger_patch = self._count_ledger_reads()
        with mock.patch.object(review_domain, "_sources", _Sources()), \
                mock.patch.object(loop_engine, "load_loop_registry",
                                  return_value=({}, [])), \
                mock.patch.object(loop_receipts, "checked_review_ledger",
                                  return_value=fake_ledger), \
                mock.patch.object(loop_receipts, "health_receipt_scan",
                                  return_value=scan), \
                mock.patch.object(loop_workflow, "_payload",
                                  return_value={"flow_units": [unit]}), \
                ledger_patch:
            result = review_domain._verified_gate_sequence(
                gov, task, entries, {1})
        self.assertIsNone(result)
        self.assertEqual(1, len(trust_calls), trust_calls)
        self.assertIs(fake_ledger, trust_calls[0]["ledger"])
        self.assertEqual([], reads)


if __name__ == "__main__":
    unittest.main()
