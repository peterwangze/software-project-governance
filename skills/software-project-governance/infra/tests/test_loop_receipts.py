"""Verify work-unit evidence, release partitioning and the standard closure entry."""

import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import closure_chain
import loop_workflow
from resolve_entry import read_active_version
from checks.gate_domain import release_unit_issues
from checks.loop_receipts import receipt_issues, require_task_exit


class NativeReceiptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()

    def start(self, unit, **kwargs):
        return loop_workflow.start(self.root, unit_id=unit, goal="Verify ledger", acceptance="Rows total seven",
                                   tier="inner", check_command=[sys.executable, "-c", "print(3+4)"],
                                   expect_output="7", **kwargs)

    def test_health_pass_reuses_verified_reads_but_rechecks_the_next_pass(self):
        import os
        from unittest.mock import patch

        import governance_readers
        from checks import loop_receipts
        from review_record import write_review_record

        task = "FIX-9218"
        loop_workflow.start(self.root, unit_id=task, tier="inner", gate="G6",
                            goal="Verify reused reads", acceptance="Sign the original review")
        report = self.root / "report.md"
        report.write_text("Independent assessment.\n审查结论：APPROVED\n", encoding="utf-8")
        record = write_review_record(root=self.root, task_id=task, unit_id=task, gate_id="G6",
                                     round_n=0, reviewer="independent-reviewer", result="APPROVED",
                                     report_path=report.name)
        self.assertNotIn("error", record, record)
        ledger = self.gov / "evidence-log.md"
        original = ledger.read_bytes()
        stamp = ledger.stat()
        with patch.object(governance_readers, "_project_loop_state",
                          wraps=governance_readers._project_loop_state) as project, patch.object(
                              loop_receipts, "_read_formal_rows", wraps=loop_receipts._read_formal_rows) as rows:
            with governance_readers.health_snapshot():
                self.assertEqual(receipt_issues(self.root), [])
                first = governance_readers.loop_state(self.root)
                self.assertEqual(first["units"][0]["runtime_status"], "completed")
                first["units"].clear()
                self.assertEqual(governance_readers.loop_state(self.root)["units"][0]["flow_unit_id"], task)
                project.assert_called_once()
                rows.assert_called_once()

            ledger.write_bytes(original.replace(b" | G6 | ", b" | G7 | "))
            os.utime(ledger, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(ledger.stat().st_size, stamp.st_size)
            with governance_readers.health_snapshot():
                self.assertIn("formal evidence row disagrees", str(receipt_issues(self.root)))
                self.assertEqual(governance_readers.loop_state(self.root)["units"][0]["runtime_status"],
                                 "unverified")
            self.assertEqual((project.call_count, rows.call_count), (2, 2))

    def test_health_pass_keeps_cold_coverage_and_hot_provenance_diagnostics_separate(self):
        from unittest.mock import patch

        from checks import review_domain
        from governance_readers import health_snapshot
        from review_record import _evidence_row

        task = "FIX-9219"
        row, _ = _evidence_row(task, 0, "APPROVED", "Code Reviewer", "report.md",
                              "review-FIX-9219-R0.md", "2026-11-30", review_id="REVIEW-FIX-9219-R0",
                              pins="report_sha256=0123456789ab; commit=123456789abc", gate_id="G6")
        ledger = self.gov / "evidence-log.md"
        ledger.write_text("# Evidence\n", encoding="utf-8")

        def coverage():
            _, issues = review_domain._parse_review_coverage_details(
                evidence_path=ledger, review_dir=self.gov, cold_rows=[row])
            self.assertTrue(any(issue.get("task_ids") == task for issue in issues))

        def matching_provenance_findings():
            return [finding for finding in review_domain.check_review_machine_provenance()["violations"]
                    if finding["task_id"] == task and finding["rule"] == "REVIEW_IDENTITY"]

        def cold_provenance():
            self.assertEqual(matching_provenance_findings(), [])

        with (
            patch.object(review_domain._sources, "governance_dir", return_value=self.gov),
            patch.object(review_domain._sources, "evidence_path", return_value=ledger),
        ):
            for scans in ((coverage, cold_provenance), (cold_provenance, coverage)):
                with self.subTest(first_scan=scans[0].__name__), health_snapshot():
                    for scan in scans:
                        scan()

            ledger.write_text("# Evidence\n" + row + "\n", encoding="utf-8")
            with health_snapshot():
                self.assertEqual(len(matching_provenance_findings()), 1)

    def test_gate_and_published_review_use_all_machine_blocker_fields(self):
        from unittest.mock import patch
        from review_record import write_review_record

        task = "FIX-9212"
        loop_workflow.start(self.root, unit_id=task, tier="inner", goal="Check notes", acceptance="Signed review")
        (self.root / "report.md").write_text(
            "Independent review of the delivered result.\n审查结论：APPROVED_WITH_NOTES\n"
            "unresolved_blockers=0, P0=0/P1=0\n", encoding="utf-8")
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("after registration")):
            recorded = write_review_record(root=self.root, task_id=task, unit_id=task, gate_id="G6",
                                           round_n=0, result="APPROVED_WITH_NOTES", report_path="report.md",
                                           reviewer="independent-reviewer")
        self.assertEqual(recorded["code"], "loop_gate_pending")
        rid = recorded["review_id"]
        machine = self.gov / "review-FIX-9212-R0.md"
        original = machine.read_bytes()
        annotated = original.replace(b"unresolved_blockers=0", b"unresolved_blockers=0, P0=0/P1=0")
        for consumed in (False, True):
            if consumed:
                machine.write_bytes(annotated)
                self.assertTrue(loop_workflow.gate_review(self.root, task, "G6", rid)["wired"])
                self.assertEqual(receipt_issues(self.root), [])
                hot = self.gov / "evidence-log.md"
                cold = self.gov / "archive/evidence/evidence-review-v0.40.0-0.102.0.md"
                cold.parent.mkdir(parents=True)
                hot.replace(cold)
            for additional in (b"unresolved_blockers: 2", b"| unresolved_blockers | 2 |"):
                machine.write_bytes(original + b"\n" + additional + b"\n")
                with self.assertRaisesRegex(ValueError, "zero-blocker"):
                    loop_workflow.gate_review(self.root, task, "G6", rid)
                if consumed:
                    self.assertTrue(receipt_issues(self.root))
        machine.write_bytes(annotated)
        self.assertTrue(loop_workflow.gate_review(self.root, task, "G6", rid)["replayed"])
        self.assertEqual(receipt_issues(self.root), [])

    def test_review_evidence_must_have_one_matching_hot_or_archived_original(self):
        from review_record import write_review_record

        unit_id = "Fix-native"
        loop_workflow.start(self.root, unit_id=unit_id, goal="Check original", acceptance="Review the report",
                            gate="G6", tier="inner")
        # A new review uses the current writer; its artifact cell must round-trip.
        report = self.root / "report[R2].md"
        report.write_text("Full original assessment of the reviewed goal.\n审查结论：APPROVED\n", encoding="utf-8")
        result = write_review_record(root=self.root, task_id=unit_id, round_n=0, result="APPROVED",
                                     report_path=report.name, reviewer="independent-reviewer",
                                     unit_id=unit_id, gate_id="G6")
        self.assertNotIn("error", result, result)
        rid = result["review_id"]
        row = self.gov / "evidence-log.md"
        original = row.read_bytes()
        version = read_active_version()
        self.assertIsNotNone(version)
        cold = self.gov / f"archive/evidence/evidence-review-v0.40.0-{version}-incremental-20261130-1.md"
        cold.parent.mkdir(parents=True)
        cold.write_bytes(original)
        for misplaced in (original, original.replace(rid.encode(), (rid + "-OTHER").encode()), b""):
            row.write_bytes(misplaced)
            if misplaced == original:
                self.assertIn("found 2", str(receipt_issues(self.root)))
                with self.assertRaisesRegex(ValueError, "found 2"):
                    loop_workflow.gate_review(self.root, unit_id, "G6", rid)
            else:
                self.assertEqual([], receipt_issues(self.root))
                self.assertTrue(loop_workflow.gate_review(self.root, unit_id, "G6", rid)["replayed"])
        for invalid in (b"\xff", original.replace(b"report_sha256=", b"wrong_sha256="), b""):
            cold.write_bytes(invalid)
            self.assertTrue(receipt_issues(self.root))
            with self.assertRaisesRegex(ValueError, "formal evidence"):
                loop_workflow.gate_review(self.root, unit_id, "G6", rid)
        self.assertEqual(1, len(loop_workflow._payload(loop_workflow.runtime_path(self.root))["flow_units"][0]["gate_history"]))

    def test_formal_review_requires_the_original_gate_in_hot_and_cold_rows(self):
        from checks.loop_receipts import formal_review
        from review_record import write_review_record

        task = "FIX-9215"
        loop_workflow.start(self.root, unit_id=task, tier="inner", gate="G6",
                            goal="Retain the original review", acceptance="Certify the signed G6 row")
        report = self.root / "assessment[review].md"
        report.write_text("Independent assessment of the original evidence.\n审查结论：APPROVED\n", encoding="utf-8")
        registered = write_review_record(root=self.root, task_id=task, round_n=0, result="APPROVED",
                                         reviewer="independent-reviewer", report_path=report.name,
                                         unit_id=task, gate_id="G6")
        self.assertNotIn("error", registered, registered)
        unit = next(u for u in loop_workflow._payload(loop_workflow.runtime_path(self.root))["flow_units"]
                    if u["flow_unit_id"] == task)
        rid = registered["review_id"]
        hot = self.gov / "evidence-log.md"
        original = hot.read_bytes()
        self.assertEqual(original.count(b" | G6 | "), 1)
        changed = original.replace(b" | G6 | ", b" | G11 | ")
        version = read_active_version()
        self.assertIsNotNone(version)
        cold = self.gov / f"archive/evidence/evidence-review-v0.40.0-{version}.md"
        for path in (hot, cold):
            if path == cold:
                cold.parent.mkdir(parents=True)
                hot.replace(cold)
            with self.subTest(evidence=path.name):
                self.assertEqual(formal_review(self.root, unit, "G6", rid)[2]["review_id"], rid)
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "formal evidence row disagrees"):
                    formal_review(self.root, unit, "G6", rid)
                path.write_bytes(original)
                self.assertEqual(formal_review(self.root, unit, "G6", rid)[2]["review_id"], rid)


    def test_dormant_original_without_any_certified_exit_refuses_both_writers(self):
        from task_row_update import execute_update

        tracker = self.gov / "plan-tracker.md"
        row = "| P1 | FIX-901 | Export | — | 1.2.0 | deliver | approved |\n"
        tracker.write_text(row, encoding="utf-8")
        self.start("release")
        original = self.start("FIX-901", dependencies=["release"])
        self.assertEqual(("dormant", []), (original["runtime_status"], original.get("gate_history", [])))
        args = dict(target=tracker, task_id="FIX-901", from_state="approved",
                    to_state="completed", reason="Receive the delivery")
        spec = closure_chain.parse_chain_spec(closure_chain.STANDARD_TICKET_CLOSURE)

        refusal = execute_update(**args)
        self.assertEqual("cross_record_violation", refusal.code)
        self.assertIn("no work unit has a certified exit", refusal.detail)
        with self.assertRaisesRegex(ValueError, "no work unit has a certified exit"):
            closure_chain.run_chain(spec, task="FIX-901", root=self.root, inputs={})
        self.assertFalse(closure_chain.default_event_log_path(self.root).exists())
        self.assertEqual(row, tracker.read_text(encoding="utf-8"))

    def test_dormant_original_accepts_its_tasks_verified_delivery_unit(self):
        from task_row_update import detect_row_state

        self.start("release")
        self.start("FIX-901", dependencies=["release"])
        self.start("delivery", task="FIX-901", parent="release")
        loop_workflow.verify_command(self.root, "delivery")
        tracker = self.gov / "plan-tracker.md"
        tracker.write_text("| P1 | FIX-901 | Export | — | 1.2.0 | deliver | approved |\n", encoding="utf-8")
        (self.gov / "evidence-log.md").write_text("# Evidence log\n", encoding="utf-8")
        (self.gov / "agent-locks.json").write_text('{"active_tasks": {}, "file_locks": {}}', encoding="utf-8")
        spec = closure_chain.parse_chain_spec(closure_chain.STANDARD_TICKET_CLOSURE)
        result = closure_chain.run_chain(spec, task="FIX-901", root=self.root, inputs={
            "evd_type": "产品代码",
            "evd_description": "目标对齐：已验证的交付子单元满足本次导出的验收条件，标准闭合链可以接收该单元的凭证并记录交付。",
            "evd_basis": "事实依据：命令输出与契约指定的总数一致。", "evd_artifacts": "export.txt",
        })
        self.assertEqual("ready", result["status"], result)
        self.assertEqual("completed", detect_row_state(tracker.read_text(encoding="utf-8").strip()))

    def test_certified_unit_cannot_cover_an_active_or_blocked_unit_of_the_same_task(self):
        from review_record import write_review_record

        self.start("delivery", task="FIX-901")
        loop_workflow.verify_command(self.root, "delivery")
        loop_workflow.start(self.root, unit_id="unfinished", task="FIX-901", tier="setup", gate="G1",
                            goal="Authorize the work", acceptance="Sponsor approves the scope")
        with self.assertRaisesRegex(ValueError, "unfinished has no certified exit"):
            require_task_exit(self.root, "FIX-901")
        report = self.root / "review.md"
        report.write_text("Sponsor approval is missing. **NEEDS_CHANGE**", encoding="utf-8")
        review = write_review_record(task_id="FIX-901", unit_id="unfinished", gate_id="G1", round_n=0,
                                     reviewer="independent-reviewer", result="NEEDS_CHANGE",
                                     report_path=report.name, require_loop=True, root=self.root)
        self.assertEqual("escalate", review["wiring"]["decision"])
        with self.assertRaisesRegex(ValueError, "unfinished has no certified exit"):
            require_task_exit(self.root, "FIX-901")

    def test_reopened_child_still_blocks_its_own_task_and_its_parent_task(self):
        from loop_alignment import _reopen

        self.start("release")
        self.start("delivery", parent="release", task="FIX-901")
        self.start("other-delivery", task="FIX-901")
        for unit in ("delivery", "release", "other-delivery"):
            loop_workflow.verify_command(self.root, unit)

        path = loop_workflow.runtime_path(self.root)
        state = loop_workflow._payload(path)
        child = loop_workflow._unit(state, "delivery")
        _reopen(child, child["gate_history"][-1]["evidence_ref"])
        path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "delivery has no certified exit"):
            require_task_exit(self.root, "FIX-901")
        with self.assertRaisesRegex(ValueError, "unresolved work units delivery"):
            require_task_exit(self.root, "release")

    def test_standard_close_refuses_open_unit_without_starting_journal(self):
        self.start("FIX-901")
        spec = closure_chain.parse_chain_spec(closure_chain.STANDARD_TICKET_CLOSURE)
        with self.assertRaisesRegex(ValueError, "certified exit"):
            closure_chain.run_chain(spec, task="FIX-901", root=self.root, inputs={})
        self.assertFalse(closure_chain.default_event_log_path(self.root).exists())
        self.assertEqual([], receipt_issues(self.root))
        loop_workflow.verify_command(self.root, "FIX-901")
        require_task_exit(self.root, "FIX-901")
        self.assertEqual([], release_unit_issues(self.root))

    def test_release_unit_issues_validates_only_the_active_version(self):
        import governance_readers

        view = {
            "state": "ok",
            "units": [
                {"flow_unit_id": "REL-OLD", "runtime_status": "completed", "release_version": "1.0.0"},
                {"flow_unit_id": "REL-CURRENT", "runtime_status": "completed", "release_version": "2.0.0"},
                {"flow_unit_id": "REL-PENDING", "runtime_status": "active", "release_version": "2.0.0"},
            ],
        }
        calls = []

        def fake_release_issues(root, unit_id, version):
            calls.append((unit_id, version))
            return [f"{unit_id}: current release issue"] if unit_id == "REL-CURRENT" else []

        with patch.object(governance_readers, "loop_state", lambda root: view), \
             patch.object(loop_workflow, "release_issues", fake_release_issues):
            issues = release_unit_issues(self.root, active_version="2.0.0")
        self.assertEqual([("REL-CURRENT", "2.0.0")], calls)
        self.assertEqual(["REL-CURRENT: current release issue"], issues)

    def test_release_unit_issues_without_current_release_skips_history(self):
        import governance_readers

        view = {
            "state": "ok",
            "units": [
                {"flow_unit_id": "REL-HISTORICAL", "runtime_status": "completed", "release_version": "1.0.0"},
                {"flow_unit_id": "REL-CURRENT", "runtime_status": "active", "release_version": "2.0.0"},
            ],
        }
        calls = []

        def fake_release_issues(root, unit_id, version):
            calls.append((unit_id, version))
            return ["historical drift must not surface"]

        with patch.object(governance_readers, "loop_state", lambda root: view), \
             patch.object(loop_workflow, "release_issues", fake_release_issues):
            issues = release_unit_issues(self.root, active_version="2.0.0")
        self.assertEqual([], calls)
        self.assertEqual([], issues)

    def test_release_unit_issues_default_reads_the_active_version(self):
        import governance_readers
        import resolve_entry

        view = {
            "state": "ok",
            "units": [
                {"flow_unit_id": "REL-OLD", "runtime_status": "completed", "release_version": "1.0.0"},
                {"flow_unit_id": "REL-CURRENT", "runtime_status": "completed", "release_version": "2.0.0"},
            ],
        }
        calls = []

        def fake_release_issues(root, unit_id, version):
            calls.append((unit_id, version))
            return []

        with patch.object(governance_readers, "loop_state", lambda root: view), \
             patch.object(loop_workflow, "release_issues", fake_release_issues), \
             patch.object(resolve_entry, "read_active_version", return_value="2.0.0"):
            self.assertEqual([], release_unit_issues(self.root))
        self.assertEqual([("REL-CURRENT", "2.0.0")], calls)

    def test_release_unit_issues_falls_back_when_active_version_unreadable(self):
        import governance_readers
        import resolve_entry

        view = {
            "state": "ok",
            "units": [
                {"flow_unit_id": "REL-OLD", "runtime_status": "completed", "release_version": "1.0.0"},
                {"flow_unit_id": "REL-CURRENT", "runtime_status": "completed", "release_version": "2.0.0"},
            ],
        }
        calls = []

        def fake_release_issues(root, unit_id, version):
            calls.append((unit_id, version))
            return []

        with patch.object(governance_readers, "loop_state", lambda root: view), \
             patch.object(loop_workflow, "release_issues", fake_release_issues), \
             patch.object(resolve_entry, "read_active_version", side_effect=OSError("unreadable")):
            self.assertEqual([], release_unit_issues(self.root))
        self.assertEqual([("REL-OLD", "1.0.0"), ("REL-CURRENT", "2.0.0")], calls)

    def test_tracker_writer_refuses_premature_completion_in_native_project(self):
        from task_row_update import execute_update

        tracker = self.gov / "plan-tracker.md"
        row = "| **P1** | FIX-901 | Export | — | 1.2.0 | deliver | approved |\n"
        tracker.write_text(row, encoding="utf-8")
        self.start("FIX-901")
        args = dict(target=tracker, task_id="FIX-901", from_state="approved",
                    to_state="completed", reason="Accept scoped result")
        result = execute_update(**args)
        self.assertEqual("cross_record_violation", result.code)
        self.assertEqual(row, tracker.read_text(encoding="utf-8"))
        loop_workflow.verify_command(self.root, "FIX-901")
        self.assertEqual("ok", execute_update(**args).code)

    def test_tracker_only_host_refuses_both_closure_modes_without_writes(self):
        from task_row_update import detect_row_state

        row = "| P1 | FIX-901 | Export | — | current | deliver | approved |\n"
        tracker = self.gov / "plan-tracker.md"
        tracker.write_text(row, encoding="utf-8")
        foreign = self.root / "another-host"
        (foreign / ".governance").mkdir(parents=True)
        (foreign / ".governance" / "plan-tracker.md").write_text(row, encoding="utf-8")
        loop_workflow.start(foreign, unit_id="FIX-901", goal="Another host", acceptance="Total seven",
                            tier="inner", check_command=[sys.executable, "-c", "print(7)"], expect_output="7")
        loop_workflow.verify_command(foreign, "FIX-901")
        args = ["--task", "FIX-901", "--from", "approved", "--to", "completed",
                "--reason", "Receive the scoped delivery", "--json"]
        spec = closure_chain.parse_chain_spec(closure_chain.STANDARD_TICKET_CLOSURE)
        for dry_run in (True, False):
            flags = ["--dry-run"] if dry_run else []
            for cli in ([str(INFRA / "verify_workflow.py"), "--project-root", str(self.root), "task-row-update"],
                        [str(INFRA / "task_row_update.py"), "--file", str(tracker)]):
                code = subprocess.run([sys.executable, *cli, *args, *flags], cwd=foreign, capture_output=True)
                self.assertNotEqual(0, code.returncode, code.stdout)
                refusal = json.loads(code.stdout)["refusal" if dry_run else "result"]
                self.assertEqual("cross_record_violation", refusal["code"])
                self.assertIn("loop start", refusal["detail"])
            with self.assertRaisesRegex(ValueError, "loop start"):
                closure_chain.run_chain(spec, task="FIX-901", root=self.root, inputs={}, dry_run=dry_run)
            self.assertEqual([tracker], list(self.gov.iterdir()))
            self.assertEqual(row, tracker.read_text(encoding="utf-8"))
        self.start("FIX-901")
        loop_workflow.verify_command(self.root, "FIX-901")
        for flags in (["--dry-run"], []):
            run = subprocess.run([sys.executable, str(INFRA / "verify_workflow.py"), "--project-root",
                                  str(self.root), "task-row-update", *args, *flags], cwd=foreign, capture_output=True)
            self.assertEqual(0, run.returncode, (run.stdout, run.stderr))
        self.assertEqual("completed", detect_row_state(tracker.read_text(encoding="utf-8").strip()))
        self.assertEqual(row, (foreign / ".governance" / "plan-tracker.md").read_text(encoding="utf-8"))

    def test_missing_registration_remedies_offer_the_same_executable_command(self):
        task = "FIX-901"
        tracker = self.gov / "plan-tracker.md"
        tracker.write_text(f"| P1 | {task} | Export | — | current | deliver | 待定 |\n", encoding="utf-8")
        with self.assertRaises(ValueError) as refusal:
            require_task_exit(self.root, task)
        cli = [sys.executable, str(INFRA / "verify_workflow.py"), "--project-root", str(self.root)]
        anchor = subprocess.run([*cli, "task-row-update", "--task", task, "--anchor", "--state", "completed",
                                 "--basis", "Check the registered work", "--dry-run", "--json"], capture_output=True)
        anchor_refusal = json.loads(anchor.stdout)["refusal"]
        self.assertEqual("cross_record_violation", anchor_refusal["code"])

        commands = []
        for detail in (str(refusal.exception), anchor_refusal["detail"]):
            match = re.search(r"\bloop start\b[^\n`]*?(?= to register\b|`|$)", detail)
            self.assertIsNotNone(match, detail)
            commands.append(match.group())
        self.assertEqual(commands[0], commands[1])

        values = {"<goal>": "Export the table", "<criterion>": "Rows total seven"}
        args = [values.get(arg, arg) for arg in commands[0].split()]
        result = subprocess.run([*cli, *args], capture_output=True)
        self.assertEqual(0, result.returncode, (result.stdout, result.stderr))
        unit = json.loads(result.stdout)
        self.assertEqual((task, "inner", values["<goal>"], values["<criterion>"]),
                         (unit["flow_unit_id"], unit["entry_tier"], unit["goal"], unit["acceptance"]))

    def test_unregistered_ticket_cannot_borrow_another_unit_exit(self):
        self.start("FIX-901")
        loop_workflow.verify_command(self.root, "FIX-901")
        spec = closure_chain.parse_chain_spec(closure_chain.STANDARD_TICKET_CLOSURE)
        with self.assertRaisesRegex(ValueError, "no registered work unit"):
            closure_chain.run_chain(spec, task="FIX-902", root=self.root, inputs={})
        self.assertFalse(closure_chain.default_event_log_path(self.root).exists())

    def test_unit_named_like_a_ticket_cannot_close_it_when_the_owner_is_different(self):
        loop_workflow.start(self.root, unit_id="FIX-901", task="FIX-902", goal="Check an export",
                            tier="inner", acceptance="Rows total seven",
                            check_command=[sys.executable, "-c", "print(7)"], expect_output="7")
        loop_workflow.verify_command(self.root, "FIX-901")
        require_task_exit(self.root, "FIX-902")
        with self.assertRaisesRegex(ValueError, "no registered work unit"):
            require_task_exit(self.root, "FIX-901")

    def test_receipt_tampering_refuses_task_exit_and_health_audit(self):
        self.start("FIX-901")
        loop_workflow.verify_command(self.root, "FIX-901")
        self.assertEqual([], receipt_issues(self.root))
        receipt, = (self.gov / "loop-evidence").glob("*.json")
        receipt.write_bytes(receipt.read_bytes() + b" ")
        self.assertIn("observation bytes changed", receipt_issues(self.root)[0])
        with self.assertRaisesRegex(ValueError, "observation bytes changed"):
            require_task_exit(self.root, "FIX-901")

    def test_lost_state_with_retained_events_blocks_closure(self):
        self.start("FIX-901")
        loop_workflow.runtime_path(self.root).unlink()
        with self.assertRaisesRegex(ValueError, "state is missing"):
            require_task_exit(self.root, "FIX-901")
        self.assertTrue(receipt_issues(self.root))

    def test_valid_receipt_cannot_move_to_another_unit(self):
        for key in ("FIX-901", "FIX-902"):
            self.start(key)
            loop_workflow.verify_command(self.root, key)
        state = json.loads(loop_workflow.runtime_path(self.root).read_bytes())
        first, second = state["flow_units"]
        saved = first["gate_history"][0]["evidence_ref"]
        second["gate_history"][0]["evidence_ref"] = saved
        loop_workflow.runtime_path(self.root).write_text(json.dumps(state), encoding="utf-8")
        self.assertTrue(receipt_issues(self.root))
