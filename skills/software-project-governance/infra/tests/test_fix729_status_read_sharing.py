"""FIX-729: one status pass shares the evidence and review ledger reads."""

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import governance_readers  # noqa: E402
import governance_store as gs  # noqa: E402
import loop_workflow  # noqa: E402
from checks import loop_receipts  # noqa: E402
from governance_archive_data import GovernanceDataSource  # noqa: E402

TASKS = ("FIX-991", "FIX-992", "FIX-993")
DAY = "2026-12-27"
GOAL_TEXT = (
    "目标对齐：任务级审查线的换路径登记、窗口重算与停放解停统一按任务"
    "校验，与项目过程自动、到限不停下问用户的目标一致。"
)
BASIS = "事实依据：本用例守护任务级审查线的共享读取"

EVIDENCE_HEADER = """# 当前项目证据记录

| id | task | type | description | basis | artifacts | actor | date | gate | conclusion |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
"""


def _prepare_project(root):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text(EVIDENCE_HEADER, encoding="utf-8")
    (gov / "plan-tracker.md").write_text(
        "# Fixture\n\n### 优先级一览\n"
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 状态 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| P0 | FIX-991 | task line | — | 1.0 | ⏳ 待执行 |\n",
        encoding="utf-8")
    return gov


def _seed_review_event(gov, task, round_n, verdict, *, gate, unit, day):
    import authority_ledger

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


def _append_path(root, *, task, n, switch_type, trigger_review):
    return gs.evidence_append(
        task_id=task, evd_type="换路径",
        description="连续换法登记 {0}。{1}".format(n, GOAL_TEXT),
        basis=BASIS, artifacts="evidence-log.md", actor="coordinator",
        date=DAY, gate="G2", conclusion="✅ 完成",
        governance_dir=Path(root) / ".governance", repo_root=Path(root),
        path_trigger_id="t-{0}".format(n),
        path_trigger_review=trigger_review,
        path_switch_type=switch_type,
        path_unresolved_findings="The reviewed step is still failing",
        path_line="record_only")


class Fix729StatusReadSharingTests(unittest.TestCase):
    def setUp(self):
        from checks import review_fuse

        patcher = mock.patch.object(
            review_fuse, "PATH_RECORD_EFFECTIVE_DATE", date(2026, 12, 27))
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gov = _prepare_project(self.root)
        for task in TASKS:
            loop_workflow.start(
                self.root, unit_id=task, task=task, tier="setup", gate="G2",
                goal="Deliver " + task,
                acceptance="The specified behavior is observed")
        _seed_review_event(
            self.gov, TASKS[0], 0, "APPROVED", gate="G2", unit=TASKS[0],
            day="2026-12-25")

    def test_one_status_pass_reads_each_ledger_once_for_all_tasks(self):
        calls = {"evd": 0, "review_ledger": 0}
        original_family = GovernanceDataSource.get_all_family_rows
        original_ledger = loop_receipts._read_checked_review_ledger

        def count_family(data_source, family):
            if family == "EVD":
                calls["evd"] += 1
            return original_family(data_source, family)

        def count_ledger(root):
            calls["review_ledger"] += 1
            return original_ledger(root)

        with mock.patch.object(
                GovernanceDataSource, "get_all_family_rows", count_family), \
                mock.patch.object(
                    loop_receipts, "_read_checked_review_ledger",
                    count_ledger):
            status = governance_readers.loop_state(self.root)
        self.assertEqual(len(TASKS), len(status["units"]))
        self.assertEqual(1, calls["evd"], calls)
        self.assertEqual(1, calls["review_ledger"], calls)
        faces = {unit["flow_unit_id"]: unit["review_line"]["task"]["state"]
                 for unit in status["units"]}
        self.assertEqual({task: "open" for task in TASKS}, faces)

    def test_loop_state_sees_task_line_writes_in_the_same_process(self):
        first = governance_readers.loop_state(self.root)
        unit = next(item for item in first["units"]
                    if item["flow_unit_id"] == TASKS[1])
        self.assertEqual("open", unit["review_line"]["task"]["state"])
        types = ("narrow-step", "probe-prototype", "research-precedent")
        for index, switch_type in enumerate(types, 1):
            result = _append_path(
                self.root, task=TASKS[1], n=index, switch_type=switch_type,
                trigger_review="REVIEW-{0}-R{1}".format(TASKS[1], 3 * index))
            self.assertFalse(result.get("error"), result)
        second = governance_readers.loop_state(self.root)
        unit = next(item for item in second["units"]
                    if item["flow_unit_id"] == TASKS[1])
        self.assertEqual("parked", unit["review_line"]["task"]["state"])


if __name__ == "__main__":
    unittest.main()
