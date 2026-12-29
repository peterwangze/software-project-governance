"""Read review transactions through their native writer, receipts and reporting faces."""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
INFRA = _HERE.parent
for _path in (str(_HERE), str(INFRA)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402

import authority_ledger as ledger
import commit_review
import loop_materials
import loop_workflow as loops
import review_facts
import review_record
from checks.loop_receipts import receipt_issues, verify_attempt
from tests.test_review_record import _prepare_review_repository


TASK = "FIX-578"
REVIEW = "REVIEW-FIX-578-R0"
BAD = (([1], "array"), ("abc", "string"), (7, "number"),
       ([], "array"), ("", "string"), (0, "number"), (None, "null"))


def files(root):
    return {p.relative_to(root).as_posix(): ("directory" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest())
            for p in root.rglob("*")}


class ReviewEventReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name) / "work"
        cls.root.mkdir()
        _prepare_review_repository(cls.root)
        (cls.root / "subject.txt").write_text("changed fixture\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(cls.root), "add", "subject.txt"],
                       env=clean_git_env(), check=True)
        loops.start(cls.root, unit_id=TASK, goal="Review file", acceptance="Check behavior",
                    tier="inner", gate="G6")
        (cls.root / "report.md").write_text("Independent review\n**APPROVED**\n", encoding="utf-8")
        result = cls.record(0, scoped=True)
        assert result["wiring"]["decision"] == "exit", result
        result = cls.record(1)
        assert result["wiring"]["decision"] == "recorded", result
        cls.gov = cls.root / ".governance"
        cls.unit = loops._unit(loops._payload(loops.runtime_path(cls.root)), TASK)
        cls.events = ledger.ledger_paths(cls.gov)[1]
        cls.clean = cls.events.read_bytes()
        cls.backup = Path(temp.name) / "pristine"
        shutil.copytree(cls.gov, cls.backup)

    @classmethod
    def record(cls, rnd, *, scoped=False, force=False):
        return review_record.write_review_record(
            root=cls.root, task_id=TASK, round_n=rnd, reviewer="Code Reviewer",
            result="APPROVED", report_path="report.md", bind_files=["subject.txt"],
            force=force, record_only=not scoped,
            **({"unit_id": TASK, "gate_id": "G6"} if scoped else {}),
        )

    def reset(self):
        shutil.rmtree(self.gov)
        shutil.copytree(self.backup, self.gov)

    def damage(self, value, *, bad_tail_hash=False):
        self.reset()
        last = json.loads(self.clean.splitlines()[-1])
        def following(prev, kind, actor, payload, label):
            event = {**prev, "seq": prev["seq"] + 1, "event_id": "event-" + label,
                     "transaction_id": "txn-" + label, "prev_hash": prev["hash"],
                     "kind": kind, "actor": actor, "payload": payload}
            event["hash"] = ledger._event_hash(event)
            return event
        bad = following(last, "review_recorded", "review_record", value, "bad")
        tail = following(bad, "goal_budget_recorded", "migration", {"remaining": 6}, "tail")
        if bad_tail_hash:
            tail["hash"] = "0" * 64
        # Keep a blank physical line: source line and event sequence are distinct.
        self.events.write_bytes(self.clean + b"\n" + (json.dumps(bad) + "\n" + json.dumps(tail) + "\n").encode())
        return bad

    def test_physical_chain_and_typed_payload_diagnostics_are_independent(self):
        for value, kind in BAD:
            with self.subTest(value=value):
                bad = self.damage(value)
                events, integrity = ledger._read_events_raw(self.events)
                self.assertFalse(integrity["ok"])
                self.assertTrue(integrity["hash_chain_ok"])
                self.assertEqual(events[-1]["event_id"], "event-tail")
                self.assertEqual(integrity["last_seq"], events[-1]["seq"])
                issue, = integrity["review_payload_issues"]
                self.assertEqual((str(self.events), bad["seq"] + 1, bad["seq"], "event-bad", "txn-bad", kind),
                                 tuple(issue[k] for k in ("path", "line", "seq", "event_id", "transaction_id", "payload_type")))
                self.assertEqual(integrity["folded_through_seq"], bad["seq"] - 1)
        self.damage(None, bad_tail_hash=True)
        _, integrity = ledger._read_events_raw(self.events)
        self.assertFalse(integrity["hash_chain_ok"])
        self.assertTrue(any("hash mismatch" in problem for problem in integrity["problems"]))
        self.assertTrue(integrity["review_payload_issues"])

    def test_direct_fold_is_explicitly_incomplete_and_never_publishes_a_suffix(self):
        for value, kind in BAD:
            with self.subTest(value=value):
                bad = self.damage(value)
                events = [json.loads(line) for line in self.events.read_bytes().splitlines() if line.strip()]
                state = ledger.fold_state(iter(events))
                self.assertEqual([REVIEW, "REVIEW-FIX-578-R1"], [r["review_id"] for r in state["reviews"]])
                self.assertEqual([], state["goal_budgets"])
                issue = state["incomplete_review"]
                self.assertEqual((bad["seq"] - 1, kind, bad["event_id"], bad["transaction_id"]),
                                 tuple(issue[k] for k in ("folded_through_seq", "payload_type", "event_id", "transaction_id")))

    def test_official_force_refuses_and_preserves_the_entire_governance_directory(self):
        for value, kind in BAD:
            with self.subTest(value=value):
                self.damage(value)
                before = files(self.gov)
                result = self.record(1, force=True)
                self.assertEqual("ledger_refused", result.get("code"), result)
                for detail in ("event-bad", "txn-bad", kind):
                    self.assertIn(detail, result["error"])
                self.assertEqual(before, files(self.gov))

    def _assert_ledger_refusal(self, diagnostic):
        # These consumers expose an error category in text, not a machine code.
        self.assertRegex(diagnostic, r"(?i)\bledger\b")
        self.assertRegex(diagnostic, r"(?i)\b(?:integrity|incomplete)\b")

    def _assert_payload_location(self, diagnostic, bad, kind):
        # The deliberately blank physical line separates the line from seq.
        for expected in (str(self.events), f"line {bad['seq'] + 1}", f"seq {bad['seq']}",
                         bad["event_id"], bad["transaction_id"], kind):
            self.assertIn(expected, diagnostic)

    def _assert_incomplete_published_attempt(self, writer):
        with self.assertRaises(ValueError) as failure:
            verify_attempt(self.root, self.unit, self.unit["gate_history"][-1], 0, ledger=writer)
        self.assertIn(REVIEW, str(failure.exception))
        self._assert_ledger_refusal(str(failure.exception))

        issue, = receipt_issues(self.root)
        self.assertIn(f"{TASK} G6 #0", issue)
        self.assertIn(REVIEW, issue)
        self._assert_ledger_refusal(issue)

    def _assert_materials_invalid(self, assert_source):
        by_ref = loop_materials.lookup(self.root, TASK, ref=REVIEW)
        self.assertEqual("invalid", by_ref["state"])
        self.assertEqual("command_refused", by_ref["code"])
        self.assertFalse(by_ref.get("items"))
        assert_source(by_ref["cause"])

        checked = loop_materials.lookup(self.root, TASK, check=True)
        self.assertEqual("invalid", checked["state"])
        self.assertEqual(1, checked["counts"]["unverifiable"])
        self.assertEqual(TASK, checked["unit"])
        assert_source(checked["next"])

    def _assert_fact_and_commit_refused(self):
        for face, call in (
            ("facts", lambda: review_facts.derive_review_facts(self.root, TASK, [REVIEW])),
            ("commit", lambda: commit_review.check(self.root, TASK)),
        ):
            with self.subTest(face=face):
                with self.assertRaises(ValueError) as failure:
                    call()
                self._assert_ledger_refusal(str(failure.exception))

    def test_review_facts_receipt_and_commit_fail_through_the_integrity_exit(self):
        for value, kind in BAD:
            with self.subTest(value=value):
                bad = self.damage(value)
                before = files(self.root)
                self._assert_fact_and_commit_refused()
                with self.assertRaises(ValueError) as failure:
                    loops._review_receipt(self.root, self.unit, "G6", REVIEW)
                self._assert_payload_location(str(failure.exception), bad, kind)
                self.assertEqual(before, files(self.root))

    def test_published_materials_receipts_and_snapshot_cannot_mask_the_bad_row(self):
        bad = self.damage([])
        _, _, cache = ledger.ledger_paths(self.gov)
        cached = json.loads(cache.read_bytes())
        last_seq = json.loads(self.events.read_bytes().splitlines()[-1])["seq"]
        cached["last_seq"] = last_seq
        cache.write_text(json.dumps(cached), encoding="utf-8")
        before = files(self.root)

        seen = ledger.LedgerWriter(self.gov)
        self._assert_incomplete_published_attempt(seen)
        self._assert_materials_invalid(lambda diagnostic: self._assert_payload_location(diagnostic, bad, "array"))
        status = ledger.status(self.gov)
        self.assertFalse(status["integrity"]["ok"])
        self.assertTrue(status["integrity"]["hash_chain_ok"])
        self.assertEqual(last_seq, status["integrity"]["last_seq"])
        self.assertEqual(last_seq, status["snapshot"]["last_seq"])
        self.assertTrue(status["snapshot"]["stale"])
        with self.assertRaises(ledger.LedgerIntegrityError):
            ledger.build_snapshot(seen.state, seen.events, seen.integrity)
        clean_projection = ledger.fold_state([json.loads(line) for line in self.clean.splitlines()])
        with self.assertRaises(ledger.LedgerIntegrityError):
            ledger.build_snapshot(clean_projection, seen.events, seen.integrity)
        self.assertEqual(before, files(self.root))

    def test_rewritten_event_at_the_same_sequence_refuses_published_readers(self):
        self.reset()
        lines = self.clean.splitlines(keepends=True)
        tail = json.loads(lines[-1])
        self.assertEqual("review_recorded", tail["kind"])
        tail["payload"]["report_path"] = "rewritten-report.md"
        self.assertNotEqual(tail["hash"], ledger._event_hash(tail))
        self.events.write_bytes(b"".join(lines[:-1]) + json.dumps(tail).encode() + b"\n")
        before = files(self.root)

        def assert_hash_failure(text):
            self.assertIn(f"line {len(lines)}", text)
            self.assertRegex(text, r"(?i)\bhash\b.*\b(?:chain|mismatch|rewritten)\b")

        seen = ledger.LedgerWriter(self.gov)
        self.assertFalse(seen.integrity["ok"])
        self.assertFalse(seen.integrity.get("review_payload_issues"))
        self.assertEqual(tail["seq"] - 1, seen.integrity["last_seq"])
        assert_hash_failure(" ".join(seen.integrity["problems"]))
        self._assert_fact_and_commit_refused()
        with self.assertRaises(ValueError) as failure:
            loops._review_receipt(self.root, self.unit, "G6", REVIEW)
        assert_hash_failure(str(failure.exception))
        self._assert_incomplete_published_attempt(seen)
        self._assert_materials_invalid(assert_hash_failure)
        self.assertTrue(ledger.status(self.gov)["snapshot"]["stale"])
        self.assertEqual(before, files(self.root))

    def test_valid_reviews_and_migration_events_keep_their_projection(self):
        self.reset()
        events, integrity = ledger._read_events_raw(self.events)
        self.assertTrue(integrity["ok"])
        self.assertEqual("APPROVED", review_facts.derive_review_facts(self.root, TASK, [REVIEW])["review"]["conclusion"])
        self.assertTrue(commit_review.check(self.root, TASK))
        self.assertEqual([], receipt_issues(self.root))
        self.assertEqual("found", loop_materials.lookup(self.root, TASK, ref=REVIEW)["state"])
        self.assertEqual("ok", loop_materials.lookup(self.root, TASK, check=True)["state"])
        verify_attempt(self.root, self.unit, self.unit["gate_history"][-1], 0,
                       ledger=ledger.LedgerWriter(self.gov))
        extra = [{"kind": "review_recorded", "actor": "migration", "seq": 8,
                  "payload": {"review_id": "historical", "reviewer": "unknown"}},
                 {"kind": "goal_budget_recorded", "seq": 9, "payload": {"remaining": 3}}]
        state = ledger.fold_state(events + extra)
        self.assertNotIn("incomplete_review", state)
        self.assertEqual("historical", state["reviews"][-1]["review_id"])
        self.assertEqual(3, state["goal_budgets"][-1]["remaining"])


