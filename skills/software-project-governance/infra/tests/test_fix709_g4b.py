"""FIX-709 G4b: archive stop point, archive evidence entry, receipt scan, status scope.

Basis: design redo-gates.r2 sections 6.4, 6.5, 6.6 and 12.2 ①, with DEC-639
(an unreasonable restriction is itself a blocker), DEC-640 (identify blockers
from the user's view) and P11 (a changed case states its basis).  The release
order is candidate freeze -> archive (write the evidence row immediately)
-> release review/G9 -> formal release gate -> merge; once the
archive-integrity face became report-only (G4a), the formal gate has to read
the archive step's own evidence row.
"""

import argparse
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))

import governance_readers
import loop_alignment
import loop_revalidation
import loop_workflow
import release_scope
import status_cli
import task_row_mutations
from checks import loop_receipts
from loop_engine import activate_loop_state

GOVERNANCE_STORE = INFRA / "governance_store.py"
ARCHIVE_DESCRIPTION = (
    "目标对齐：归档完整性校验通过后记录本版发布证据行，"
    "供正式发布门 release_issues 的归档替代停点读取；"
    "DEC-629 的归档、索引与完整性要求须在合入前留痕。")
ARCHIVE_BASIS = (
    "事实依据：archive verify 实测 Pass=True；"
    "归档索引 .governance/archive/index.md 由同次校验确认")


def _unit(unit_id, *, task=None, gate="G6", version=None, dependencies=(),
          parent=None, reviewer=None, evidence_ref=None):
    """One valid completed unit (native v2 shape) for the fixtures."""
    evidence_ref = evidence_ref or f"review-{unit_id}-R0.md"
    unit = activate_loop_state({
        "flow_unit_id": unit_id, "goal": f"{unit_id} goal",
        "acceptance": f"{unit_id} acceptance", "parent_unit_id": parent,
        "task_id": task or unit_id, "dependencies": list(dependencies),
        "release_version": version, "release_reviewer": reviewer,
        "previous_unit_id": None, "acceptance_command": None,
        "expected_output": None, "delivery_goal": None,
        "delivery_contract_sha256": None, "entry_gate": gate,
        "entry_tier": "middle" if gate == "G9" else "inner",
        "blockers": [], "runtime_status": "completed",
        "gate_state": {"gate_id": gate, "status": "passed",
                       "last_result": "APPROVED", "evidence_refs": [evidence_ref]},
        "gate_history": [{"gate": gate,
                          "tier": "middle" if gate == "G9" else "inner",
                          "iteration": 1, "result": "APPROVED",
                          "evidence_ref": evidence_ref, "actor": "fixture",
                          "cas_version": 0, "decision": "exit"}],
    }, "middle" if gate == "G9" else "inner")
    unit["loop_state"]["active_loop"] = False
    unit["loop_state"]["last_gate_result"] = "APPROVED"
    unit["loop_state"]["cas_version"] = 0
    return unit


def _state(*units):
    return {
        "origin": "native-loop", "schema_version": "2.0",
        "runtime_scope": "loop-engineering-runtime",
        "runtime_contract": "loop-runtime-contract/v2",
        "workflow_model": "loop-engineering",
        "contract_source": "loop-runtime-contract-v2",
        "flow_units": list(units),
    }


def _write_root(root, *units):
    gov = Path(root) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "archive").mkdir(exist_ok=True)
    (gov / "archive" / "index.md").write_text("# Archive Index\n", encoding="utf-8")
    (gov / "evidence-log.md").write_text("# Evidence\n", encoding="utf-8")
    (gov / "flow-unit-runtime.json").write_text(
        json.dumps(_state(*units)), encoding="utf-8")
    return gov


def _write_event_log(root, unit_id, timestamp):
    """One loop-event row: the structured per-unit start time (addendum G-11)."""
    path = Path(root) / ".governance" / "loop-event-log.jsonl"
    path.write_text(json.dumps({
        "unit_id": unit_id, "event_type": "phase_enter",
        "timestamp": timestamp, "actor": "intake",
    }) + "\n", encoding="utf-8")


