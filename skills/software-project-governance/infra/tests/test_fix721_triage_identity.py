"""FIX-721 — triage intake identity guard and withdrawal path.

Covers:
  (1) ``change-triage --task <id>`` refuses (zero writes, actionable remedy)
      when the plan-tracker already has a row with the same id and a
      different title, naming the task that owns the id and suggesting a new
      number.
  (2) Same-id/same-title (duplicate submission) and an unused id keep the
      existing intake readings.
  (3) An already-written intake can be withdrawn: the original record is
      moved unchanged into event material, an append-only withdrawal event
      row is written, the mistakenly created loop unit is removed from the
      runtime ledger while the evidence row and loop event stay intact; on an
      isolated copy the governance-bootstrap / check-flow-unit-runtime /
      loop status / check-loop-health readings stay consistent.
  (4) Tests are intended to fail before the fix and pass after it.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


_HERE = Path(__file__).resolve().parent
_INFRA = _HERE.parent
_VW = _INFRA / "verify_workflow.py"
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

import change_triage as ct  # noqa: E402


_PLAN_HEADER = """\
# Plan Tracker

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P2** | FIX-900 | Baseline task | — | 未规划版本 | open | ⏳ 待执行 |
"""

_OCCUPIED_ROW = "| **P2** | FIX-901 | Occupied task title | — | 未规划版本 | open | ⏳ 待执行 |\n"


def _root(case, *, extra_rows=""):
    temp = tempfile.mkdtemp(prefix="fix721_")
    case.addCleanup(shutil.rmtree, temp, ignore_errors=True)
    root = Path(temp)
    gov = root / ".governance"
    gov.mkdir(parents=True)
    (gov / "plan-tracker.md").write_text(_PLAN_HEADER + extra_rows, encoding="utf-8")
    (gov / "evidence-log.md").write_text("# Evidence Log\n\n", encoding="utf-8")
    return root, gov


def _cli(root, *args):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(_VW),
         "--project-root", str(root), *args],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8",
        timeout=120,
    )


def _intake(root, task, title, *extra):
    argv = [
        "change-triage", "--task", task, "--title", title,
        "--priority", "P2", "--version", "未规划版本",
        "--files", "src/a.py", "--reason", "FIX-721 fixture",
        "--acceptance", "Observed in the scoped file",
        "--demand-source", "machine-signal",
    ]
    return _cli(root, *argv, *extra)


def _files(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


def _units(root):
    runtime = root / ".governance" / "flow-unit-runtime.json"
    if not runtime.is_file():
        return []
    return [unit["flow_unit_id"] for unit in
            json.loads(runtime.read_bytes())["flow_units"]]


def _reading(root, *args):
    proc = _cli(root, *args)
    payload = None
    if proc.stdout.strip().startswith("{"):
        payload = json.loads(proc.stdout)
    return proc, payload


def _health_blocking(proc):
    for line in proc.stdout.splitlines():
        if "BLOCKING" in line:
            return line.strip()
    return proc.stdout.strip()


class DuplicateTitleGuardTests(unittest.TestCase):
    def test_different_title_on_occupied_id_is_refused_with_zero_writes(self):
        root, gov = _root(self, extra_rows=_OCCUPIED_ROW)
        before = _files(root)
        proc = _intake(root, "FIX-901", "A different task")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("FIX-901", payload["error"])
        self.assertIn("Occupied task title", payload["error"])
        self.assertIn("现属", payload["error"])
        self.assertIn("另取", payload["error"] + payload.get("remedy", ""))
        self.assertEqual(_files(root), before)
        self.assertFalse((gov / "change-triage" / "FIX-901.json").exists())
        self.assertFalse((gov / "flow-unit-runtime.json").exists())
        self.assertNotIn("TRIAGE-FIX-901",
                         (gov / "evidence-log.md").read_text(encoding="utf-8"))

    def test_same_title_and_unused_id_keep_existing_intake(self):
        root, gov = _root(self, extra_rows=_OCCUPIED_ROW)
        same = _intake(root, "FIX-901", "Occupied task title")
        self.assertEqual(same.returncode, 0, same.stdout + same.stderr)
        self.assertTrue((gov / "change-triage" / "FIX-901.json").is_file())
        self.assertIn("FIX-901", _units(root))
        self.assertIn("TRIAGE-FIX-901",
                      (gov / "evidence-log.md").read_text(encoding="utf-8"))

        fresh = _intake(root, "FIX-902", "A brand new task")
        self.assertEqual(fresh.returncode, 0, fresh.stdout + fresh.stderr)
        self.assertTrue((gov / "change-triage" / "FIX-902.json").is_file())
        self.assertIn("FIX-902", _units(root))
        self.assertIn("TRIAGE-FIX-902",
                      (gov / "evidence-log.md").read_text(encoding="utf-8"))

    def test_library_intake_refuses_title_conflict_without_writes(self):
        root, gov = _root(self, extra_rows=_OCCUPIED_ROW)
        before = _files(root)
        result = ct.run_triage(
            task_id="FIX-901", title="A different task", priority="P2",
            target_version="未规划版本", depends_on=[], files=["src/a.py"],
            reason="library fixture",
            plan_tracker_text=(gov / "plan-tracker.md").read_text(encoding="utf-8"),
            governance_dir=gov,
        )
        self.assertIn("error", result)
        self.assertIn("Occupied task title", result["error"])
        self.assertIn("另取", result["error"] + result.get("remedy", ""))
        self.assertEqual(_files(root), before)


class WithdrawalTests(unittest.TestCase):
    def setUp(self):
        self.root, self.gov = _root(self)
        started = _cli(self.root, "loop", "start", "--unit", "base", "--tier", "inner",
                       "--goal", "Baseline goal", "--acceptance", "Baseline stays")
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)

        # Seed the mistaken intake first (the id is not yet in the task table),
        # then add the real occupied row — the 0.103.4 collision shape.
        made = _intake(self.root, "FIX-907", "Mistaken task title")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        with (self.gov / "plan-tracker.md").open("a", encoding="utf-8") as stream:
            stream.write("| **P2** | FIX-907 | Occupied real task | — | 未规划版本 | "
                         "open | ⏳ 待执行 |\n")

    def test_withdrawal_moves_record_removes_unit_and_preserves_evidence(self):
        record = self.gov / "change-triage" / "FIX-907.json"
        original_record = record.read_bytes()
        digest = hashlib.sha256(original_record).hexdigest()
        evidence_before = (self.gov / "evidence-log.md").read_bytes()
        plan_before = (self.gov / "plan-tracker.md").read_bytes()
        event_log = self.gov / "loop-event-log.jsonl"
        event_log_before = event_log.read_bytes()

        before_boot = _cli(self.root, "governance-bootstrap", "--format", "json")
        self.assertEqual(before_boot.returncode, 0, before_boot.stdout + before_boot.stderr)
        before_boot_payload = json.loads(before_boot.stdout)
        self.assertIn("FIX-907", _units(self.root))

        withdrawn = _cli(self.root, "change-triage", "--withdraw", "FIX-907",
                         "--reason", "FIX-907 belongs to another task")
        self.assertEqual(withdrawn.returncode, 0, withdrawn.stdout + withdrawn.stderr)
        payload = json.loads(withdrawn.stdout)

        self.assertIs(payload.get("withdrawn"), True)
        self.assertEqual(payload.get("task_id"), "FIX-907")
        self.assertIs(payload.get("unit_removed"), True)
        self.assertEqual(payload.get("removed_units"), ["FIX-907"])
        self.assertEqual(payload.get("record_sha256"), digest)

        self.assertFalse(record.exists())
        archived = Path(payload["archived_record_path"])
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes(), original_record)
        archived.relative_to(self.gov / "materials" / "withdrawn-triage")
        self.assertEqual(payload.get("archived_record_ref"),
                         archived.relative_to(self.root).as_posix())

        events_path = Path(payload["withdrawal_event_path"])
        self.assertTrue(events_path.is_file())
        event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(event.get("task_id"), "FIX-907")
        self.assertEqual(event.get("reason"), "FIX-907 belongs to another task")
        self.assertEqual(event.get("record_sha256"), digest)
        self.assertEqual(event.get("archived_record_path"), payload["archived_record_ref"])
        self.assertEqual(event.get("removed_units"), ["FIX-907"])

        # Evidence row, task row and loop entry event are preserved untouched.
        self.assertEqual((self.gov / "evidence-log.md").read_bytes(), evidence_before)
        self.assertEqual((self.gov / "plan-tracker.md").read_bytes(), plan_before)
        self.assertEqual(event_log.read_bytes(), event_log_before)
        self.assertEqual(_units(self.root), ["base"])

        # Four readings stay consistent around the withdrawal.
        after_boot = _cli(self.root, "governance-bootstrap", "--format", "json")
        after_cfur, after_cfur_payload = _reading(self.root, "check-flow-unit-runtime")
        after_status, after_status_payload = _reading(self.root, "loop", "status", "--json")
        after_health = _cli(self.root, "check-loop-health")
        self.assertEqual(after_boot.returncode, before_boot.returncode)
        self.assertEqual(after_cfur.returncode, 0, after_cfur.stdout + after_cfur.stderr)
        self.assertEqual(after_status.returncode, 0, after_status.stdout + after_status.stderr)
        self.assertEqual(after_health.returncode, 0, after_health.stdout + after_health.stderr)
        after_boot_payload = json.loads(after_boot.stdout)

        self.assertEqual(after_boot_payload["loops"]["state"],
                         before_boot_payload["loops"]["state"])
        self.assertEqual(after_boot_payload["loops"].get("issues"),
                         before_boot_payload["loops"].get("issues"))
        self.assertEqual([unit["flow_unit_id"] for unit in after_boot_payload["loops"]["units"]],
                         ["base"])
        self.assertEqual(after_cfur_payload["state"], "ready")
        self.assertEqual([unit["flow_unit_id"] for unit in after_cfur_payload["units"]], ["base"])
        self.assertEqual(after_status_payload["state"], "ready")
        self.assertEqual([unit["flow_unit_id"] for unit in after_status_payload["units"]], ["base"])
        self.assertIn("0 BLOCKING", _health_blocking(after_health))

    def test_withdraw_unknown_task_is_refused_without_writes(self):
        target = self.root / ".governance" / "change-triage" / "FIX-404.json"
        self.assertFalse(target.exists())
        before = _files(self.root)
        proc = _cli(self.root, "change-triage", "--withdraw", "FIX-404",
                    "--reason", "no such intake")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("FIX-404", payload["error"])
        self.assertEqual(_files(self.root), before)


if __name__ == "__main__":
    unittest.main()