class FormalReviewIdentityTests(unittest.TestCase):
    """Use the real writer and Git staging area to exercise formal attribution."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gov = self.root / ".governance"
        self.evidence = self.gov / "evidence-log.md"
        self.git("init", "-q")
        self.git("config", "user.email", "dev@example.org")
        self.git("config", "user.name", "Developer")
        self.git("config", "core.hooksPath", "disabled")
        self.subject = self.root / "subject.txt"
        self.subject.write_text("original\n", encoding="utf-8")
        self.git("add", "subject.txt")
        self.git("commit", "-qm", "baseline")
        self.subject.write_text("reviewed product bytes\n", encoding="utf-8")
        self.git("add", "subject.txt")
        for task in ("FIX-578", "FIX-578-R0"):
            loops.start(self.root, unit_id=task, goal="Review subject",
                        acceptance="Subject verification is recorded", tier="inner", gate="G6")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, env=clean_git_env(),
                              capture_output=True, check=True, text=True).stdout.strip()

    def sign(self, task, round_n, reviewer, *, report="review[R2;notes].md",
             result="APPROVED", **options):
        text = f"Independent report\n**{result}**\n"
        if result == "APPROVED_WITH_NOTES":
            text += "\nunresolved_blockers=0\n"
        (self.root / report).write_text(text, encoding="utf-8")
        record_only = "gate_id" not in options
        return review_record.write_review_record(
            root=self.root, task_id=task, round_n=round_n, reviewer=reviewer, result=result,
            report_path=report, bind_files=["subject.txt"], record_only=record_only, **options)

    def registered(self, *args, **kwargs):
        recorded = self.sign(*args, **kwargs)
        self.assertNotIn("error", recorded, recorded)
        return recorded

    def facts(self, task, review_id):
        return review_facts.derive_review_facts(self.root, task, [review_id])["review"]

    def test_printed_collision_each_identity_can_be_the_only_physical_record(self):
        first = self.registered("FIX-578", 0, "First Reviewer")
        second = self.registered("FIX-578", 0, "R1")
        self.assertEqual(second["review_id"], "REVIEW-FIX-578-R0-R1")
        self.assertEqual(Path(second["review_file"]).name, "review-FIX-578-R0-r1.md")
        self.assertEqual(self.facts("FIX-578", second["review_id"])["reviewer"], "R1")
        self.assertEqual(self.facts("FIX-578", first["review_id"])["reviewer"], "First Reviewer")

    def test_embedded_round_task_is_a_canonical_record(self):
        recorded = self.registered("FIX-578-R0", 1, "First Reviewer")
        self.assertEqual(recorded["review_id"], "REVIEW-FIX-578-R0-R1")
        self.assertEqual(self.facts("FIX-578-R0", recorded["review_id"])["reviewer"], "First Reviewer")

    def register_colliding_pair(self):
        self.registered("FIX-578", 0, "First Reviewer")
        left = self.registered("FIX-578", 0, "R1", report="first;[r].md")
        path = Path(left["review_file"])
        counterpart = path.with_name("review-FIX-578-R0-R1.md")
        case_alias = counterpart.exists() and counterpart.samefile(path)
        if case_alias:
            path.rename(self.root / "held-original.md")
        right = self.registered("FIX-578-R0", 1, "First Reviewer", report="second;[r].md")
        self.assertEqual(left["review_id"], right["review_id"])
        return left, right, case_alias

    def test_same_printed_id_can_only_certify_its_physical_owner(self):
        left, right, case_alias = self.register_colliding_pair()
        before = files(self.root)
        if case_alias:
            self.assertTrue(Path(left["review_file"]).samefile(Path(right["review_file"])))
            for record in (left, right):
                with self.assertRaisesRegex(ValueError, "physical"):
                    self.facts(record["task_id"], record["review_id"])
        else:
            self.assertEqual(self.facts("FIX-578", left["review_id"])["reviewer"], "R1")
            self.assertEqual(self.facts("FIX-578-R0", right["review_id"])["reviewer"], "First Reviewer")
        self.assertEqual(before, files(self.root))

    def test_cell_is_exact_for_hot_or_cold_artifact_and_duplicate_is_not_unique(self):
        record = self.registered("FIX-578", 0, "Code Reviewer",
                                 result="APPROVED_WITH_NOTES")
        review_id = record["review_id"]
        source = self.evidence.read_text(encoding="utf-8")
        changed = source.replace("review[R2;notes].md;", "same-topic;[other].md;")
        self.assertNotEqual(source, changed)
        self.evidence.write_text(changed, encoding="utf-8")
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "evidence row.*artifacts"):
            self.facts("FIX-578", review_id)
        self.assertEqual(before, files(self.root))

        archived = self.gov / "archive" / "evidence" / "evidence-review-v0.1.0-0.101.0.md"
        archived.parent.mkdir(parents=True)
        archived.write_text(source, encoding="utf-8")
        self.evidence.write_text("", encoding="utf-8")
        self.assertEqual(self.facts("FIX-578", review_id)["conclusion"], "APPROVED_WITH_NOTES")
        self.evidence.write_text(source, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "evidence row.*multiple"):
            self.facts("FIX-578", review_id)

    def test_two_committed_transactions_cannot_borrow_the_only_formal_row(self):
        from unittest import mock
        target = self.gov / "review-FIX-578-R0.md"
        write_text = Path.write_text

        def fail_once(path, *args, **kwargs):
            if path == target:
                raise OSError("temporary failure writing the actual review file")
            return write_text(path, *args, **kwargs)

        with mock.patch.object(Path, "write_text", fail_once):
            failed = self.sign("FIX-578", 0, "Code Reviewer")
        self.assertEqual(failed["code"], "review_file_unwritable")
        retried = self.registered("FIX-578", 0, "Code Reviewer")
        self.assertNotEqual(failed["ledger"]["transaction_id"], retried["ledger"]["transaction_id"])
        self.assertEqual(self.evidence.read_text(encoding="utf-8").count(retried["review_id"]), 1)
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "multiple.*transactions"):
            self.facts("FIX-578", retried["review_id"])
        self.assertEqual(before, files(self.root))

    def test_receipt_checks_gate_and_observation_without_changing_gate_behavior(self):
        independent = self.registered("FIX-578-R0", 0, "R1", unit_id="FIX-578-R0")
        native = self.registered("FIX-578", 0, "Code Reviewer", unit_id="FIX-578",
                                 gate_id="G6", require_loop=True, report="gated.md")
        self.assertTrue(native["wiring"]["wired"])
        unit = loops._unit(loops._payload(loops.runtime_path(self.root)), "FIX-578")
        self.assertEqual(unit["gate_state"]["status"], "passed")
        self.assertEqual(self.facts("FIX-578", native["review_id"])["conclusion"], "APPROVED")
        self.assertEqual(self.facts("FIX-578-R0", independent["review_id"])["conclusion"], "APPROVED")
        record = Path(native["review_file"])
        old = record.read_text(encoding="utf-8")
        forged = old.replace("- attempt: 0", "- attempt: 9")
        self.assertNotEqual(old, forged)
        record.write_text(forged, encoding="utf-8")
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "attempt gate binding"):
            self.facts("FIX-578", native["review_id"])
        self.assertEqual(before, files(self.root))

    def test_attested_force_history_selects_current_row_without_rewriting_originals(self):
        first = self.registered("FIX-578", 0, "First Reviewer", report="base-claim.md",
                                result="NEEDS_CHANGE")
        old_event = first["ledger"]["transaction_id"]
        second = self.registered("FIX-578", 0, "First Reviewer", report="approved-claim.md",
                                 force=True)
        before = files(self.root)
        self.assertEqual(self.facts("FIX-578", first["review_id"])["conclusion"], "APPROVED")
        raw_review_events, integrity = ledger._read_events_raw(ledger.ledger_paths(self.gov)[1])
        self.assertTrue(integrity["ok"])
        self.assertIn(old_event, {event["transaction_id"] for event in raw_review_events})
        state = ledger.fold_state(raw_review_events)
        self.assertIn("RECHECK-FIX-578-R1-FIRST-REVIEWER",
                      [item["obligation_id"] for item in state["open_recheck_obligations"]])
        self.assertTrue(Path(second["previous_record_backup"]).is_file())
        self.assertEqual(before, files(self.root))

        third = self.registered("FIX-578", 0, "First Reviewer", report="return-claim.md",
                                result="NEEDS_CHANGE", force=True)
        self.assertEqual(self.facts("FIX-578", first["review_id"])["conclusion"], "NEEDS_CHANGE")
        self.assertTrue(Path(third["previous_record_backup"]).is_file())

    def test_original_reviewers_with_the_same_slug_never_share_attribution(self):
        self.registered("FIX-578", 0, "First Reviewer")
        earlier = self.registered("FIX-578", 0, "Code Reviewer", report="code.md")
        later = self.registered("FIX-578", 0, "Code-Reviewer", report="code-dash.md", force=True)
        self.assertEqual(earlier["review_id"], later["review_id"])
        self.assertEqual(earlier["review_file"], later["review_file"])
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "ambiguous formal identities"):
            self.facts("FIX-578", earlier["review_id"])
        self.assertEqual(before, files(self.root))

    def test_archive_handoff_rechecks_the_same_signature_in_a_stable_view(self):
        from unittest.mock import patch
        import archive_migration_engine as migration
        import review_identity as identity

        for round_n, order in enumerate(("old hot and new cold", "old list and new hot")):
            with self.subTest(order=order):
                recorded = self.registered("FIX-578", round_n, "First Reviewer")
                ref = recorded["review_id"]
                hot = self.evidence.read_text(encoding="utf8")
                row = next(line for line in hot.splitlines(keepends=True) if line.startswith(f"| {ref} |"))
                after = hot.replace(row, "")
                cold = self.gov / "archive/evidence" / f"evidence-review-{round_n}.md"
                journal = self.gov / f"test-migration-{round_n}.json"
                doc = {"input_digest": migration._sha256_text(hot), "commit": {
                    "archive_digest": migration._sha256_text(row),
                    "hot_after_digest": migration._sha256_text(after),
                }}

                def apply(write=migration._atomic_write_text):
                    migration._evidence_apply_commit(
                        doc, journal_path=journal, elog=self.evidence, archive_path=cold,
                        archive_text=row, new_hot_text=after, hot_done=False,
                        host={"_atomic_write_text": write, "_migration_write_journal": migration._migration_write_journal})

                if order == "old hot and new cold":
                    # Resume the real crash boundary after publishing the volume.
                    def pause_at_volume(path, text):
                        migration._atomic_write_text(path, text)
                        if path == cold:
                            raise InterruptedError("volume published")

                    with self.assertRaises(InterruptedError):
                        apply(pause_at_volume)
                    original = identity.read_original

                    def read_then_finish(root, name):
                        result = original(root, name)
                        if name == ".governance/evidence-log.md" and not journal.exists():
                            apply()
                        return result

                    intercept = patch.object(identity, "read_original", side_effect=read_then_finish)
                else:
                    original = identity.evidence_archive_files

                    def list_then_finish(directory):
                        listed = original(directory)
                        if not journal.exists():
                            apply()
                        return listed

                    intercept = patch.object(identity, "evidence_archive_files", side_effect=list_then_finish)

                with intercept:
                    self.assertEqual("APPROVED", self.facts("FIX-578", ref)["conclusion"])
                self.assertEqual("finalized", json.loads(journal.read_bytes())["phase"])
                self.assertEqual(row, cold.read_text(encoding="utf8"))
                self.assertEqual(after, self.evidence.read_text(encoding="utf8"))

    def test_unreadable_cold_volume_identifies_the_source_and_decoding_error(self):
        ref = self.registered("FIX-578", 0, "Code Reviewer")["review_id"]
        archive = self.gov / "archive" / "evidence"
        archive.mkdir(parents=True, exist_ok=True)
        volumes = [archive / name for name in ("evidence-legacy-alpha.md", "evidence-recent-beta.md")]
        valid = b"# Evidence archive\n"
        bad = bytes.fromhex("ff fe af")
        for volume in volumes:
            volume.write_bytes(valid)
        with self.assertRaises(UnicodeDecodeError) as original:
            bad.decode("utf-8-sig")
        for volume in volumes:
            with self.subTest(volume=volume.name):
                volume.write_bytes(bad)
                with self.assertRaises(ValueError) as refusal:
                    self.facts("FIX-578", ref)
                volume.write_bytes(valid)
                self.assertIn(volume.relative_to(self.root).as_posix(), str(refusal.exception))
                self.assertIn(str(original.exception), str(refusal.exception))

    def test_pre_native_file_bindings_preserve_the_historical_g11_display_label(self):
        from datetime import date
        from unittest.mock import patch

        class HistoricalDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 11, 19)

        def early_record(task):
            with patch.object(ledger, "_now_iso", return_value="2026-11-19T06:13:45+00:00"), \
                    patch.object(review_record, "date", HistoricalDate):
                return self.registered(task, 0, "Code Reviewer", report=f"{task}.md")

        def historical_gate(ref, gate):
            lines = self.evidence.read_text(encoding="utf-8").splitlines(keepends=True)
            for index, line in enumerate(lines):
                if line.startswith(f"| {ref} |"):
                    cells = line.split("|")
                    cells[9] = f" {gate} "
                    lines[index] = "|".join(cells)
            self.evidence.write_text("".join(lines), encoding="utf-8")

        first = early_record("FIX-700")
        ref = first["review_id"]
        self.assertEqual(self.facts("FIX-700", ref)["conclusion"], "APPROVED")
        historical_gate(ref, "G11")
        self.assertEqual(self.facts("FIX-700", ref)["conclusion"], "APPROVED")
        historical_gate(ref, "G6")
        with self.assertRaisesRegex(ValueError, "evidence row"):
            self.facts("FIX-700", ref)
        historical_gate(ref, "G11")
        original = self.evidence.read_bytes()
        self.evidence.write_bytes(original.replace(b"FIX-700.md;", b"another.md;"))
        with self.assertRaisesRegex(ValueError, "evidence row"):
            self.facts("FIX-700", ref)
        self.evidence.write_bytes(original)
        # Native observation changes the producer generation even if the clock moves back.
        self.registered("FIX-578", 0, "Code Reviewer", unit_id="FIX-578", gate_id="G6", require_loop=True)
        later = early_record("FIX-701")
        historical_gate(later["review_id"], "G11")
        with self.assertRaisesRegex(ValueError, "evidence row"):
            self.facts("FIX-701", later["review_id"])

    def test_current_unobserved_record_only_cannot_take_the_old_g11_label(self):
        record = self.registered("FIX-700", 0, "Code Reviewer")
        ref = record["review_id"]
        self.assertEqual(self.facts("FIX-700", ref)["conclusion"], "APPROVED")
        source = self.evidence.read_text(encoding="utf-8")
        changed = source.replace("| — | APPROVED |", "| G11 | APPROVED |")
        self.assertNotEqual(source, changed)
        self.evidence.write_text(changed, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "evidence row") as failure:
            self.facts("FIX-700", ref)
        message = str(failure.exception)
        line = next(n for n, row in enumerate(changed.splitlines(), 1) if row.startswith(f"| {ref} |"))
        for detail in (f".governance/evidence-log.md:{line}", "G11", record["ledger"]["transaction_id"],
                       "writer version", "--unit", "--gate"):
            self.assertIn(detail, message)

        for original in (source, changed):
            with self.subTest(g11=original == changed):
                wrong_report = original.replace("review[R2;notes].md;", "different-report.md;")
                self.assertNotEqual(original, wrong_report)
                self.evidence.write_text(wrong_report, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "evidence row") as failure:
                    self.facts("FIX-700", ref)
                self.assertNotIn("writer version", str(failure.exception))

    def aggregate_sources(self):
        from unittest.mock import patch
        from checks import review_domain as domain
        source = domain.ReviewSources()
        source.governance_dir = lambda: self.gov
        scoped = patch.object(domain, "_sources", source)
        scoped.start()
        self.addCleanup(scoped.stop)
        return domain

    def test_aggregate_force_uses_only_the_current_signed_generation(self):
        domain = self.aggregate_sources()
        self.registered("FIX-578", 0, "Code Reviewer", report="accepted.md")
        for index, conclusion in enumerate(("NEEDS_CHANGE", "APPROVED", "NEEDS_CHANGE")):
            with self.subTest(conclusion=conclusion, index=index):
                self.registered("FIX-578", 0, "Code Reviewer", report=f"report-{index}.md",
                                result=conclusion, force=True)
                covered, _ = domain._parse_review_coverage_details()
                self.assertEqual(covered["FIX-578"], [REVIEW])
                sequences, _ = domain._collect_live_review_sequences()
                self.assertEqual(sequences["FIX-578"]["rounds"][0]["conclusion"], conclusion)
                provenance = domain.check_review_machine_provenance()
                self.assertFalse(provenance["violations"], provenance)
                self.assertEqual(provenance["stats"]["files_scanned"], 1)
                self.assertEqual(provenance["stats"]["rows_judged"], 1)

    def test_aggregate_uses_the_formal_task_and_separate_reviewers_and_events(self):
        domain = self.aggregate_sources()
        first = self.registered("FIX-578-R0", 1, "Code Reviewer")
        second = self.registered("FIX-578-R0", 1, "Design Reviewer")
        for number in (10, 11):
            with self.evidence.open("a", encoding="utf-8") as stream:
                # FIX-666 (REL-113 B4 R1): LIVE evidence-log column order is
                # the writer's governance_store._evidence_cells layout —
                # | evd_id | task | evd_type | description | basis |
                #   file_location | author | date | gate | conclusion |
                # The pre-fix fixture carried the legacy cat|type|desc|file
                # shape (type at parts[4]); the corrected read takes the type
                # from parts[3], so these rows must speak the LIVE order to
                # stay in the historical task lookup (备份中性语义不变).
                stream.write(
                    f"| EVD-{number} | FIX-578-R0 | Code Review | independent "
                    f"| 事实依据：备份中性夹具（FIX-666 LIVE 列序） "
                    f"| source.py | Code Reviewer | 2026-11-30 | G6 | APPROVED |\n")
        covered, _ = domain._parse_review_coverage_details()
        self.assertIn(first["review_id"], covered["FIX-578-R0"])
        self.assertIn(second["review_id"], covered["FIX-578-R0"])
        sequences, _ = domain._collect_live_review_sequences()
        self.assertEqual(set(sequences), {"FIX-578-R0"})
        self.assertEqual(sequences["FIX-578-R0"]["max_round"], 1)
        # Keep both independently authored EVD facts in their historical task lookup.
        self.assertTrue(any("EVD-10" in sources and "EVD-11" in sources for sources in covered.values()))

    def test_missing_formal_file_cannot_be_rescued_by_a_legacy_approval(self):
        domain = self.aggregate_sources()
        record = self.registered("FIX-578", 0, "Code Reviewer")
        Path(record["review_file"]).unlink()
        (self.gov / "review-FIX-578.md").write_text("Code Reviewer FIX-578\n**APPROVED**\n", encoding="utf-8")
        closure = domain.check_review_closure()
        self.assertEqual(closure["verdict"], "FAIL", closure)
        self.assertTrue(any(v["task_id"] == "FIX-578" and "missing" in v["reason"]
                            for v in closure["violations"]), closure)
        provenance = domain.check_review_machine_provenance()
        self.assertTrue(any(v["task_id"] == "FIX-578" for v in provenance["violations"]), provenance)
        covered, ignored = domain._parse_review_coverage_details()
        self.assertNotIn(REVIEW, covered.get("FIX-578", ()))
        self.assertTrue(any("missing" in entry["reason"] for entry in ignored), ignored)

    def test_generated_backup_alone_and_genuine_old_sources(self):
        domain = self.aggregate_sources()
        self.evidence.write_text("", encoding="utf-8")
        name = "review-FIX-578-R0.pre-20261130T100524636075.md"
        (self.gov / name).write_text("Code Reviewer FIX-578\n**APPROVED**\n", encoding="utf-8")
        covered, _ = domain._parse_review_coverage_details()
        self.assertNotIn("FIX-578", covered)
        self.assertEqual(domain.check_review_machine_provenance()["stats"]["files_scanned"], 0)
        old = self.gov / "review-FIX-578-v2.md"
        old.write_text("Code Reviewer FIX-578\n**APPROVED**\n", encoding="utf-8")
        self.assertIn(old.name, domain._parse_review_covered_tasks()["FIX-578"])
        self.assertTrue(domain._collect_live_review_sequences()[0]["FIX-578"]["has_unknown_legacy"])

    def test_degraded_count_retains_distinct_evidence_events(self):
        from checks.review_domain import _count_degraded_reviews_for_task
        row = "| REVIEW-FIX-578-R0 | FIX-578 | code | Code Review | review | file | degraded | date | [degraded] |"
        event = row.replace(REVIEW, "EVD-519")
        self.assertEqual(_count_degraded_reviews_for_task("FIX-578", "\n".join((row, row, row))), 1)
        self.assertEqual(_count_degraded_reviews_for_task("FIX-578", "\n".join((row, event, event.replace("519", "520")))), 3)

    def test_cold_missing_file_is_visible_and_never_signs_a_current_task(self):
        domain = self.aggregate_sources()
        from tests.test_rel108_s22_reviewer_identity import _plan
        record = self.registered("FIX-578", 0, "Code Reviewer")
        archive = self.gov / "archive/evidence/evidence-review-v0.1.0-0.101.0.md"
        archive.parent.mkdir(parents=True)
        archive.write_bytes(self.evidence.read_bytes())
        self.evidence.write_bytes(b"")
        Path(record["review_file"]).unlink()
        for state, expected in (("✅ 已完成", "WARN"), ("⏳ 进行中", "FAIL")):
            with self.subTest(state=state):
                (self.gov / "plan-tracker.md").write_text(_plan([
                    f"| **P1** | FIX-578 | demo | — | next | tests | {state} |",
                ]), encoding="utf-8")
                for check in (domain.check_review_closure, domain.check_review_machine_provenance):
                    result = check()
                    self.assertEqual(result["verdict"], expected, result)
                    findings = result["warnings"] if expected == "WARN" else result["violations"]
                    self.assertTrue(any(archive.name in item["reason"] for item in findings), findings)
                self.assertNotIn("FIX-578", domain._parse_review_covered_tasks())