class ArchiveStopPointTests(unittest.TestCase):
    """Design 6.4: the formal release gate reads the archive evidence row."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        self.gov = _write_root(
            self.root, _unit("REL-1", gate="G9", version="1.2.0",
                             reviewer="Release Reviewer"))
        # Addendum G-11: the stop applies only to units started on/after the
        # effective date; the fixture fixes both so the five conditions above
        # remain exercised (the date itself is filled at candidate freeze).
        effective = patch.object(
            loop_workflow, "ARCHIVE_EVIDENCE_EFFECTIVE_DATE", date(2026, 1, 1))
        effective.start()
        self.addCleanup(effective.stop)
        _write_event_log(self.root, "REL-1", "2026-06-01T00:00:00Z")

    def _append(self, **overrides):
        values = {
            "task": "REL-1", "type": "治理数据归档", "gate": "G9",
            "conclusion": "✅ 通过", "artifacts": "archive/index.md",
            "refs": "repo_file:.governance/archive/index.md",
            "description": ARCHIVE_DESCRIPTION, "basis": ARCHIVE_BASIS,
        }
        values.update(overrides)
        if values["refs"] == "repo_file:.governance/plan-tracker.md":
            (self.gov / "plan-tracker.md").write_text("# Plan\n", encoding="utf-8")
        command = [
            sys.executable, "-I", "-X", "utf8", str(GOVERNANCE_STORE),
            "--project-root", str(self.root), "evidence-append",
            "--task", values["task"], "--type", values["type"],
            "--description", values["description"], "--basis", values["basis"],
            "--gate", values["gate"], "--conclusion", values["conclusion"],
            "--artifacts", values["artifacts"], "--refs", values["refs"],
        ]
        completed = subprocess.run(
            command, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed

    def _release_issues(self):
        binding = {"release_version": "1.2.0",
                   "release_reviewer": "Release Reviewer"}
        receipt = {"reviewer": "Release Reviewer", "verdict": "APPROVED"}
        with patch.object(
                loop_workflow, "_review_receipt",
                return_value=("review-REL-1-R0.md", binding, receipt)), \
             patch.object(loop_alignment, "validate_release_recheck_review",
                          return_value=None), \
             patch.object(loop_revalidation, "exit_issue", return_value=None):
            return loop_workflow.release_issues(self.root, "REL-1", "1.2.0")

    def test_missing_row_blocks_with_the_remedy(self):
        issues = self._release_issues()
        self.assertEqual(len(issues), 1, issues)
        self.assertIn("missing archive evidence row for task REL-1", issues[0])
        self.assertIn("archive verify --record-evidence", issues[0])
        # Review R17 N-5: the row must come from one of the two commands; a
        # hand-written row carries no writer marker and does not qualify.
        self.assertIn("该行必须由这两个命令之一写入", issues[0])

    def test_real_evidence_append_row_unblocks_the_release(self):
        self._append()
        self.assertEqual([], self._release_issues())

    def test_wrong_task_id_does_not_qualify(self):
        self._append(task="REL-9")
        issues = self._release_issues()
        self.assertIn("missing archive evidence row for task REL-1", issues[0])

    def test_type_without_archive_does_not_qualify(self):
        self._append(type="治理记录")
        issues = self._release_issues()
        self.assertIn("不含「归档」", issues[0])

    def test_gate_other_than_g9_does_not_qualify(self):
        self._append(gate="G11")
        issues = self._release_issues()
        self.assertIn("关联 Gate 是 G11", issues[0])

    def test_failed_conclusion_does_not_qualify(self):
        self._append(conclusion="失败")
        issues = self._release_issues()
        self.assertIn("是失败/空", issues[0])

    def test_refs_without_the_archive_index_do_not_qualify(self):
        self._append(refs="repo_file:.governance/plan-tracker.md")
        issues = self._release_issues()
        self.assertIn("refs[]", issues[0])

    def test_archived_volume_rows_are_read(self):
        self._append()
        hot = self.gov / "evidence-log.md"
        row = next(line for line in hot.read_text(encoding="utf-8").split("\n")
                   if line.startswith("| EVD-"))
        hot.write_text("# Evidence\n", encoding="utf-8")
        volume = self.gov / "archive" / "evidence" / "v0.1.0~v1.0.0.md"
        volume.parent.mkdir(parents=True, exist_ok=True)
        volume.write_text("# Archived evidence\n" + row + "\n", encoding="utf-8")
        self.assertEqual([], self._release_issues())

    def test_backslash_refs_are_normalized(self):
        # Review R14 N-6: the stop normalizes `\\` to `/` before resolving the
        # archive index; the writer accepts the backslash spelling as-is.
        self._append(refs="repo_file:.governance\\archive\\index.md")
        self.assertEqual([], self._release_issues())


class ArchiveStopApplicabilityTests(unittest.TestCase):
    """Review R14 must-fix 1 + addendum G-11: a skipped stop is always disclosed."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)

    def _patch_effective(self, value):
        patcher = patch.object(
            loop_workflow, "ARCHIVE_EVIDENCE_EFFECTIVE_DATE", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fixture(self, *, archive=True, started="2026-06-01T00:00:00Z"):
        gov = _write_root(
            self.root, _unit("REL-1", gate="G9", version="1.2.0",
                             reviewer="Release Reviewer"))
        if not archive:
            (gov / "archive" / "index.md").unlink()
            (gov / "archive").rmdir()
        if started is not None:
            _write_event_log(self.root, "REL-1", started)
        return gov

    def _release_issues(self):
        binding = {"release_version": "1.2.0",
                   "release_reviewer": "Release Reviewer"}
        receipt = {"reviewer": "Release Reviewer", "verdict": "APPROVED"}
        with patch.object(
                loop_workflow, "_review_receipt",
                return_value=("review-REL-1-R0.md", binding, receipt)), \
             patch.object(loop_alignment, "validate_release_recheck_review",
                          return_value=None), \
             patch.object(loop_revalidation, "exit_issue", return_value=None):
            return loop_workflow.release_issues(self.root, "REL-1", "1.2.0")

    def _disclosure(self):
        return loop_workflow.release_archive_stop_disclosure(
            self.root, "REL-1", "1.2.0")

    def test_no_archive_directory_is_disclosed_and_not_blocked(self):
        self._fixture(archive=False)
        self._patch_effective(date(2026, 1, 1))
        self.assertEqual([], self._release_issues())
        notes = self._disclosure()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("no .governance/archive directory", notes[0])

    def test_unit_started_before_the_effective_date_is_disclosed(self):
        self._fixture(started="2025-12-01T00:00:00Z")
        self._patch_effective(date(2026, 1, 1))
        self.assertEqual([], self._release_issues())
        notes = self._disclosure()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("before the archive stop's effective date", notes[0])
        self.assertIn("2025-12-01", notes[0])

    def test_effective_date_not_set_is_disclosed(self):
        self._fixture()
        self._patch_effective(None)
        self.assertEqual([], self._release_issues())
        notes = self._disclosure()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("effective date is not set yet", notes[0])

    def test_unit_started_after_the_effective_date_applies(self):
        self._fixture()
        self._patch_effective(date(2026, 1, 1))
        self.assertEqual(
            (True, ""),
            loop_workflow.archive_stop_applicability(
                self.root, {"flow_unit_id": "REL-1"}))
        self.assertEqual([], self._disclosure())

    def test_mixed_offsets_are_compared_as_utc_without_aborting(self):
        # Review R17 N-1: one unit's events may mix an offset-bearing
        # timestamp with a naive one.  The naive one is read as UTC (the
        # product writer always emits "…Z"), so the earliest date drives the
        # stop and neither the release gate nor the disclosure aborts.
        self._fixture(started="2026-06-01T00:00:00Z")
        log = self.root / ".governance" / "loop-event-log.jsonl"
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "unit_id": "REL-1", "event_type": "phase_enter",
                "timestamp": "2025-12-31T12:00:00", "actor": "fixture",
            }) + "\n")
        self._patch_effective(date(2026, 1, 1))
        self.assertEqual(
            date(2025, 12, 31),
            loop_workflow._release_unit_started_on(self.root, "REL-1"))
        self.assertEqual([], self._release_issues())
        notes = self._disclosure()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("before the archive stop's effective date", notes[0])

    def test_negative_offset_start_is_taken_in_utc(self):
        # Review R19 N-2: the start date is the UTC date, not the date of the
        # timestamp's own offset.  2026-01-01T23:00-05:00 is 2026-01-02 UTC,
        # so at an effective date of the 2nd the stop APPLIES (and the missing
        # row blocks) instead of being disclosed as a pre-effective unit.
        self._fixture(started="2026-01-01T23:00:00-05:00")
        self._patch_effective(date(2026, 1, 2))
        self.assertEqual(
            date(2026, 1, 2),
            loop_workflow._release_unit_started_on(self.root, "REL-1"))
        self.assertEqual(
            (True, ""),
            loop_workflow.archive_stop_applicability(
                self.root, {"flow_unit_id": "REL-1"}))
        self.assertEqual([], self._disclosure())
        issues = self._release_issues()
        self.assertIn("missing archive evidence row", issues[0])

    def test_no_readable_start_time_is_disclosed_in_every_shape(self):
        # Review R17 N-3: the fourth not-applicable case — the start time
        # cannot be read.  Four shapes: log missing, log unreadable, no event
        # for this unit, unparseable timestamp.
        log = self.root / ".governance" / "loop-event-log.jsonl"
        for label in ("missing", "unreadable", "no-event", "unparseable"):
            with self.subTest(shape=label):
                if log.is_dir():
                    log.rmdir()
                elif log.exists():
                    log.unlink()
                self._fixture(started=None)
                if label == "unreadable":
                    log.write_bytes(b"\xff\xfe\x00")
                elif label == "no-event":
                    _write_event_log(self.root, "OTHER-1",
                                     "2026-06-01T00:00:00Z")
                elif label == "unparseable":
                    _write_event_log(self.root, "REL-1", "not-a-timestamp")
                self._patch_effective(date(2026, 1, 1))
                self.assertIsNone(loop_workflow._release_unit_started_on(
                    self.root, "REL-1"))
                self.assertEqual([], self._release_issues())
                notes = self._disclosure()
                self.assertEqual(len(notes), 1, notes)
                self.assertIn("has no readable start time", notes[0])

    def test_effective_date_constant_is_empty_or_a_date(self):
        # Review R17 N-2: at candidate freeze the constant is filled with a
        # plain ``datetime.date`` (the K-chain value) or left None; a string
        # or a datetime is not a valid value.
        value = loop_workflow.ARCHIVE_EVIDENCE_EFFECTIVE_DATE
        self.assertTrue(
            value is None or type(value) is date,
            "ARCHIVE_EVIDENCE_EFFECTIVE_DATE must be None or a date, got "
            f"{type(value).__name__}")

    def test_mis_typed_effective_date_degrades_to_a_disclosure(self):
        # Review R17 N-1/N-2: a string or datetime in the effective-date slot
        # is a configuration error; the disclosure faces must report it, not
        # abort the release check or check 37.  Review R19 N-1: an unreadable
        # applicability is NOT "not applicable" — it gets its own prefix.
        for label, value in (("string", "2026-01-01"),
                             ("datetime", datetime(2026, 1, 1, 0, 0))):
            with self.subTest(value=label):
                self._fixture()
                self._patch_effective(value)
                notes = self._disclosure()
                self.assertEqual(len(notes), 1, notes)
                self.assertTrue(
                    notes[0].startswith(
                        "archive stop applicability unreadable:"), notes[0])
                self.assertNotIn("archive stop not applicable", notes[0])
                self.assertIn("could not be read", notes[0])

    def test_check_37_discloses_an_unreadable_applicability(self):
        # Review R19 N-3: both mis-typed values (string and datetime) reach
        # the check-37 face, not just the release precheck face.
        from checks import gate_domain

        view = {"state": "ready", "units": [{
            "flow_unit_id": "REL-1", "release_version": "1.2.0",
            "runtime_status": "completed", "gate_state": {"gate_id": "G9"},
        }]}
        for label, value in (("string", "2026-01-01"),
                             ("datetime", datetime(2026, 1, 1, 0, 0))):
            with self.subTest(value=label):
                self._fixture()
                self._patch_effective(value)
                with patch.object(governance_readers, "loop_state",
                                  return_value=view):
                    notes = gate_domain.release_unit_disclosures(
                        self.root, active_version="1.2.0")
                self.assertEqual(len(notes), 1, notes)
                self.assertTrue(
                    notes[0].startswith(
                        "archive stop applicability unreadable:"), notes[0])
                self.assertIn("could not be read", notes[0])

    def test_check_37_discloses_a_failing_disclosure_call(self):
        # The check-37 face keeps its own capture around the producer so an
        # unreadable applicability can never abort the daily check.  Review
        # R19 N-1: this path also uses the own "applicability unreadable"
        # prefix, never the "not applicable" one.
        from checks import gate_domain

        self._fixture()
        view = {"state": "ready", "units": [{
            "flow_unit_id": "REL-1", "release_version": "1.2.0",
            "runtime_status": "completed", "gate_state": {"gate_id": "G9"},
        }]}
        with patch.object(governance_readers, "loop_state", return_value=view), \
                patch.object(loop_workflow, "release_archive_stop_disclosure",
                             side_effect=TypeError("bad effective date")):
            notes = gate_domain.release_unit_disclosures(
                self.root, active_version="1.2.0")
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(
            notes[0].startswith("archive stop applicability unreadable:"),
            notes[0])
        self.assertIn("could not be read", notes[0])

    def test_release_readiness_details_carry_the_disclosure(self):
        import release_readiness

        self._fixture(archive=False)
        self._patch_effective(date(2026, 1, 1))
        details, issues = {}, []
        release_readiness.release_delivery(
            details, issues, lambda: self.root, None, "1.2.0",
            "candidate", False)
        notes = details["release_loop"]["archive_stop_disclosures"]
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("no .governance/archive directory", notes[0])

    def test_check_37_discloses_the_same_line(self):
        from checks import gate_domain

        self._fixture(archive=False)
        self._patch_effective(date(2026, 1, 1))
        view = {"state": "ready", "units": [{
            "flow_unit_id": "REL-1", "release_version": "1.2.0",
            "runtime_status": "completed", "gate_state": {"gate_id": "G9"},
        }]}
        with patch.object(governance_readers, "loop_state", return_value=view):
            notes = gate_domain.release_unit_disclosures(
                self.root, active_version="1.2.0")
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("no .governance/archive directory", notes[0])

    def test_check_37_section_prints_the_disclosure_as_info(self):
        import health_delivery_sections

        with patch("checks.gate_domain.release_unit_disclosures",
                   return_value=["archive stop not applicable: REL-1 "
                                 "(1.2.0) — the project keeps no "
                                 ".governance/archive directory"]), \
                redirect_stdout(io.StringIO()) as out:
            health_delivery_sections.section_37_release_gates(
                lambda _root: [], str(self.root))
        text = out.getvalue()
        self.assertIn("[INFO] archive stop not applicable: REL-1", text)
        self.assertIn("[PASS] No unsupported release certification", text)


