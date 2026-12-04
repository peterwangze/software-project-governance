"""REL-108 S4 (FIX-558, errata r3) — ``review-record --force``.

Contract (design-0.102.1 applied S4 r3):

  - ``--record-only --force`` overwrites an independent record with an audit
    trail: the previous record is backed up beside it, the new record carries
    the ``force_overwrite`` marker, and the summary reports
    ``force_overwrite`` + ``previous_record_backup``;
  - an existing record that is bound to a unit or gate — ``- unit:`` /
    ``- gate:`` field lines, or a ledger ``review_recorded`` event carrying
    ``loop_binding`` — is never overwritten (record bytes unchanged, no
    backup, nothing else written);
  - the command entry refuses ``--force`` without ``--record-only`` and
    without ``--unit``/``--gate``; the library refuses it for any
    unit/gate-bound registration;
  - overwriting a record that names a reviewer requires ``--reviewer``; an
    unnamed record may be overwritten without one;
  - refusals carry a ``details.cause_key`` and a complete new-round command
    remedy (``--result`` and ``--report`` included, both required).

Real subprocesses against temp governance directories (no mock argparse);
the two library-layer cases call ``write_review_record`` directly.
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import review_record  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"

TASK = "FIX-558"
OTHER_TASK = "OTHER-901"
REVIEWER = "Code Reviewer Noether"
OLD_GATE_CAUSE = "a consumed gate review is immutable; use a new review round"
NOTES_REMEDY = (
    "Register a new review round instead: review-record --task <T> "
    "--round <n+1> --result <结论> --report <path> --reviewer <同一角色> "
    "--unit <id> --gate <Gx> --bind-file <path>")
BOUND_EXISTING_CAUSE = (
    "the existing review record is bound to a unit or gate and is immutable; "
    "--force does not overwrite it")
BOUND_REGISTRATION_CAUSE = (
    "--force does not apply to a registration that binds a unit or gate; "
    "that review record is never overwritten")
WITHOUT_RECORD_ONLY_CAUSE = (
    "--force is effective only together with --record-only: an independent "
    "record can be replaced deliberately, a registration that may bind a unit "
    "or gate cannot")
OVERWRITE_REVIEWER_CAUSE = (
    "overwriting an existing record requires --reviewer: an unnamed overwrite "
    "would replace its reviewer with unknown")


def _run_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["COLUMNS"] = "200"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    env.pop("GOVERNANCE_CLI_TRACEBACK", None)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120,
    )


def _json_stdout(testcase, completed):
    """The refusal face: stdout JSON, exit 2, no argparse usage."""
    testcase.assertEqual(completed.returncode, 2, completed.stderr)
    testcase.assertNotIn("usage:", completed.stderr)
    try:
        return json.loads(completed.stdout)
    except ValueError:
        testcase.fail("stdout is not JSON: {0!r}; stderr={1!r}".format(
            completed.stdout, completed.stderr))


def _norm(text):
    return "".join(str(text or "").split())


class _ForceFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".governance").mkdir()
        self.report = self.root / "review-report.md"
        self.report.write_text(
            "# report\n**审查结论**: **APPROVED**\n", encoding="utf-8")

    def tearDown(self):
        # Snapshot copies are read-only by design; restore writability so
        # the temp cleanup succeeds on Windows.
        snap_root = self.root / ".governance" / "review-snapshots"
        if snap_root.is_dir():
            for path in snap_root.rglob("*"):
                try:
                    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
        self._tmp.cleanup()

    @property
    def gov(self):
        return self.root / ".governance"

    @property
    def record(self):
        return self.gov / "review-{0}-R0.md".format(TASK)

    def review_record(self, result, *extra):
        return _run_cli([
            "review-record", "--project-root", str(self.root),
            "--task", TASK, "--round", "0", "--result", result,
            "--report", str(self.report), "--reviewer", REVIEWER,
            *extra,
        ], self.root)

    def review_record_anon(self, result, *extra):
        return _run_cli([
            "review-record", "--project-root", str(self.root),
            "--task", TASK, "--round", "0", "--result", result,
            "--report", str(self.report),
            *extra,
        ], self.root)

    def start_unit(self, unit_id=TASK):
        """Declare one open loop unit and return its current gate id."""
        from loop_workflow import start
        start(self.root, unit_id=unit_id, tier="inner",
              goal="Exercise the review-record --force contract",
              acceptance="A unit-scoped review cannot be force-overwritten")
        runtime = json.loads(
            (self.gov / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        for unit in runtime["flow_units"]:
            if unit["flow_unit_id"] == unit_id:
                return unit["gate_state"]["gate_id"]
        self.fail("unit {0} missing from the runtime".format(unit_id))

    def tree_snapshot(self):
        """Byte map of .governance, excluding only review-record.lock."""
        snapshot = {}
        for path in self.gov.rglob("*"):
            rel = path.relative_to(self.gov).as_posix()
            if rel == "review-record.lock":
                continue
            snapshot[rel] = path.read_bytes() if path.is_file() else "<dir>"
        return snapshot

    def backups(self):
        return sorted(self.gov.glob("review-{0}-R0.pre-*.md".format(TASK)))

    def assert_new_round_remedy(self, payload):
        command = _norm(review_record._NEW_ROUND_COMMAND)
        self.assertIn(command, _norm(payload.get("remedy")))

    def assert_zero_write(self, before, record_bytes):
        self.assertEqual(self.tree_snapshot(), before)
        if record_bytes is not None:
            self.assertEqual(self.record.read_bytes(), record_bytes)
        self.assertEqual(self.backups(), [])


class RecordOnlyForceTests(_ForceFixture):
    def test_reusing_the_original_verdict_keeps_one_current_review(self):
        from review_identity import AggregateReviews

        initial = self.report.read_bytes()
        transactions = []
        for verdict, force in (("APPROVED", False), ("NEEDS_CHANGE", True), ("APPROVED", True)):
            if verdict == "NEEDS_CHANGE":
                self.report.write_bytes(initial.replace(b"APPROVED", b"NEEDS_CHANGE"))
            else:
                self.report.write_bytes(initial)
            args = ("--record-only", "--force") if force else ("--record-only",)
            result = self.review_record(verdict, *args)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            payload = json.loads(result.stdout)
            transactions.append(payload["ledger"]["transaction_id"])
            aggregate = AggregateReviews(self.gov)
            self.assertEqual(aggregate.issues, [])
            current, = aggregate.current
            self.assertEqual(current.file.verdict, verdict)
            self.assertEqual(current.candidate.event["transaction_id"], transactions[-1])
            self.assertEqual([old.candidate.event["transaction_id"] for old in current.history],
                             transactions[:-1])

        physical_locations = [entry.row.location for entry in (*current.history, current)]
        self.assertEqual(len(set(physical_locations)), 3)
        self.assertEqual(len(self.backups()), 2)

    def test_force_overwrites_independent_record_with_backup_and_markers(self):
        first = self.review_record("APPROVED", "--record-only")
        self.assertEqual(first.returncode, 0, first.stderr)
        original = self.record.read_text(encoding="utf-8")

        # A corrected report carries the corrected verdict (FEAT-094 ③).
        self.report.write_text(
            "# report\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        second = self.review_record("NEEDS_CHANGE", "--record-only", "--force")
        self.assertEqual(second.returncode, 0, second.stderr)
        payload = json.loads(second.stdout)
        self.assertTrue(payload.get("force_overwrite"), payload)

        backup = Path(payload["previous_record_backup"])
        self.assertTrue(backup.is_file(), backup)
        self.assertTrue(
            backup.name.startswith("review-{0}-R0.pre-".format(TASK)),
            backup.name)
        self.assertEqual(backup.read_text(encoding="utf-8"), original)

        new_text = self.record.read_text(encoding="utf-8")
        self.assertIn("**审查结论**: **NEEDS_CHANGE**", new_text)
        self.assertIn("- force_overwrite:", new_text)
        self.assertIn(backup.name, new_text)

    def test_force_on_fresh_record_is_a_plain_write(self):
        completed = self.review_record("APPROVED", "--record-only", "--force")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertNotIn("force_overwrite", payload)
        self.assertEqual(self.backups(), [])


class ExistingBoundRecordForceTests(_ForceFixture):
    def _register_aborted_gate_record(self, gate):
        self.report.write_text(
            "# report\nNo verdict token in this gate record.\n",
            encoding="utf-8")
        completed = self.review_record(
            "ABORTED", "--unit", TASK, "--gate", gate)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        text = self.record.read_text(encoding="utf-8")
        self.assertIn("- gate:", text)
        return text

    def _assert_bound_refusal(self, before, record_bytes):
        completed = self.review_record("UNKNOWN", "--record-only", "--force")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "loop_binding", payload)
        self.assertEqual(payload.get("disposition"), "validation", payload)
        self.assertEqual(payload.get("cause"), BOUND_EXISTING_CAUSE, payload)
        self.assertEqual(payload.get("details", {}).get("cause_key"),
                         "force_on_bound_existing_record", payload)
        self.assert_new_round_remedy(payload)
        self.assert_zero_write(before, record_bytes)

    def test_record_face_bound_record_is_refused(self):
        gate = self.start_unit()
        self._register_aborted_gate_record(gate)
        before = self.tree_snapshot()
        record_bytes = self.record.read_bytes()
        self._assert_bound_refusal(before, record_bytes)

    def test_ledger_face_bound_record_is_refused(self):
        try:
            from authority_ledger import _read_events_raw, ledger_paths
        except (ImportError, AttributeError):
            self.skipTest("ledger face fallback: _read_events_raw unavailable")
        gate = self.start_unit()
        text = self._register_aborted_gate_record(gate)
        kept = [line for line in text.splitlines()
                if not (line.startswith("- unit:") or line.startswith("- gate:"))]
        self.record.write_text("\n".join(kept) + "\n", encoding="utf-8")
        self.assertNotIn("- gate:", self.record.read_text(encoding="utf-8"))
        _dir, events_path, _snap = ledger_paths(self.gov)
        self.assertTrue(events_path.is_file())
        before = self.tree_snapshot()
        record_bytes = self.record.read_bytes()
        self._assert_bound_refusal(before, record_bytes)


class LedgerUnreadableGuardTests(_ForceFixture):
    def test_unreadable_ledger_fails_closed_without_writing(self):
        first = self.review_record("APPROVED", "--record-only")
        self.assertEqual(first.returncode, 0, first.stderr)
        from authority_ledger import ledger_paths
        _dir, events_path, _snap = ledger_paths(self.gov)
        original = events_path.read_bytes()
        record_bytes = self.record.read_bytes()
        corruptions = {
            "torn tail": original + b'{"seq": 99',
            "not utf-8": original + b"\xff\xfe",
            "json but not an object": original + b"\n[1]\n",
        }
        try:
            for label, corrupted in corruptions.items():
                with self.subTest(corruption=label):
                    events_path.write_bytes(corrupted)
                    before = self.tree_snapshot()
                    completed = self.review_record(
                        "APPROVED", "--record-only", "--force")
                    payload = _json_stdout(self, completed)
                    self.assertEqual(payload.get("code"), "ledger_refused",
                                     payload)
                    self.assert_zero_write(before, record_bytes)
        finally:
            events_path.write_bytes(original)


class EntryForceRefusalTests(_ForceFixture):
    def _assert_entry_refusal(self, before, record_bytes):
        payload = _json_stdout(self, self.review_record("APPROVED", "--force"))
        self.assertEqual(payload.get("code"), "loop_binding", payload)
        self.assertEqual(payload.get("disposition"), "validation", payload)
        self.assertEqual(payload.get("cause"), WITHOUT_RECORD_ONLY_CAUSE,
                         payload)
        self.assertEqual(payload.get("details", {}).get("cause_key"),
                         "force_without_record_only", payload)
        remedy = _norm(payload.get("remedy"))
        self.assertIn("--record-only--force", remedy)
        self.assert_new_round_remedy(payload)
        self.assert_zero_write(before, record_bytes)

    def test_force_without_record_only_is_refused_at_the_entry(self):
        self.start_unit(unit_id=OTHER_TASK)
        before = self.tree_snapshot()
        self._assert_entry_refusal(before, None)
        self.assertFalse(self.record.exists())

    def test_force_without_record_only_on_an_existing_record_is_refused(self):
        self.assertEqual(
            self.review_record("APPROVED", "--record-only").returncode, 0)
        before = self.tree_snapshot()
        record_bytes = self.record.read_bytes()
        self._assert_entry_refusal(before, record_bytes)


class GateRecordForceRefusalTests(_ForceFixture):
    def test_force_with_unit_or_gate_is_refused_and_points_to_a_new_round(self):
        gate = self.start_unit()
        cases = (
            (("--unit", TASK), "force_on_bound_registration"),
            (("--gate", gate), "force_on_bound_registration"),
            (("--unit", TASK, "--gate", gate), "force_on_bound_registration"),
            (("--record-only", "--gate", gate), "force_with_record_only_gate"),
        )
        for extra, cause_key in cases:
            with self.subTest(extra=extra):
                before = self.tree_snapshot()
                completed = self.review_record("APPROVED", "--force", *extra)
                payload = _json_stdout(self, completed)
                self.assertEqual(payload.get("code"), "loop_binding", payload)
                self.assertEqual(payload.get("disposition"), "validation",
                                 payload)
                self.assertEqual(payload.get("details", {}).get("cause_key"),
                                 cause_key, payload)
                self.assert_new_round_remedy(payload)
                self.assert_zero_write(before, None)

    def test_record_only_gate_force_has_its_own_cause(self):
        self.start_unit()
        before = self.tree_snapshot()
        completed = self.review_record(
            "APPROVED", "--record-only", "--gate", "G6", "--force")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "loop_binding", payload)
        self.assertEqual(payload.get("details", {}).get("cause_key"),
                         "force_with_record_only_gate", payload)
        self.assertIn("independent observation", payload.get("cause", ""))
        self.assertNotIn(OLD_GATE_CAUSE, payload.get("cause", ""))
        self.assert_new_round_remedy(payload)
        self.assert_zero_write(before, None)

    def test_force_with_record_only_unit_is_refused(self):
        self.start_unit()
        before = self.tree_snapshot()
        completed = self.review_record(
            "APPROVED", "--record-only", "--unit", TASK, "--force")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "loop_binding", payload)
        self.assertEqual(payload.get("disposition"), "validation", payload)
        self.assertEqual(payload.get("details", {}).get("cause_key"),
                         "force_with_record_only_unit", payload)
        self.assert_new_round_remedy(payload)
        self.assert_zero_write(before, None)


class RecordOnlyGateWithoutForceGuardTests(_ForceFixture):
    def test_independent_gate_refusal_is_unchanged(self):
        # (5) guard: the pre-existing no-force refusal keeps its literal.
        before = self.tree_snapshot()
        completed = self.review_record(
            "APPROVED", "--record-only", "--gate", "G6")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "command_refused", payload)
        self.assertEqual(payload.get("cause"),
                         "an independent observation cannot apply a gate verdict",
                         payload)
        self.assertEqual(self.tree_snapshot(), before)


class LibraryBoundForceTests(_ForceFixture):
    def _write(self, **overrides):
        kwargs = {
            "root": self.root,
            "task_id": TASK,
            "round_n": 0,
            "result": "APPROVED",
            "report_path": str(self.report),
            "reviewer": REVIEWER,
            "force": True,
        }
        kwargs.update(overrides)
        return review_record.write_review_record(**kwargs)

    def _assert_bound_envelope(self, summary):
        self.assertIn("error", summary)
        self.assertEqual(summary.get("code"), "loop_binding", summary)
        self.assertEqual(summary.get("details", {}).get("cause_key"),
                         "force_on_bound_registration", summary)
        self.assert_new_round_remedy(summary)

    def test_library_force_with_open_unit_is_refused_with_cause_key(self):
        self.start_unit()
        before = self.tree_snapshot()
        summary = self._write()
        self._assert_bound_envelope(summary)
        self.assertEqual(self.tree_snapshot(), before)

    def test_library_force_is_refused_before_review_binding(self):
        self.start_unit()
        import loop_workflow
        before = self.tree_snapshot()
        with mock.patch.object(
                loop_workflow, "review_binding",
                wraps=loop_workflow.review_binding) as probe:
            summary = self._write()
        self.assertFalse(probe.called,
                         "the refused request still called review_binding")
        self._assert_bound_envelope(summary)
        self.assertEqual(self.tree_snapshot(), before)


class OverwriteRequiresReviewerTests(_ForceFixture):
    def test_named_record_requires_reviewer_on_force(self):
        self.assertEqual(
            self.review_record("APPROVED", "--record-only").returncode, 0)
        self.report.write_text(
            "# report\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        before = self.tree_snapshot()
        record_bytes = self.record.read_bytes()
        payload = _json_stdout(
            self, self.review_record_anon("NEEDS_CHANGE", "--record-only", "--force"))
        self.assertEqual(payload.get("code"), "command_refused", payload)
        self.assertEqual(payload.get("disposition"), "validation", payload)
        self.assertEqual(payload.get("cause"), OVERWRITE_REVIEWER_CAUSE,
                         payload)
        self.assertEqual(payload.get("details", {}).get("cause_key"),
                         "force_overwrite_requires_reviewer", payload)
        self.assertIn("--record-only--force--reviewer",
                      _norm(payload.get("remedy")))
        self.assert_zero_write(before, record_bytes)

    def test_unnamed_record_can_be_overwritten_without_reviewer(self):
        first = self.review_record_anon("APPROVED", "--record-only")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("- reviewer: unknown",
                      self.record.read_text(encoding="utf-8"))
        self.report.write_text(
            "# report\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        second = self.review_record_anon(
            "NEEDS_CHANGE", "--record-only", "--force")
        self.assertEqual(second.returncode, 0, second.stderr)
        payload = json.loads(second.stdout)
        self.assertTrue(payload.get("force_overwrite"), payload)
        self.assertTrue(Path(payload["previous_record_backup"]).is_file())
        self.assertIn("- reviewer: unknown",
                      self.record.read_text(encoding="utf-8"))


class ExistingRecordRefusalTests(_ForceFixture):
    def test_duplicate_without_force_is_review_record_exists(self):
        first = self.review_record("APPROVED", "--record-only")
        self.assertEqual(first.returncode, 0, first.stderr)
        original = self.record.read_text(encoding="utf-8")

        self.report.write_text(
            "# report\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        completed = self.review_record("NEEDS_CHANGE", "--record-only")
        payload = _json_stdout(self, completed)
        self.assertEqual(payload.get("code"), "review_record_exists", payload)
        self.assertEqual(payload.get("disposition"), "conflict", payload)
        self.assert_new_round_remedy(payload)
        # Zero write: no overwrite, no backup.
        self.assertEqual(self.record.read_text(encoding="utf-8"), original)
        self.assertEqual(self.backups(), [])


class HelpAndShapeTests(_ForceFixture):
    def _help_text(self):
        completed = _run_cli(["review-record", "--help"], _INFRA_DIR)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return " ".join(completed.stdout.split())

    def test_help_states_the_three_force_limits(self):
        text = self._help_text()
        self.assertIn(
            "Effective only for --record-only registrations", text)
        self.assertIn("is overwritten only with its own --reviewer", text)
        self.assertIn("cannot overwrite a gate review", text)
        self.assertIn("--result <", text)
        self.assertIn("--report <", text)

    def test_command_shapes_have_one_source(self):
        command = _norm(review_record._NEW_ROUND_COMMAND)
        overwrite = _norm(review_record._OVERWRITE_COMMAND)
        self.assertEqual(_norm(review_record._NEW_ROUND_REMEDY),
                         _norm(NOTES_REMEDY))
        self.assertEqual(_norm(review_record._NEW_ROUND_REMEDY),
                         "Registeranewreviewroundinstead:" + command)

        self.assertEqual(
            self.review_record("APPROVED", "--record-only").returncode, 0)
        duplicate = _json_stdout(
            self, self.review_record("APPROVED", "--record-only"))
        self.assertTrue(_norm(duplicate.get("remedy")).endswith(command))

        self.start_unit(unit_id=OTHER_TASK)
        entry = _json_stdout(self, self.review_record("APPROVED", "--force"))
        self.assertTrue(_norm(entry.get("remedy")).endswith(command))

        text = _norm(self._help_text())
        self.assertIn(command, text)

        self.report.write_text(
            "# report\n**审查结论**: **NEEDS_CHANGE**\n", encoding="utf-8")
        overwrite_payload = _json_stdout(
            self, self.review_record_anon("NEEDS_CHANGE", "--record-only", "--force"))
        self.assertIn(overwrite, _norm(overwrite_payload.get("remedy")))
        self.assertIn(overwrite, text)


if __name__ == "__main__":
    unittest.main()