class ArchiveVerifyEvidenceTests(unittest.TestCase):
    """Design 12.2 ①: archive verify records the row only after it passes."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        self.gov = _write_root(self.root)

    def _run_verify(self, *, passing=True, record=True, task="REL-1"):
        from archive_cli import _cli_cmd_verify

        result = {"pass": passing, "total_archived_tasks": 0,
                  "total_index_entries": 0,
                  "issues": [] if passing else ["index missing"]}
        impl = {"ROOT": self.root,
                "verify_archive_integrity": lambda: result}
        args = argparse.Namespace(command="verify", record_evidence=record,
                                  record_task=task, record_gate="G9")
        with redirect_stdout(io.StringIO()) as out:
            _cli_cmd_verify(args, impl)
        return out.getvalue()

    def _rows(self):
        return [line for line in (self.gov / "evidence-log.md")
                .read_text(encoding="utf-8").split("\n")
                if line.startswith("| EVD-")]

    def test_passing_verify_with_the_option_writes_the_row(self):
        printed = self._run_verify()
        self.assertIn("Evidence row: EVD-", printed)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("| REL-1 |", rows[0])
        self.assertIn("治理数据归档", rows[0])
        self.assertIn("| G9 |", rows[0])
        self.assertIn("✅ 通过", rows[0])
        self.assertIn("refs[repo_file:.governance/archive/index.md=resolvable]",
                      rows[0])

    def test_failing_verify_writes_nothing_and_keeps_its_exit_code(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            self._run_verify(passing=False)
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(self._rows(), [])

    def test_verify_without_the_option_keeps_the_daily_behavior(self):
        printed = self._run_verify(record=False)
        self.assertNotIn("Evidence row", printed)
        self.assertEqual(self._rows(), [])

    def test_record_evidence_without_task_exits_two(self):
        from archive_cli import _cli_cmd_verify

        result = {"pass": True, "total_archived_tasks": 0,
                  "total_index_entries": 0, "issues": []}
        impl = {"ROOT": self.root, "verify_archive_integrity": lambda: result}
        args = argparse.Namespace(command="verify", record_evidence=True,
                                  record_task=None, record_gate="G9")
        with redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit) as raised:
            _cli_cmd_verify(args, impl)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--record-evidence requires --task", err.getvalue())
        self.assertEqual(self._rows(), [])

    def test_write_failure_exits_two_without_a_row(self):
        import governance_store
        from archive_cli import _cli_cmd_verify

        result = {"pass": True, "total_archived_tasks": 0,
                  "total_index_entries": 0, "issues": []}
        impl = {"ROOT": self.root, "verify_archive_integrity": lambda: result}
        args = argparse.Namespace(command="verify", record_evidence=True,
                                  record_task="REL-1", record_gate="G9")
        with patch.object(governance_store, "evidence_append",
                          side_effect=OSError("disk full")), \
                redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit) as raised:
            _cli_cmd_verify(args, impl)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("evidence row not written", err.getvalue())
        self.assertEqual(self._rows(), [])


class PublishedReceiptScanScopeTests(unittest.TestCase):
    """Design 6.5: only the release unit's closure enters the scan."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        dependency = _unit("D-1", dependencies=(), gate="G6")
        unrelated = _unit("X-1", gate="G6")
        release = _unit("REL-1", gate="G9", version="1.2.0",
                        reviewer="Release Reviewer", dependencies=("D-1",))
        self.gov = _write_root(self.root, release, dependency, unrelated)
        # Addendum G-11: this class relies on the archive stop applying (one
        # case asserts it is the only remaining failure), so the effective
        # date and the unit start are fixed here too.
        effective = patch.object(
            loop_workflow, "ARCHIVE_EVIDENCE_EFFECTIVE_DATE", date(2026, 1, 1))
        effective.start()
        self.addCleanup(effective.stop)
        _write_event_log(self.root, "REL-1", "2026-06-01T00:00:00Z")

    def _release_issues(self, *, verify_attempt=None, capture=None):
        binding = {"release_version": "1.2.0",
                   "release_reviewer": "Release Reviewer"}
        receipt = {"reviewer": "Release Reviewer", "verdict": "APPROVED"}
        patches = [
            patch.object(loop_workflow, "_review_receipt",
                         return_value=("review-REL-1-R0.md", binding, receipt)),
            patch.object(loop_alignment, "validate_release_recheck_review",
                         return_value=None),
            patch.object(loop_revalidation, "exit_issue", return_value=None),
        ]
        if verify_attempt is not None:
            patches.append(patch.object(
                loop_receipts, "verify_attempt", side_effect=verify_attempt))
        if capture is not None:
            def fake_unfinished(root, state, unit, children=False,
                                published_scan=None):
                capture.append(set(published_scan.evidence_refs))
                return []
            patches.append(patch.object(
                loop_workflow, "_unfinished", side_effect=fake_unfinished))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return loop_workflow.release_issues(self.root, "REL-1", "1.2.0")

    def test_closure_ids_cover_dependencies_and_children(self):
        child = _unit("C-1", parent="D-1", gate="G6")
        state = _state(_unit("REL-2", gate="G9", version="2.0.0",
                             reviewer="Release Reviewer"),
                       _unit("D-1", gate="G6"), child,
                       _unit("X-1", gate="G6"))
        release = state["flow_units"][0]
        release["dependencies"] = ["D-1"]
        closure = loop_workflow._release_closure_ids(state, release)
        self.assertEqual(closure, {"REL-2", "D-1", "C-1"})

    def test_scan_carries_only_the_release_closure_refs(self):
        captured = []
        self._release_issues(capture=captured)
        self.assertEqual(len(captured), 1)
        self.assertIn("review-REL-1-R0.md", captured[0])
        self.assertIn("review-D-1-R0.md", captured[0])
        self.assertNotIn("review-X-1-R0.md", captured[0])

    def test_out_of_closure_problem_receipt_does_not_block(self):
        def failing_if_out_of_scope(root, unit, item, attempt, *,
                                    ledger=None, published_scan=None):
            if "review-X-1-R0.md" in set(published_scan.evidence_refs):
                raise ValueError("out-of-scope review object entered the scan")

        issues = self._release_issues(verify_attempt=failing_if_out_of_scope)
        self.assertFalse(any("D-1" in issue for issue in issues), issues)
        # The archive stop is still the only remaining gate failure.
        self.assertTrue(any("archive evidence" in issue for issue in issues), issues)

    def test_closure_problem_receipt_still_blocks(self):
        def failing_on_dependency(root, unit, item, attempt, *,
                                  ledger=None, published_scan=None):
            if unit["flow_unit_id"] == "D-1":
                raise ValueError("closure receipt is broken")

        issues = self._release_issues(verify_attempt=failing_on_dependency)
        self.assertTrue(any("D-1" in issue for issue in issues), issues)


class LoopStatusScopeTests(unittest.TestCase):
    """Design 6.6: loop status limits units to the release closure."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        self.gov = _write_root(
            self.root,
            _unit("REL-1", gate="G9", version="1.2.0",
                  reviewer="Release Reviewer"),
            _unit("X-1", gate="G6"))
        self.report = {
            "state": "ready", "no_global_stage": True, "message": None,
            "summary": {},
            "units": [{"flow_unit_id": "REL-1"}, {"flow_unit_id": "X-1"}],
        }

    def _run_status(self, *, release_scope_version=None, unit=None):
        args = argparse.Namespace(action="status", unit=unit,
                                  release_scope=release_scope_version)
        with patch.object(governance_readers, "loop_state",
                          return_value=dict(self.report)), \
             patch.object(task_row_mutations, "status_task_row_hints",
                          side_effect=lambda root, result, units: result):
            return loop_workflow.run(self.root, args)

    def test_scope_limits_units_and_discloses(self):
        result = self._run_status(release_scope_version="1.2.0")
        self.assertEqual([unit["flow_unit_id"] for unit in result["units"]],
                         ["REL-1"])
        self.assertEqual(result["scope_message"], "scoped to release 1.2.0")
        self.assertEqual(result["omitted_units"], 1)

    def test_daily_run_is_unchanged(self):
        result = self._run_status()
        self.assertEqual(len(result["units"]), 2)
        self.assertNotIn("scope_message", result)

    def test_unit_outside_the_closure_is_unknown(self):
        from cli_diagnostics import Refusal

        with self.assertRaises(Refusal):
            self._run_status(release_scope_version="1.2.0", unit="X-1")

    def test_parser_accepts_the_option(self):
        completed = subprocess.run(
            [sys.executable, "-I", "-X", "utf8",
             str(INFRA / "verify_workflow.py"), "loop", "status", "--help"],
            capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--release-scope", completed.stdout)


class ReleaseTextRenderingTests(unittest.TestCase):
    """Design 6.1/6.2 visible parts: report-only faces and the hook INFO line."""

    def _render(self, payload):
        from release_validation_cli import cmd_check_release

        args = argparse.Namespace(
            json=False, version=None, runtime_adapters=False,
            skip_execution_gates=True, lineage_mode="candidate")
        with redirect_stdout(io.StringIO()) as out:
            cmd_check_release(args,
                              check_release_readiness=lambda **kwargs: payload,
                              write_cli_json=lambda *a, **k: None)
        return out.getvalue()

    def _payload(self):
        return {
            "pass": True, "issues": [],
            "report_only": [
                "archive integrity: stale archive row",
                "decision projection: projection drifted",
                "project CI: claim without run",
                "orphan report-only line",
            ],
            "details": {
                "sd_integrity": {"pass": False, "issues": ["hook unreadable"],
                                 "local_hook_state": ["<worktree>/.git/hooks"],
                                 "local_hook_state_error": None},
                "archive_integrity": {"pass": False,
                                      "issues": ["stale archive row"],
                                      "report_only": True},
                "decision_projection": {"pass": False, "status": "stale",
                                        "issues": ["projection drifted"]},
                "project_ci_evidence": {"pass": False,
                                        "issues": ["claim without run"],
                                        "report_only": True},
                "changelog": {"pass": True, "issues": []},
            },
        }

    def test_report_only_faces_never_print_fail(self):
        text = self._render(self._payload())
        self.assertNotIn("[FAIL] archive integrity", text)
        self.assertNotIn("[FAIL] decision projection", text)
        self.assertNotIn("[FAIL] project ci evidence", text)
        self.assertIn("[REPORT-ONLY] archive integrity", text)
        self.assertIn("[REPORT-ONLY] decision projection", text)
        self.assertIn("[REPORT-ONLY] project ci evidence", text)

    def test_judged_faces_keep_their_status(self):
        text = self._render(self._payload())
        self.assertIn("[FAIL] sd integrity", text)
        self.assertIn("[PASS] changelog", text)
        self.assertIn("Result: PASSED", text)

    def test_local_hook_state_gets_one_info_section(self):
        text = self._render(self._payload())
        self.assertIn("[INFO] local hook state", text)
        self.assertIn("<worktree>/.git/hooks", text)

    def test_empty_hook_error_prints_no_unresolvable_line(self):
        # Review R14 N-6: the success path carries the key with an empty value;
        # the consumer judges it by truth and prints no `unresolvable` line.
        text = self._render(self._payload())
        self.assertNotIn("- unresolvable:", text)

    def test_failed_release_decision_row_gets_its_own_fail_line(self):
        # Review R14 N-1: the row's failure rides the aggregate issues while
        # the face prints as report-only; the blocking line must still say FAIL.
        from release_validation_cli import cmd_check_release

        payload = self._payload()
        payload["pass"] = False
        payload["issues"] = ["release decision row: no approved row"]
        payload["details"]["decision_projection"]["release_decision_row"] = {
            "pass": False, "status": "missing",
            "issues": ["no approved tag-authorization row for v1.2.0"],
        }
        args = argparse.Namespace(
            json=False, version=None, runtime_adapters=False,
            skip_execution_gates=True, lineage_mode="candidate")
        stream = io.StringIO()
        with redirect_stdout(stream), self.assertRaises(SystemExit) as raised:
            cmd_check_release(args,
                              check_release_readiness=lambda **kwargs: payload,
                              write_cli_json=lambda *a, **k: None)
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("[FAIL] decision projection: release decision row — "
                      "no approved tag-authorization row for v1.2.0",
                      stream.getvalue())

    def test_inapplicable_archive_stop_gets_an_info_line(self):
        # Review R14 must-fix 1: a skipped archive stop is disclosed.
        payload = self._payload()
        payload["details"]["release_loop"] = {
            "pass": True, "unit": None, "issues": [],
            "archive_stop_disclosures": [
                "archive stop not applicable: REL-1 (1.2.0) — the project "
                "keeps no .governance/archive directory"],
        }
        text = self._render(payload)
        self.assertIn("[INFO] archive stop not applicable: REL-1", text)

    def test_unreadable_applicability_gets_its_own_info_prefix(self):
        # Review R19 N-1: "applicability unreadable" is not "not applicable";
        # the text face must keep the two apart (the gate already fails on
        # the former, so the same prefix would misreport the reason).
        payload = self._payload()
        payload["details"]["release_loop"] = {
            "pass": True, "unit": None, "issues": [],
            "archive_stop_disclosures": [
                "archive stop applicability unreadable: REL-1 (1.2.0) — "
                "bad effective date"],
        }
        text = self._render(payload)
        self.assertIn(
            "[INFO] archive stop applicability unreadable: REL-1", text)
        self.assertNotIn("[INFO] archive stop not applicable: REL-1", text)

    def test_unresolvable_local_hook_state_is_disclosed_as_info(self):
        # Review R11 N-13 consumer half (delivered with G4b): the producer
        # puts a resolution failure in local_hook_state_error, not in the
        # path list; the renderer shows it as one [INFO] line and never
        # turns it into a judged FAIL.
        payload = self._payload()
        payload["details"]["sd_integrity"] = {
            "pass": False, "issues": ["hook unreadable"],
            "local_hook_state": [],
            "local_hook_state_error": "no worktree",
        }
        text = self._render(payload)
        self.assertIn("[INFO] local hook state", text)
        self.assertIn("- unresolvable: no worktree", text)
        self.assertNotIn("[FAIL] local hook state", text)

    def test_unmatched_top_level_report_only_lines_are_disclosed(self):
        text = self._render(self._payload())
        self.assertIn("[INFO] report-only disclosures:", text)
        self.assertIn("orphan report-only line", text)

    def test_failed_verdict_still_exits_one(self):
        payload = self._payload()
        payload["pass"] = False
        payload["issues"] = ["changelog: missing entry"]
        with self.assertRaises(SystemExit) as raised:
            self._render(payload)
        self.assertEqual(raised.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
