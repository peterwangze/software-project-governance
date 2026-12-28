"""Native work units through the same entry points used by a host project."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))
import loop_workflow
from review_record import write_review_record


class _MonotonicClock:
    """A controllable clock for the acceptance-command timeout tests.

    FIX-708 R9T: rather than assuming "the first monotonic read is the
    start", the test advances the clock explicitly inside the
    ``subprocess.run`` stand-in. The elapsed time is then exactly what the
    stand-in consumed and does not depend on a read order.
    """

    def __init__(self, start=100.0):
        self.now = start

    def advance(self, seconds):
        self.now += seconds

    def monotonic(self):
        return self.now


class NativeWorkflowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rnd = 0

    def cli(self, *args, ok=True):
        proc = subprocess.run([sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                               "--project-root", str(self.root), *args], cwd=self.root,
                              capture_output=True, encoding="utf-8")
        self.assertEqual(ok, proc.returncode == 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def start(self, uid, tier, **extra):
        return loop_workflow.start(self.root, unit_id=uid, tier=tier, goal="Deliver " + uid,
                                   acceptance="The specified behavior is observed", gate=None, **extra)

    def review(self, uid, result, *, gate=None):
        report = self.root / f"observation-{self.rnd}.md"
        current = self.state(uid)
        version = current.get("release_version") or ""
        reviewer = current.get("release_reviewer") if version and current["gate_state"]["gate_id"] == "G9" else "independent-reviewer"
        report.write_text(f"Candidate {version}. Inspected the declared artifact against its acceptance criteria.\n"
                          f"**审查结论**: **{result}**\n", encoding="utf-8")
        record = write_review_record(task_id=uid, round_n=self.rnd, result=result,
                                     report_path=report.name, reviewer=reviewer,
                                     gate_id=gate, root=self.root, require_loop=True)
        self.rnd += 1
        return record

    def state(self, uid):
        return loop_workflow._unit(loop_workflow._payload(loop_workflow.runtime_path(self.root)), uid)

    def test_start_replay_explains_existing_contract_without_writing(self):
        args = ("loop", "start", "--unit", "sample", "--tier", "inner",
                "--goal", "Repair output", "--acceptance", "Expected output observed")
        opened = self.cli(*args)
        self.assertNotIn("note", opened)

        def snapshot():
            return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                    for p in self.root.rglob("*")}

        before = snapshot()
        replay = self.cli(*args)
        self.assertEqual(before, snapshot())
        self.assertEqual(replay.get("note"), "unit_already_exists")
        self.assertIn("loop status --unit sample --json", replay["remedy"])
        self.assertIn("loop revise", replay["remedy"])
        self.assertEqual({k: v for k, v in replay.items() if k not in ("note", "remedy")}, opened)
        for flag in ("--goal", "--acceptance"):
            changed = list(args)
            changed[changed.index(flag) + 1] = "Changed contract"
            refusal = self.cli(*changed, ok=False)
            self.assertEqual(refusal["code"], "unit_already_exists")
            self.assertEqual(refusal["details"]["cause_key"], "different_contract")
            self.assertIn("loop revise", refusal["remedy"])
            self.assertEqual(before, snapshot())

    def test_start_records_the_designated_authority(self):
        unit = self.start("authored", "inner", authority="Alice")
        self.assertEqual(unit["root_contract"]["authority"], "Alice")

    def test_formal_start_options_accepts_the_authority_field(self):
        options = loop_workflow._formal_start_options(
            "FIX-912", dict(unit_id="FIX-912", goal="g", acceptance="a",
                            tier="inner", authority="Alice"))
        self.assertEqual(options["authority"], "Alice")
        legacy = loop_workflow._formal_start_options(
            "FIX-913", dict(unit_id="FIX-913", goal="g", acceptance="a", tier="inner"))
        self.assertNotIn("authority", legacy)
        with self.assertRaisesRegex(ValueError, "invalid original intake declaration"):
            loop_workflow._formal_start_options(
                "FIX-914", dict(unit_id="FIX-914", goal="g", acceptance="a",
                                tier="inner", authority=7))

    def test_legacy_root_contract_replays_with_the_unspecified_authority(self):
        args = ("loop", "start", "--unit", "legacy", "--tier", "inner",
                "--goal", "Repair output", "--acceptance", "Expected output observed")
        self.cli(*args)
        runtime = loop_workflow.runtime_path(self.root)
        state = json.loads(runtime.read_bytes())
        state["flow_units"][0]["root_contract"].pop("authority", None)  # pre-FIX-679 shape
        runtime.write_bytes(json.dumps(state, ensure_ascii=False).encode("utf-8"))
        before = runtime.read_bytes()
        replayed = loop_workflow.start(self.root, unit_id="legacy", tier="inner",
                                       goal="Repair output",
                                       acceptance="Expected output observed")
        self.assertEqual(replayed["flow_unit_id"], "legacy")
        self.assertEqual(runtime.read_bytes(), before)  # read-only normalization, no rewrite

    def test_existing_contract_remedy_offers_the_unspecified_authority_exit(self):
        args = ("loop", "start", "--unit", "sample", "--tier", "inner",
                "--goal", "Repair output", "--acceptance", "Expected output observed")
        self.cli(*args)
        changed = list(args)
        changed[-1] = "Changed contract"
        refusal = self.cli(*changed, ok=False)
        self.assertIn("re-intake with a designated authority", refusal["remedy"])
        self.assertIn("--authority <person>", refusal["remedy"])
        self.assertIn("loop revise --unit sample --evidence", refusal["remedy"])
        for phrase in ("技术联动", "下一次状态迁移", "决定记录本身即为留痕",
                       "governance_id:", "core/lifecycle.md:45"):
            self.assertIn(phrase, refusal["remedy"])
        # The recorded pre-fix shape (no authority key) reads the same way.
        runtime = loop_workflow.runtime_path(self.root)
        state = json.loads(runtime.read_bytes())
        state["flow_units"][0]["root_contract"].pop("authority", None)
        runtime.write_bytes(json.dumps(state, ensure_ascii=False).encode("utf-8"))
        refusal = self.cli(*changed, ok=False)
        self.assertIn("--authority <person>", refusal["remedy"])
        self.assertIn("loop revise --unit sample --evidence", refusal["remedy"])

    def test_help_texts_document_the_technical_linkage_exit(self):
        for command in (("loop", "start"), ("loop", "revise")):
            with self.subTest(command=command):
                proc = subprocess.run(
                    [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                     *command, "--help"],
                    capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual(0, proc.returncode, proc.stderr)
                squashed = "".join(proc.stdout.split())
                for phrase in ("技术联动", "独立复核", "governance_id:",
                               "下一次状态迁移", "core/lifecycle.md:45"):
                    self.assertIn("".join(phrase.split()), squashed)

    def test_blank_authority_on_a_child_is_unspecified(self):
        self.start("parent", "middle")
        opened = self.cli("loop", "start", "--unit", "child", "--parent", "parent",
                          "--criterion", "acceptance", "--goal", "Child goal",
                          "--acceptance", "Child acceptance observed", "--tier", "inner",
                          "--authority", "")
        self.assertEqual(opened["flow_unit_id"], "child")
        self.assertNotIn("root_contract", opened)

    def test_blank_and_padded_authorities_are_normalized_at_intake(self):
        self.assertEqual(self.start("blank", "inner", authority="")["root_contract"]["authority"],
                         "未指定")
        self.assertEqual(self.start("padded", "inner", authority=" Alice ")["root_contract"]["authority"],
                         "Alice")
        self.assertEqual(self.start("marker", "inner", authority=" 未指定 ")["root_contract"]["authority"],
                         "未指定")

    def test_blank_authority_replays_a_unit_without_a_root_contract(self):
        args = ("loop", "start", "--unit", "heritage", "--tier", "inner",
                "--goal", "Repair output", "--acceptance", "Expected output observed")
        self.cli(*args)
        runtime = loop_workflow.runtime_path(self.root)
        state = json.loads(runtime.read_bytes())
        state["flow_units"][0].pop("root_contract", None)  # pre-root-contract shape
        runtime.write_bytes(json.dumps(state, ensure_ascii=False).encode("utf-8"))
        before = runtime.read_bytes()
        replayed = loop_workflow.start(self.root, unit_id="heritage", tier="inner",
                                       goal="Repair output", acceptance="Expected output observed",
                                       authority="")
        self.assertEqual(replayed["flow_unit_id"], "heritage")
        self.assertNotIn("root_contract", replayed)
        self.assertEqual(runtime.read_bytes(), before)

    def test_nested_start_remedies_identify_the_owner_of_the_original_criteria(self):
        import re

        root_id = "spec"
        original = "Original behavior can be observed"
        self.cli("loop", "start", "--unit", root_id, "--tier", "middle", "--goal", "Validate behavior",
                 "--acceptance", original)
        parent = root_id
        for child in ("implementation", "verification"):
            args = ("loop", "start", "--unit", child, "--tier", "inner", "--parent", parent,
                    "--criterion", "acceptance", "--goal", "Verify local scope", "--acceptance", original)
            self.cli(*args)
            for response in (self.cli(*args), self.cli(*args[:-1], "A different local target", ok=False)):
                command = re.search(r"loop revise --unit ([\w.-]+)", response["remedy"])
                self.assertIsNotNone(command)
                self.assertEqual(command.group(1), root_id)
            parent = child

        evidence = {"id": "sample", "kind": "counterevidence", "unit": command.group(1),
                    "base_revision": 0, "actor": "QA", "reason": "A second run disagreed",
                    "criteria": {"acceptance": original}}
        (self.root / "observation.json").write_text(json.dumps(evidence), encoding="utf-8")
        result = self.cli("loop", "revise", "--unit", evidence["unit"], "--evidence", "observation.json")
        self.assertEqual((result["unit"], result["kind"]), (root_id, "counterevidence"))

    def test_gate_distinguishes_wrong_receipt_from_a_stale_attempt(self):
        self.start("build", "middle")
        self.start("leaf", "inner", parent="build")
        from unittest.mock import patch
        # A real, durable registration can be awaiting its first gate application.
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("gate unavailable")):
            pending = self.review("build", "APPROVED", gate="G5")
        self.assertEqual(pending["code"], "loop_gate_pending")
        review = pending["review_id"]

        def gate(gate_id):
            return self.cli("loop", "gate", "--unit", "build", "--gate", gate_id,
                            "--review", review, ok=False)

        mismatch = gate("G6")
        self.assertEqual((mismatch["code"], mismatch["details"].get("cause_key")),
                         ("loop_binding", "review_receipt_mismatch"))
        self.assertIn("loop status", mismatch["remedy"])
        self.assertTrue(self.review("build", "APPROVED", gate="G5")["wiring"]["wired"])
        waiting = self.review("build", "APPROVED", gate="G7")
        self.assertEqual(waiting["code"], "loop_gate_pending")
        self.assertIn("leaf", waiting["error"])
        self.assertNotIn("review_id", waiting)
        stale = gate("G5")
        self.assertEqual((stale["code"], stale["details"].get("cause_key")),
                         ("loop_gate_pending", "gate_iteration_mismatch"))
        self.assertIn("loop status", stale["remedy"])

    def test_start_and_gate_help_explain_the_public_arguments(self):
        def help_text(action):
            return subprocess.check_output(
                [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                 "--project-root", str(self.root), "loop", action, "--help"],
                cwd=self.root, encoding="utf-8")
        start_help = help_text("start")
        for option in ("unit", "tier", "parent", "task", "depends-on"):
            with self.subTest(option=option):
                self.assertRegex(start_help, rf"(?m)^  --{option} [^\r\n]+?\s{{2,}}[A-Za-z]")
        gate_help = " ".join(help_text("gate").lower().split())
        self.assertIn("receipt id", gate_help)
        self.assertIn("once", gate_help)
        self.assertIn("--round", gate_help)
        self.assertIn("rework", gate_help)
    def test_missing_native_ticket_requires_its_complete_original_intake(self):
        task = "FIX-981"
        triage = ("change-triage", "--task", task, "--priority", "P1", "--files", "item.py",
                  "--title", "Formal beta", "--acceptance", "Reviewed beta", "--demand-source", "active-defect")
        direct = ("loop", "start", "--unit", task, "--tier", "inner", "--goal", "Formal beta",
                  "--acceptance", "Reviewed beta")
        self.cli(*triage)
        gov = self.root / ".governance"
        record, hot = gov / "change-triage/FIX-981.json", gov / "evidence-log.md"
        storage, events = gov / "flow-unit-runtime.json", gov / "loop-event-log.jsonl"
        original_record, original_hot = record.read_bytes(), hot.read_bytes()
        storage.unlink()
        events.unlink()

        def snapshot():
            return {p.relative_to(gov): p.read_bytes() if p.is_file() else None for p in gov.rglob("*")}

        for missing in (record, hot):
            saved = missing.read_bytes()
            missing.unlink()
            before = snapshot()
            for command in (direct, triage):
                with self.subTest(missing=missing.name, entry=command[0]):
                    self.cli(*command, ok=False)
                    self.assertEqual(snapshot(), before)
            missing.write_bytes(saved)
        before = snapshot()
        self.cli("loop", "start", "--unit", task, "--tier", "inner", "--goal", "Different",
                 "--acceptance", "Different outcome", ok=False)
        self.assertEqual(snapshot(), before)
        refused = self.cli(*direct, ok=False)
        self.assertIn("original change-triage", refused["cause"])
        self.assertEqual(snapshot(), before)

        other_intake = list(triage)
        other_intake[other_intake.index("--acceptance") + 1] = "Different outcome"
        self.cli(*other_intake, ok=False)
        self.assertEqual(snapshot(), before)

        self.assertTrue(self.cli(*triage)["replayed"])
        self.assertEqual(record.read_bytes(), original_record)
        self.assertEqual(hot.read_bytes(), original_hot)
        units = json.loads(storage.read_bytes())["flow_units"]
        self.assertEqual([(unit["flow_unit_id"], unit["goal"]) for unit in units], [(task, "Formal beta")])
        self.assertEqual([(event["unit_id"], event["event_type"])
                          for event in map(json.loads, events.read_bytes().splitlines())],
                         [(task, "phase_enter")])
        restored = snapshot()
        self.assertTrue(self.cli(*triage)["replayed"])
        self.assertEqual(snapshot(), restored)


    def test_delta_registration_retry_matches_the_original_anchor(self):
        from unittest.mock import patch
        from authority_ledger import LedgerWriter

        task = "FIX-9211"
        self.start(task, "inner")
        (self.root / "report.md").write_text("Review of the specified delta.\n审查结论：APPROVED\n", encoding="utf-8")
        for name in ("old.md", "other.md"):
            (self.root / name).write_text(name, encoding="utf-8")
        args = dict(root=self.root, unit_id=task, gate_id="G6", task_id=task, round_n=0, result="APPROVED",
                    report_path="report.md", reviewer="independent-reviewer", scope="delta")
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("after registration")):
            self.assertEqual(write_review_record(**args, delta_base="old.md")["code"], "loop_gate_pending")
        gov = self.root / ".governance"
        machine = gov / "review-FIX-9211-R0.md"
        receipt = machine.read_bytes()
        hot = (gov / "evidence-log.md").read_bytes()
        event = LedgerWriter(gov).events
        for consumed in (False, True):
            if consumed:
                loop_workflow.gate_review(self.root, task, "G6", "REVIEW-FIX-9211-R0")
            version = self.state(task)["loop_state"]["cas_version"]
            for anchor in ("old.md", "./old.md", None):
                self.assertEqual(write_review_record(**args, delta_base=anchor)["wiring"]["wired"], consumed)
            conflict = write_review_record(**args, delta_base="other.md")
            self.assertEqual(conflict.get("code"), "loop_gate_pending", conflict)
            self.assertIn("delta_base", conflict["error"])
            self.assertEqual(self.state(task)["loop_state"]["cas_version"], version)
            self.assertEqual(LedgerWriter(gov).events, event)
            self.assertEqual(machine.read_bytes(), receipt)
            self.assertEqual((gov / "evidence-log.md").read_bytes(), hot)

    def test_full_default_tier_admits_review_and_discloses_the_default_line(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): at the default WIP line the
        # review is admitted with a disclosure instead of refused. A project
        # override still denies (test_fix708_r7_wip_default_line covers that
        # contrast at the admission layer).
        from authority_ledger import LedgerWriter

        for i in range(5):
            unit = f"working-{i}"
            self.start(unit, "inner")
            loop_workflow.step(self.root, unit, "act")
        self.start("waiting", "inner")
        recorded = self.review("waiting", "APPROVED")
        self.assertNotIn("error", recorded)
        self.assertGreaterEqual(self.state("waiting")["loop_state"]["cas_version"], 1)
        gov = self.root / ".governance"
        self.assertTrue(list(gov.glob("review-*.md")))
        self.assertTrue(LedgerWriter(gov).state["reviews"])
        self.assertTrue((gov / "evidence-log.md").exists())
        events = [json.loads(row) for row in (gov / "loop-event-log.jsonl").read_bytes().splitlines()]
        admitted = [e for e in events if e["unit_id"] == "waiting" and e["event_type"] == "wip_admit"]
        self.assertEqual(len(admitted), 1)
        self.assertIs(admitted[0]["payload"]["over_default_budget"], True)
        self.assertIn("默认线只披露", admitted[0]["reason"])

    def test_interrupted_registration_reuses_only_the_original_transaction(self):
        from unittest.mock import patch
        from authority_ledger import LedgerWriter

        task = "FIX-9202"
        self.start(task, "inner")
        gov = self.root / ".governance"
        rid = "REVIEW-FIX-9202-R0"
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("interrupt after row")):
            self.assertEqual(self.review(task, "NEEDS_CHANGE")["code"], "loop_gate_pending")
        machine = gov / "review-FIX-9202-R0.md"
        rows = gov / "evidence-log.md"
        receipt, formal = machine.read_bytes(), rows.read_bytes()
        events = gov / "authority-ledger/events.jsonl"
        original = events.read_bytes()
        machine.unlink()
        rows.write_bytes(b"")
        for with_machine in (False, True):
            if with_machine:
                machine.write_bytes(receipt)
            self.rnd = 0
            refused = self.review(task, "NEEDS_CHANGE")
            self.assertEqual(refused["code"], "loop_gate_pending")
            self.assertIn(rid, refused["error"])
            self.assertIn("formal evidence", refused["error"])
            if not with_machine:
                self.assertIn("machine receipt", refused["error"])
            with self.assertRaisesRegex(ValueError, "formal evidence"):
                loop_workflow.gate_review(self.root, task, "G6", rid)
            self.assertEqual(original, events.read_bytes())
            self.assertEqual([], self.state(task).get("gate_history", []))
        rows.write_bytes(formal)
        self.rnd = 0
        self.assertFalse(self.review(task, "NEEDS_CHANGE")["wiring"]["wired"])
        loop_workflow.gate_review(self.root, task, "G6", rid)
        version = self.state(task)["loop_state"]["cas_version"]
        self.assertTrue(loop_workflow.gate_review(self.root, task, "G6", rid)["replayed"])
        self.assertEqual(version, self.state(task)["loop_state"]["cas_version"])
        self.assertEqual(1, len(self.state(task)["gate_history"]))
        self.assertEqual(original, events.read_bytes())
        self.assertEqual(1, len(LedgerWriter(gov).state["open_recheck_obligations"]))

    def test_status_reports_candidate_capacity_and_preserves_active_loops(self):
        from governance_readers import loop_state
        for uid in ("grand", "parent", "sibling", "zebra", "alpha"):
            parent = {"parent": "grand", "sibling": "parent"}.get(uid)
            self.start(uid, "inner", parent=parent)
        self.assertEqual(loop_state(self.root)["summary"]["active_loops"], 5)
        def status(uid=None):
            return self.cli("loop", "status", *(("--unit", uid) if uid else ()), "--json")
        five = status()["summary"]["wip_by_tier"]
        self.assertEqual({tier: v["budget"] for tier, v in five.items()},
                         {"setup": 1, "inner": 5, "middle": 2, "outer": 1})
        self.assertTrue(all(row["occupied"] == 0 and row["occupants"] == [] for row in five.values()))
        self.start("root-candidate", "inner")
        self.start("child-candidate", "inner", parent="parent")
        self.start("dependent", "inner", dependencies=["grand"])
        self.assertEqual(status("root-candidate")["wip"]["state"], "waiting_for_first_work")
        for uid in ("grand", "parent", "sibling", "zebra", "alpha"):
            loop_workflow.step(self.root, uid, "act")
        report = status()
        holders = ["alpha", "grand", "parent", "sibling", "zebra"]
        whole = report["summary"]["wip_by_tier"]["inner"]
        self.assertEqual((whole["occupied"], whole["occupants"], whole["available"]), (5, holders, 0))
        root = status("root-candidate")["wip"]
        self.assertEqual((root["state"], root["occupants"], root["available"]), ("budget_full", holders, 0))
        child = status("child-candidate")["wip"]
        self.assertEqual((child["state"], child["occupants"], child["available"]),
                         ("waiting_for_first_work", ["alpha", "sibling", "zebra"], 2))
        self.assertEqual(status("sibling")["wip"]["state"], "occupying")
        dependent = status("dependent")
        self.assertEqual((dependent["wip"]["state"], dependent["waiting_on"]),
                         ("waiting_on_dependencies", ["grand"]))

    def test_status_follows_the_same_verified_successor_as_first_work(self):
        from tests.test_loop_alignment import OutcomeWorkflowTest
        product = OutcomeWorkflowTest()
        product.setUp()
        self.addCleanup(product.doCleanups)
        product.start()
        for key in product.labels:
            product.observation(key, "PASS", "Accepted " + key)
        product.cli("loop", "accept", "--unit", "invoice")
        product.cli("loop", "start", "--unit", "next", "--tier", "middle", "--gate", "G9", "--after", "invoice")
        product.cli("loop", "start", "--unit", "dependent", "--tier", "inner", "--depends-on", "invoice",
                    "--goal", "Deliver report", "--acceptance", "Report checked")
        dependent = product.status("dependent")
        self.assertEqual((dependent["dependencies"], dependent["waiting_on"]), (["invoice"], ["next"]))
        self.assertEqual(dependent["wip"]["state"], "waiting_on_dependencies")
        refused = product.cli("loop", "step", "--unit", "dependent", "--phase", "act", ok=False)
        self.assertIn("next", refused["error"])

        # The successor may consume the earlier signed observation but not a damaged receipt.
        self.assertEqual(product.status("next")["wip"]["state"], "waiting_for_first_work")
        invoice = product.status("invoice")
        observation = product.root / ".governance" / invoice["last_review"]["evidence_ref"]
        observation.write_bytes(observation.read_bytes() + b" ")
        self.assertEqual(product.status("next")["wip"]["state"], "unverified_dependency")

    def test_status_separates_a_signed_product_from_its_reopened_child(self):
        from tests.test_loop_alignment import OutcomeWorkflowTest
        product = OutcomeWorkflowTest()
        product.setUp()
        self.addCleanup(product.doCleanups)
        product.start()
        product.file("component.txt", "rows")
        product.cli("loop", "start", "--unit", "format", "--tier", "inner", "--parent", "invoice",
                    "--criterion", "open", "--candidate", "component.txt", "--goal", "Check format",
                    "--acceptance", "Print rows", "--check-command",
                    json.dumps([sys.executable, "-c", "print('rows')", "component.txt"]), "--expect-output", "rows")
        for key in product.labels:
            product.observation(key, "PASS", "Independent physical inspection " + key)
        product.cli("loop", "verify", "--unit", "format")
        product.cli("loop", "accept", "--unit", "invoice")
        product.cli("loop", "start", "--unit", "dependent", "--tier", "inner", "--depends-on", "invoice",
                    "--goal", "Independent audit", "--acceptance", "Checked")
        invoice = product.status("invoice")
        evidence = product.root / ".governance" / invoice["last_review"]["evidence_ref"]
        signed = evidence.read_bytes()
        product.file("component.txt", "changed after verification")
        product.cli("loop", "recheck", "--unit", "format")

        with self.subTest("the completed product still has its own valid exit"):
            dependent = product.status("dependent")
            self.assertEqual(dependent["dependencies"], ["invoice"])
            self.assertEqual(dependent["waiting_on"], ["format"])
            self.assertEqual(dependent["wip"]["state"], "waiting_on_dependencies")
            refused = product.cli("loop", "step", "--unit", "dependent", "--phase", "act", ok=False)
            self.assertIn("format", refused["error"])
            self.assertEqual(product.status("invoice", ok=False)["runtime_status"], "unverified")

        for path, reason in ((evidence, "observation bytes changed"),
                             (product.root / "product.txt", "artifact SHA-256 mismatch")):
            with self.subTest(reason):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                try:
                    dependent = product.status("dependent")
                    self.assertEqual(dependent["wip"]["state"], "unverified_dependency")
                    self.assertIn("invoice", dependent["wip"]["reason"])
                    self.assertIn(reason, dependent["wip"]["reason"])
                    denied = product.cli("loop", "step", "--unit", "dependent", "--phase", "act", ok=False)
                    self.assertIn(reason, denied["error"])
                finally:
                    path.write_bytes(original)

        product.file("component.txt", "rows")
        product.cli("loop", "verify", "--unit", "format")
        self.assertEqual(product.status("dependent")["waiting_on"], [])
        self.assertEqual(evidence.read_bytes(), signed)
        self.assertEqual(product.status("invoice")["last_review"], invoice["last_review"])
        product.cli("loop", "step", "--unit", "dependent", "--phase", "act")

    def test_status_keeps_historical_recheck_and_blocked_work_distinct(self):
        self._historical_recheck()
        def current(uid):
            return self.cli("loop", "status", "--unit", uid, "--json")
        historical = current("historical")
        self.assertEqual((historical["runtime_status"], historical["wip"]["state"]),
                         ("dormant", "waiting_for_recheck"))
        for i in range(5):
            self.start(f"busy-{i}", "inner")
            loop_workflow.step(self.root, f"busy-{i}", "act")
        full = current("historical")
        self.assertEqual((full["wip"]["state"], full["wip"]["occupies_slot"]), ("budget_full", False))
        self.assertEqual(full["last_review"], historical["last_review"])
        self.assertNotIn("error", self.review("busy-0", "BLOCKED"))
        self.assertEqual(current("busy-0")["wip"]["state"], "blocked")
        released = current("historical")
        self.assertEqual((released["wip"]["state"], released["wip"]["available"]), ("waiting_for_recheck", 1))

        path = loop_workflow.runtime_path(self.root)
        state = json.loads(path.read_bytes())
        loop_workflow._unit(state, "historical")["loop_state"]["active_loop_tier"] = None
        path.write_bytes(loop_workflow.loop_paro_engine._serialize(state))
        unknown = current("historical")
        self.assertEqual(unknown["runtime_status"], "dormant")
        self.assertEqual(unknown["wip"]["state"], "unknown")
        self.assertIsNone(unknown["wip"]["available"])

    def test_status_distinguishes_unknown_occupancy_from_an_empty_project_without_writes(self):
        from governance_readers import loop_state
        self.assertEqual(list(self.root.iterdir()), [])
        fresh = self.cli("loop", "status", "--json")
        self.assertTrue(all(row["available"] == row["budget"] and row["occupied"] == 0
                            for row in fresh["summary"]["wip_by_tier"].values()))
        self.assertEqual(list(self.root.iterdir()), [])
        self.start("known", "inner")
        path = loop_workflow.runtime_path(self.root)
        path.write_bytes(b"{")
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        bad = self.cli("loop", "status", "--json", ok=False)
        self.assertEqual(bad["state"], "invalid")
        self.assertTrue(all(row["occupied"] is None and row["occupants"] is None and row["available"] is None
                            for row in bad["summary"]["wip_by_tier"].values()))
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.assertNotIn("wip_by_tier", loop_state(self.root)["summary"])

    def test_start_registers_at_capacity_and_the_default_line_admits_first_work(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): the sixth unit's first work
        # over the default line is admitted with ``over_default_budget``.
        from checks.flow_unit_runtime_v2 import validate_loop_runtime_v2_with_transitions
        from loop_admission import check_wip_budget
        from loop_event_log import read_events
        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        holders = [f"holder-{i}" for i in range(5)]
        for uid in holders:
            unit = self.start(uid, "inner")
            self.assertEqual((unit["runtime_status"], unit["loop_state"]["cas_version"]), ("active", 0))
        self.assertEqual(check_wip_budget("inner", runtime_file=runtime).active_count, 0)
        self.start("idle-peer", "inner")
        self.assertNotIn("error", self.review("idle-peer", "APPROVED"))
        self.assertEqual(self.state("idle-peer")["runtime_status"], "completed")
        self.assertEqual(check_wip_budget("inner", runtime_file=runtime).active_count, 0)
        for uid in holders:
            loop_workflow.step(self.root, uid, "act")
        self.assertEqual(check_wip_budget("inner", runtime_file=runtime).occupants, holders)
        history = read_events(log_path=log)
        command = ("loop", "start", "--unit", "sixth", "--goal", "Deliver sixth",
                   "--acceptance", "The specified behavior is observed", "--tier", "inner",
                   "--depends-on", "idle-peer")
        fresh = self.cli(*command)
        self.assertEqual(fresh["runtime_status"], "active")
        self.assertEqual((fresh["loop_state"]["agent_phase"], fresh["loop_state"]["cas_version"]), ("plan", 0))
        after = read_events(log_path=log)
        self.assertEqual(after[:-1], history)
        self.assertEqual((after[-1]["unit_id"], after[-1]["event_type"], after[-1]["cas_version"]),
                         ("sixth", "phase_enter", 0))
        original, journal = runtime.read_bytes(), log.read_bytes()
        replay = self.cli(*command)
        self.assertEqual(replay["note"], "unit_already_exists")
        self.assertIn("loop status --unit sixth --json", replay["remedy"])
        self.assertEqual({k: v for k, v in replay.items() if k not in ("note", "remedy")}, fresh)
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), (original, journal))
        admitted = self.cli("loop", "step", "--unit", "sixth", "--phase", "act")
        self.assertEqual(admitted["loop_state"]["cas_version"], 1)
        events = read_events(log_path=log)
        self.assertEqual([e["event_type"] for e in events if e["unit_id"] == "sixth"],
                         ["phase_enter", "wip_admit", "phase_transition"])
        disclosure = next(e for e in events if e["unit_id"] == "sixth" and e["event_type"] == "wip_admit")
        self.assertIs(disclosure["payload"]["over_default_budget"], True)
        self.assertIn("默认线只披露", disclosure["reason"])
        self.assertNotIn("error", self.review(holders[0], "APPROVED"))
        self.assertEqual(self.cli("loop", "step", "--unit", "sixth", "--phase", "act")["loop_state"]["cas_version"], 1)
        self.assertEqual(validate_loop_runtime_v2_with_transitions(json.loads(runtime.read_bytes()), log), [])

    def test_ordinary_step_discloses_event_write_failures(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): the default line no longer
        # denies, so the uncommitted-denial branch below is exercised under a
        # project override (项目覆盖), which still denies.
        from types import SimpleNamespace
        from unittest.mock import patch
        from loop_commands import cmd_loop

        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        (self.root / ".governance").mkdir(parents=True, exist_ok=True)
        (self.root / ".governance" / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"inner": 5}, "history": []}), encoding="utf-8")
        for index in range(4):
            holder = f"holder-{index}"
            self.start(holder, "inner")
            loop_workflow.step(self.root, holder, "act")
        self.start("last-slot", "inner")
        self.start("waiting", "inner")
        for uid, committed, event_types in (
            ("last-slot", True, ["wip_admit", "phase_transition"]),
            ("waiting", False, ["wip_deny"]),
        ):
            with self.subTest(unit=uid):
                previous, journal = runtime.read_bytes(), log.read_bytes()
                attempted = []

                def fail_append(event, **kwargs):
                    attempted.append((event["event_type"], event["event_id"]))
                    raise OSError("event log unavailable")

                args = SimpleNamespace(action="step", unit=uid, phase="act")
                output = []
                with patch.object(loop_workflow.loop_event_log, "append_event", fail_append):
                    with self.assertRaises(SystemExit) as stopped:
                        cmd_loop(args, host_root=self.root, write_json=lambda obj, **kw: output.append(obj))
                self.assertEqual(stopped.exception.code, 2)
                self.assertEqual(output[0]["code"], "command_refused")
                detail = output[0]["details"]
                self.assertIs(detail["state_committed"], committed)
                self.assertEqual((detail["unit"], detail["from_cas_version"], detail["candidate_cas_version"],
                                  detail["new_cas_version"]), (uid, 0, 1, 1 if committed else None))
                self.assertIn("original event IDs", detail["recovery"])
                if committed:
                    self.assertIn("without resubmitting", output[0]["remedy"])
                else:
                    self.assertIn("slot", output[0]["remedy"])
                    self.assertIn("new", output[0]["remedy"])
                self.assertEqual([kind for kind, _ in attempted], event_types)
                self.assertEqual([(r["event_type"], r["event_id"]) for r in detail["events"]], attempted)
                for receipt in detail["events"]:
                    self.assertEqual(receipt["status"], "unconfirmed")
                    self.assertIn("event log unavailable", receipt["error"])
                self.assertEqual(log.read_bytes(), journal)
                state = self.state(uid)["loop_state"]
                self.assertEqual((state["agent_phase"], state["cas_version"]), ("act", 1) if committed else ("plan", 0))
                if not committed:
                    self.assertIn("last-slot", output[0]["cause"])
                    self.assertEqual(runtime.read_bytes(), previous)

        engine = loop_workflow.loop_paro_engine
        args = SimpleNamespace(action="step", unit="last-slot", phase="observe")
        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable):
                output = []
                with patch.object(engine, "_atomic_replace_bytes", side_effect=OSError("cannot replace runtime")), \
                        patch.object(engine, "_readback_unit", wraps=engine._readback_unit) as readback:
                    if unreadable:
                        readback.side_effect = OSError("cannot read runtime")
                    with self.assertRaises(SystemExit) as stopped:
                        cmd_loop(args, host_root=self.root, write_json=lambda obj, **kw: output.append(obj))
                self.assertEqual(stopped.exception.code, 2)
                self.assertIs(output[0]["details"]["state_committed"], None if unreadable else False)
                self.assertEqual(output[0]["details"]["events"], [])
                remedy = output[0]["remedy"]
                if unreadable:
                    self.assertIn("original and candidate CAS", remedy)
                else:
                    self.assertIn("retry the original step", remedy)

    def test_start_dry_run_leaves_fresh_and_existing_projects_untouched(self):
        def snapshot():
            return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                    for p in self.root.rglob("*")}
        before = snapshot()
        preview = self.start("parent", "outer", dry_run=True)
        self.assertEqual((preview["runtime_status"], preview["loop_state"]["cas_version"]), ("active", 0))
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.start("parent", "outer"), preview)
        before = snapshot()
        ready = self.start("child", "inner", parent="parent", dry_run=True)
        self.assertEqual(ready["parent_unit_id"], "parent")
        pending = self.start("dependent", "inner", dependencies=["parent"], dry_run=True)
        self.assertEqual(pending["runtime_status"], "dormant")
        self.assertNotIn("cas_version", pending["loop_state"])
        with self.assertRaisesRegex(ValueError, "unknown work unit"):
            self.start("invalid-child", "inner", parent="missing", dry_run=True)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.start("dependent", "inner", dependencies=["parent"]), pending)
        log = loop_workflow.runtime_path(self.root).with_name("loop-event-log.jsonl")
        self.assertEqual([json.loads(row)["unit_id"] for row in log.read_bytes().splitlines()], ["parent"])

    def test_start_preparation_keeps_preview_and_committed_snapshot_independent(self):
        from unittest.mock import patch
        self.start("existing", "inner")
        path = loop_workflow.runtime_path(self.root)
        original = path.read_bytes()
        for uid, options in (("existing", {}), ("child", {"parent": "existing"})):
            snapshot = json.loads(original)
            with self.subTest(uid=uid), patch.object(loop_workflow, "_payload", return_value=snapshot):
                preview = self.start(uid, "inner", dry_run=True, **options)
                preview["gate_state"]["evidence_refs"].append("preview-only")
                self.assertEqual(snapshot, json.loads(original))
        snapshot = json.loads(original)
        with patch.object(loop_workflow, "_payload", return_value=snapshot):
            committed = self.start("child", "inner", parent="existing")
        self.assertEqual(snapshot, json.loads(original))
        self.assertEqual(committed["dependencies"], [])
        state = json.loads(path.read_bytes())
        self.assertEqual([u["flow_unit_id"] for u in state["flow_units"]], ["existing", "child"])
        self.assertEqual(state["flow_units"][1], committed)

    def test_ticket_preview_uses_the_snapshot_before_parent_registration(self):
        from unittest.mock import patch
        path = loop_workflow.runtime_path(self.root)
        (path.parent / "archive").mkdir(parents=True)
        self.start("seed", "inner")
        read_runtime = loop_workflow._payload
        generations = []

        def register_after_read(runtime):
            snapshot = read_runtime(runtime)
            generations.append([u["flow_unit_id"] for u in snapshot["flow_units"]])
            if len(generations) == 1:
                self.cli("loop", "start", "--unit", "new-parent", "--tier", "inner",
                         "--goal", "Deliver new-parent", "--acceptance", "Parent observed")
            return snapshot

        with patch.object(loop_workflow, "_payload", register_after_read):
            with self.assertRaisesRegex(ValueError, "unknown work unit: new-parent"):
                self.start("FIX-812", "inner", parent="new-parent", dry_run=True)
        self.assertEqual(generations, [["seed"]])
        self.assertEqual([u["flow_unit_id"] for u in read_runtime(path)["flow_units"]], ["seed", "new-parent"])
        self.assertEqual(self.start("FIX-812", "inner", parent="new-parent", dry_run=True)["parent_unit_id"], "new-parent")

    def test_preview_reads_one_runtime_for_existing_new_and_non_ticket_ids(self):
        from unittest.mock import patch
        self.start("FIX-811", "inner")
        path = loop_workflow.runtime_path(self.root)
        read_runtime = loop_workflow._payload
        for archive in (False, True):
            if archive:
                (path.parent / "archive").mkdir()
            for uid in ("FIX-811", "FIX-812", "non-ticket"):
                with self.subTest(archive=archive, uid=uid):
                    snapshots = []

                    def observe(runtime):
                        snapshots.append(read_runtime(runtime))
                        return snapshots[-1]

                    before = path.read_bytes()
                    archive_check = loop_workflow._check_archived_task
                    with (patch.object(loop_workflow, "_payload", observe),
                          patch.object(loop_workflow, "_check_archived_task", wraps=archive_check) as check,
                          patch.object(loop_workflow, "_prepare_start", wraps=loop_workflow._prepare_start) as prepare):
                        unit = self.start(uid, "inner", dry_run=True)
                    self.assertEqual(len(snapshots), 1)
                    if archive and uid.startswith("FIX-"):
                        self.assertIs(check.call_args.kwargs["state"], snapshots[0])
                    self.assertIs(prepare.call_args.args[1], snapshots[0])
                    unit["root_contract"]["criteria"]["acceptance"] = "preview only"
                    unit["gate_state"]["evidence_refs"].append("preview only")
                    self.assertEqual(snapshots, [json.loads(before)])
                    self.assertEqual(path.read_bytes(), before)

    def test_ticket_archive_refusal_and_invalid_runtime_precedence(self):
        path = loop_workflow.runtime_path(self.root)
        volume = path.parent / "archive" / "evidence" / "old.md"
        volume.parent.mkdir(parents=True)
        volume.write_text("| EVD-9 | FIX-811 | EVD | old work | basis | old.log | QA | day | — | done |\n",
                          encoding="utf-8")
        journal = path.with_name("loop-event-log.jsonl")
        for source, diagnostic in (("fresh", "already belongs to archived work"),
                                   ("invalid", "Expecting property name"),
                                   ("missing", "state is missing")):
            if source == "invalid":
                path.write_bytes(b"{")
            if source == "missing":
                path.unlink()
                journal.write_bytes(b'{"unit_id":"old"}\n')
            before = {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                      for p in self.root.rglob("*")}
            for preview in (True, False):
                with self.subTest(source=source, preview=preview):
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        self.start("FIX-811", "inner", dry_run=preview)
                    self.assertEqual({p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                                      for p in self.root.rglob("*")}, before)

    def test_start_preview_preserves_old_locks_and_missing_runtime_diagnostics(self):
        path = loop_workflow.runtime_path(self.root)
        path.parent.mkdir()
        for lock in ("flow-unit-runtime.json.lock", "flow-unit-runtime.cas.lock"):
            (path.parent / lock).write_bytes(b"prior lock")

        def contents():
            return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                    for p in self.root.rglob("*")}

        before = contents()
        self.assertEqual(self.start("clean", "inner", dry_run=True)["runtime_status"], "active")
        self.assertEqual(contents(), before)
        (path.parent / "loop-event-log.jsonl").write_text('{"unit_id":"prior"}\n', encoding="utf-8")
        before = contents()
        with self.assertRaisesRegex(ValueError, "state is missing"):
            self.start("clean", "inner", dry_run=True)
        self.assertEqual(contents(), before)

    def test_start_rechecks_partial_archived_intake_under_the_write_locks(self):
        from contextlib import contextmanager
        from queue import Queue
        from textwrap import dedent
        from threading import Thread
        from unittest.mock import patch

        task = "FIX-811"
        path = loop_workflow.runtime_path(self.root)
        (path.parent / "archive").mkdir(parents=True)
        record = path.parent / "change-triage" / f"{task}.json"
        record.parent.mkdir()

        def snapshot():
            return {p.relative_to(path.parent): p.read_bytes() if p.is_file() else None
                    for p in path.parent.rglob("*")}

        record.write_bytes(b'{}')
        before = snapshot()
        with self.assertRaisesRegex(ValueError, "incompatible triage record"):
            self.start(task, "inner")
        self.assertEqual(snapshot(), before)
        record.write_bytes(b'{"task_id":')
        before = snapshot()
        for preview in (True, False):
            with self.subTest(dry_run=preview), self.assertRaises(json.JSONDecodeError):
                self.start(task, "inner", dry_run=preview)
            self.assertEqual(snapshot(), before)

        # A real change-triage writer owns both native locks when its new JSON is
        # visible but incomplete. Pause only the file write in a separate process.
        live = self.root / "live"
        runtime = loop_workflow.runtime_path(live)
        (runtime.parent / "archive").mkdir(parents=True)
        (live / "item.py").write_text("pass\n", encoding="utf-8")
        original = runtime.parent / "change-triage" / f"{task}.json"
        goal, acceptance = "Deliver " + task, "The specified behavior is observed"
        writer_code = dedent("""\
            import runpy
            import sys
            from pathlib import Path

            cli, record, *options = sys.argv[1:]
            original_open = Path.open

            class PausedIntake:
                def __init__(self, stream):
                    self.stream = stream

                def __getattr__(self, name):
                    return getattr(self.stream, name)

                def __enter__(self):
                    self.stream.__enter__()
                    return self

                def __exit__(self, *exc):
                    return self.stream.__exit__(*exc)

                def write(self, text):
                    prefix = 14
                    self.stream.write(text[:prefix])
                    self.stream.flush()
                    print("intake partially written", flush=True)
                    if not sys.stdin.readline():
                        raise RuntimeError("reader did not reach the registration lock")
                    self.stream.write(text[prefix:])
                    return len(text)

            def open_record(path, mode="r", *args, **kwargs):
                stream = original_open(path, mode, *args, **kwargs)
                if mode == "x" and path == Path(record):
                    return PausedIntake(stream)
                return stream

            Path.open = open_record
            sys.argv = [cli, *options]
            runpy.run_path(cli, run_name="__main__")
            """)
        argv = [sys.executable, "-B", "-X", "utf8", "-c", writer_code, str(INFRA / "verify_workflow.py"),
                str(original), "--project-root", str(live), "change-triage", "--task", task, "--priority", "P1",
                "--files", "item.py", "--title", goal, "--acceptance", acceptance, "--demand-source", "active-defect"]
        real_lock = loop_workflow.loop_event_log._cross_process_lock
        with subprocess.Popen(argv, cwd=live, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8") as writer:
            ready = Queue()
            Thread(target=lambda: ready.put(writer.stdout.readline()), daemon=True).start()
            try:
                if ready.get(timeout=30).strip() != "intake partially written":
                    stdout, stderr = writer.communicate(timeout=10)
                    self.fail("change-triage did not reach the partial write:\n" + stdout + stderr)
                self.assertTrue(runtime.with_name(runtime.name + ".lock").is_file())
                self.assertTrue(runtime.with_suffix(".cas.lock").is_file())
                reader_entered = False

                @contextmanager
                def release_writer_at_registration_lock(target, *args, **kwargs):
                    nonlocal reader_entered
                    if target == runtime:
                        with self.assertRaises(json.JSONDecodeError):
                            json.loads(original.read_bytes())
                        reader_entered = True
                        writer.stdin.write("continue\n")
                        writer.stdin.flush()
                    with real_lock(target, *args, **kwargs):
                        yield

                with patch.object(loop_workflow.loop_event_log, "_cross_process_lock",
                                  release_writer_at_registration_lock):
                    result = loop_workflow.start(live, unit_id=task, tier="inner",
                                                 goal=goal, acceptance=acceptance)
                self.assertTrue(reader_entered)
                stdout, stderr = writer.communicate(timeout=30)
                self.assertEqual(writer.returncode, 0, stdout + stderr)
            finally:
                if writer.poll() is None:
                    writer.kill()

        intake = json.loads(original.read_bytes())
        self.assertEqual(intake["loop_intake"]["unit_id"], task)
        self.assertEqual(result["flow_unit_id"], task)
        self.assertEqual(json.loads(runtime.read_bytes())["flow_units"], [result])
        evidence = (runtime.parent / "evidence-log.md").read_text(encoding="utf-8")
        self.assertEqual(evidence.count(f"| TRIAGE-{task} |"), 1)
        events = (runtime.parent / "loop-event-log.jsonl").read_bytes().splitlines()
        self.assertEqual([(event["unit_id"], event["event_type"]) for event in map(json.loads, events)],
                         [(task, "phase_enter")])


    def test_start_preserves_stored_dormant_contract_and_refuses_foreign_state(self):
        self.start("prior", "inner")
        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        state = json.loads(runtime.read_bytes())
        # Older full-tier registration persisted dormant, without an activation event.
        state["flow_units"][0]["runtime_status"] = "dormant"
        state["flow_units"][0]["loop_state"]["active_loop"] = False
        del state["flow_units"][0]["loop_state"]["cas_version"]
        runtime.write_bytes(json.dumps(state).encode())
        log.unlink()
        before = runtime.read_bytes()
        self.assertEqual(self.start("prior", "inner"), state["flow_units"][0])
        self.assertEqual(runtime.read_bytes(), before)
        self.assertFalse(log.exists())
        state["origin"] = "foreign"
        runtime.write_bytes(json.dumps(state).encode())
        before = runtime.read_bytes()
        for preview in (True, False):
            with self.subTest(preview=preview), self.assertRaisesRegex(ValueError, "expected origin=native-loop"):
                self.start("next", "inner", dry_run=preview)
            self.assertEqual(runtime.read_bytes(), before)
            self.assertFalse(log.exists())

    def test_nested_rework_then_exit(self):
        self.start("product", "outer")
        self.start("delivery", "middle", parent="product")
        self.start("patch", "inner", parent="delivery")
        results = [("delivery", "G5", "APPROVED", "G7"), ("patch", "G6", "APPROVED", "G6"),
                   ("delivery", "G7", "NEEDS_CHANGE", "G6"), ("delivery", "G6", "APPROVED", "G7"),
                   ("delivery", "G7", "APPROVED", "G9"),
                   ("delivery", "G9", "APPROVED", "G9"), ("product", "G10", "APPROVED", "G11"),
                   ("product", "G11", "APPROVED", "G11")]
        for uid, gate, result, following in results:
            with self.subTest(uid=uid, gate=gate, result=result):
                rec = self.review(uid, result, gate=gate)
                self.assertNotIn("error", rec)
                state = self.state(uid)
                self.assertEqual(following, state["gate_state"]["gate_id"])
                self.assertEqual(result, state["gate_history"][-1]["result"])
                reason = rec["wiring"]["reason"]
                self.assertIn("Deliver " + uid, reason)
                self.assertIn(gate, reason)
                if gate == "G6" and uid == "delivery":
                    self.assertIn("return for recheck at middle G7", reason)
                elif gate == "G5":
                    self.assertIn("advance to middle G7", reason)
                elif rec["wiring"]["decision"] == "exit":
                    self.assertIn("work unit completed", reason)
        self.assertEqual("completed", self.state("product")["runtime_status"])
        self.assertEqual(5, len(self.state("delivery")["gate_history"]))
        replay = loop_workflow.gate_review(self.root, "delivery", "G5", "REVIEW-delivery-R0")
        self.assertEqual("advance", replay["decision"])
        self.assertTrue(replay["replayed"])

    def test_public_single_fix_and_false_approval(self):
        self.cli("loop", "start", "--unit", "fix", "--tier", "inner", "--goal", "Repair greeting",
                 "--acceptance", "The emitted greeting matches the given input")
        record = self.review("fix", "NEEDS_CHANGE")
        self.assertNotIn("error", record)
        failed_record = self.root / ".governance/review-fix-R0.md"
        original = failed_record.read_text(encoding="utf-8")
        failed_record.write_text(original.replace("NEEDS_CHANGE", "APPROVED"), encoding="utf-8")
        self.assertIn("error", self.cli("loop", "gate", "--unit", "fix", "--gate", "G6",
                                        "--review", "REVIEW-fix-R0", ok=False))
        failed_record.write_text(original, encoding="utf-8")
        self.assertNotIn("error", self.review("fix", "APPROVED"))
        status = self.cli("loop", "status", "--unit", "fix")
        self.assertEqual(("completed", 1), (status["runtime_status"], status["loop_count"]))
        self.assertTrue(loop_workflow.release_issues(self.root, "fix", "1.0.0"))

    def test_release_waits_for_approved_scoped_evidence(self):
        self.start("build", "middle", release_version="1.0.0")
        self.start("test", "inner", parent="build")
        self.assertTrue(loop_workflow.release_issues(self.root, "build", "1.0.0"))
        self.assertNotIn("error", self.review("build", "APPROVED"))
        pending = self.review("build", "APPROVED")
        self.assertEqual("loop_gate_pending", pending["code"])
        self.assertNotIn("error", self.review("test", "APPROVED"))
        # The earlier refusal created no gate receipt. Register the same round after
        # the child actually exits, then verify the original G7 replays normally.
        self.assertFalse((self.root / ".governance/review-build-R1.md").exists())
        self.rnd = 1
        self.assertNotIn("error", self.review("build", "APPROVED"))
        self.assertTrue(loop_workflow.gate_review(self.root, "build", "G7", "REVIEW-build-R1")["replayed"])
        self.rnd = 3
        self.assertNotIn("error", self.review("build", "APPROVED"))
        self.assertNotIn("error", self.review("build", "APPROVED"))
        self.assertEqual([], loop_workflow.release_issues(self.root, "build", "1.0.0"))
        result = self.cli("check-release", "--unit", "build", "--version", "1.0.0", "--json")
        self.assertTrue(result["pass"], result["issues"])
        self.assertNotIn("one_dot_zero_blockers", result["details"])
        wrong = self.cli("check-release", "--unit", "build", "--version", "0.45.0", "--json", ok=False)
        self.assertFalse(wrong["details"]["release_loop"]["pass"])
        self.assertNotIn("release_replay", wrong["details"])
        self.assertTrue(loop_workflow.release_issues(self.root, "build", "1.1.0"))
        (self.root / "observation-4.md").write_text("changed", encoding="utf-8")
        self.assertTrue(loop_workflow.release_issues(self.root, "build", "1.0.0"))

    def test_lightweight_verification_observes_real_output_and_starts_next_iteration(self):
        artifact = self.root / "greeting.py"
        artifact.write_text("print('incorrect')", encoding="utf-8")
        args = ("loop", "start", "--unit", "greeting", "--tier", "inner",
                "--goal", "Display the requested greeting", "--acceptance", "prints hello",
                "--check-command", json.dumps([sys.executable, str(artifact)]), "--expect-output", "hello")
        self.cli(*args)
        result = self.cli("loop", "verify", "--unit", "greeting", ok=False)
        self.assertEqual("iterate", result["decision"])
        ref = self.state("greeting")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertEqual("incorrect", observation["stdout"].strip())
        artifact.write_text("print('hello')", encoding="utf-8")
        self.assertEqual("exit", self.cli("loop", "verify", "--unit", "greeting")["decision"])
        after = self.cli("loop", "start", "--unit", "feedback", "--tier", "outer", "--after", "greeting")
        self.assertEqual(("Display the requested greeting", ["greeting"]), (after["goal"], after["dependencies"]))

    def test_verify_long_running_command_discloses_instead_of_killing_at_120(self):
        # FIX-708 R8/R8N (design L5; DEC-587 R5, DEC-639, DEC-640/P11): the
        # fallback is 1800 seconds; crossing the old 120-second mark only
        # discloses progress on the success path. R9T: all four timeout keys
        # are asserted on the returned receipt, not only on the observation.
        from unittest.mock import patch
        self._acceptance_probe()
        completed = subprocess.CompletedProcess(["actual-check.py"], 0, b"certified\n", b"")
        clock = _MonotonicClock()

        def finish(*args, **kwargs):
            clock.advance(130.0)
            return completed

        with patch.object(loop_workflow.subprocess, "run", side_effect=finish) as run, \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe")
        self.assertEqual(result["decision"], "exit")
        self.assertEqual(run.call_args.kwargs["timeout"], 1800)
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertEqual(observation["elapsed_seconds"], 130.0)
        self.assertIs(observation["timed_out"], False)
        self.assertEqual(observation["timeout_seconds"], 1800)
        self.assertEqual(observation["timeout_source"], "fallback")
        # KI1 item 7: the disclosure threshold is "more than 120 seconds", so
        # the printed number rounds DOWN and reads 「N 秒以上」 (the old
        # half-to-even round printed 120 for 120.0 < elapsed < 120.5).
        self.assertEqual(observation["disclosure"], "仍在运行、已用时 130 秒以上")
        self.assertEqual(result["disclosure"], observation["disclosure"])
        self.assertIs(result["timed_out"], False)
        self.assertEqual(result["elapsed_seconds"], 130.0)
        self.assertEqual(result["timeout_seconds"], 1800)
        self.assertEqual(result["timeout_source"], "fallback")

    def test_verify_uses_the_1800_second_fallback_and_records_it_on_timeout(self):
        # FIX-708 R8/R8N (design L5; DEC-587 R5, DEC-639, DEC-640/P11): no
        # explicit timeout uses the 1800-second fallback; the observation names
        # it, keeps elapsed time, and does not claim the command is still running.
        # R9T: all four timeout keys are asserted on the returned receipt.
        from unittest.mock import patch
        self._acceptance_probe()
        expired = subprocess.TimeoutExpired(["actual-check.py"], 1800)
        clock = _MonotonicClock()

        def expire(*args, **kwargs):
            clock.advance(1800.0)
            raise expired

        with patch.object(loop_workflow.subprocess, "run", side_effect=expire) as run, \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe")
        self.assertEqual(result["decision"], "iterate")
        self.assertEqual(run.call_args.kwargs["timeout"], 1800)
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertEqual(observation["elapsed_seconds"], 1800.0)
        self.assertIs(observation["timed_out"], True)
        self.assertEqual(observation["timeout_seconds"], 1800)
        self.assertEqual(observation["timeout_source"], "fallback")
        self.assertEqual(observation["disclosure"],
                         "到时未见结果，已用时 1800 秒以上；超时判定使用兜底值 1800 秒")
        self.assertIs(result["timed_out"], True)
        self.assertEqual(result["elapsed_seconds"], 1800.0)
        self.assertEqual(result["timeout_seconds"], 1800)
        self.assertEqual(result["timeout_source"], "fallback")

    def test_verify_explicit_timeout_controls_the_deadline(self):
        # FIX-708 R8/R8N (design L5; DEC-587 R5, DEC-639, DEC-640/P11): an
        # explicit --timeout value replaces the fallback and the observation
        # names that source; explicit values have no upper bound.
        # R9T: all four timeout keys are asserted on the returned receipt.
        from unittest.mock import patch
        self._acceptance_probe()
        expired = subprocess.TimeoutExpired(["actual-check.py"], 5)
        clock = _MonotonicClock()

        def expire(*args, **kwargs):
            clock.advance(5.0)
            raise expired

        with patch.object(loop_workflow.subprocess, "run", side_effect=expire) as run, \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe", timeout_seconds=5)
        self.assertEqual(result["decision"], "iterate")
        self.assertEqual(run.call_args.kwargs["timeout"], 5)
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertIs(observation["timed_out"], True)
        self.assertEqual(observation["timeout_seconds"], 5)
        self.assertEqual(observation["timeout_source"], "cli")
        self.assertEqual(observation["disclosure"],
                         "到时未见结果，已用时 5 秒以上；超时判定使用命令行 --timeout 5 秒")
        self.assertIs(result["timed_out"], True)
        self.assertEqual(result["elapsed_seconds"], 5.0)
        self.assertEqual(result["timeout_seconds"], 5)
        self.assertEqual(result["timeout_source"], "cli")

    def test_verify_disclosure_in_the_120_to_120_5_band_rounds_down(self):
        # KI1 item 7 (FIX-690): 120.0 < elapsed < 120.5 used to print
        # 「已用时 120 秒」 through round() (half-to-even) while the disclosure
        # condition is "more than 120 seconds".  The receipt now floors the
        # number and reads 「N 秒以上」, so this boundary case is red on the
        # old wording.
        from unittest.mock import patch
        self._acceptance_probe()
        completed = subprocess.CompletedProcess(["actual-check.py"], 0, b"certified\n", b"")
        clock = _MonotonicClock()

        def finish(*args, **kwargs):
            clock.advance(120.4)
            return completed

        with patch.object(loop_workflow.subprocess, "run", side_effect=finish), \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe")
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertEqual(observation["elapsed_seconds"], 120.4)
        self.assertEqual(observation["disclosure"], "仍在运行、已用时 120 秒以上")
        self.assertEqual(result["disclosure"], "仍在运行、已用时 120 秒以上")

    def test_verify_timeout_disclosure_in_the_120_to_120_5_band_rounds_down(self):
        # KI1 item 7: the same boundary on the timed-out branch.  An explicit
        # 120-second timeout makes 120.4 seconds the exact over-limit case
        # that used to print 「已用时 120 秒」.
        from unittest.mock import patch
        self._acceptance_probe()
        expired = subprocess.TimeoutExpired(["actual-check.py"], 120)
        clock = _MonotonicClock()

        def expire(*args, **kwargs):
            clock.advance(120.4)
            raise expired

        with patch.object(loop_workflow.subprocess, "run", side_effect=expire), \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe", timeout_seconds=120)
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertEqual(observation["elapsed_seconds"], 120.4)
        self.assertEqual(
            observation["disclosure"],
            "到时未见结果，已用时 120 秒以上；超时判定使用命令行 --timeout 120 秒")

    def test_verify_success_within_120_seconds_has_no_disclosure(self):
        # FIX-708 R8N N-5 (DEC-639, DEC-640/P11): a fast success carries the
        # same timeout fields but writes no long-running disclosure.
        # R9T: all four timeout keys are asserted on the returned receipt.
        from unittest.mock import patch
        self._acceptance_probe()
        completed = subprocess.CompletedProcess(["actual-check.py"], 0, b"certified\n", b"")
        clock = _MonotonicClock()

        def finish(*args, **kwargs):
            clock.advance(5.0)
            return completed

        with patch.object(loop_workflow.subprocess, "run", side_effect=finish), \
             patch.object(loop_workflow, "time", clock):
            result = loop_workflow.verify_command(self.root, "probe")
        self.assertEqual(result["decision"], "exit")
        ref = self.state("probe")["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_text(encoding="utf-8"))
        self.assertIs(observation["timed_out"], False)
        self.assertEqual(observation["timeout_seconds"], 1800)
        self.assertEqual(observation["timeout_source"], "fallback")
        self.assertEqual(observation["elapsed_seconds"], 5.0)
        self.assertNotIn("disclosure", observation)
        self.assertIs(result["timed_out"], False)
        self.assertEqual(result["elapsed_seconds"], 5.0)
        self.assertEqual(result["timeout_seconds"], 1800)
        self.assertEqual(result["timeout_source"], "fallback")
        self.assertNotIn("disclosure", result)

    def test_verify_long_running_disclosure_threshold_is_strictly_over_120_seconds(self):
        # FIX-708 R9T N-2 (design L5): the disclosure rule is "超过" — exactly
        # 120.0 seconds writes no disclosure, 120.5 seconds does.
        from unittest.mock import patch
        completed = subprocess.CompletedProcess(["actual-check.py"], 0, b"certified\n", b"")
        for uid, elapsed, disclosed in (("probe-at-line", 120.0, False),
                                        ("probe-over-line", 120.5, True)):
            with self.subTest(uid=uid, elapsed=elapsed):
                self._acceptance_probe(uid=uid)
                clock = _MonotonicClock()

                def finish(*args, **kwargs):
                    clock.advance(elapsed)
                    return completed

                with patch.object(loop_workflow.subprocess, "run", side_effect=finish), \
                     patch.object(loop_workflow, "time", clock):
                    result = loop_workflow.verify_command(self.root, uid)
                self.assertEqual(result["decision"], "exit")
                self.assertEqual(result["elapsed_seconds"], elapsed)
                self.assertIs(result["timed_out"], False)
                self.assertEqual(result["timeout_seconds"], 1800)
                self.assertEqual(result["timeout_source"], "fallback")
                if disclosed:
                    self.assertIn("disclosure", result)
                else:
                    self.assertNotIn("disclosure", result)

    def test_verify_rejects_invalid_timeouts_without_side_effects(self):
        # FIX-708 R8N N-5 (DEC-639, DEC-640/P11): zero, negative, non-integer,
        # string and boolean values are refused before any unit or evidence write.
        self._acceptance_probe()
        path = loop_workflow.runtime_path(self.root)
        before = path.read_bytes()
        for bad in (0, -1, 5.5, "5", True):
            with self.subTest(timeout=bad):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    loop_workflow.verify_command(self.root, "probe", timeout_seconds=bad)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.root / "command-marker.json").exists())
        self.assertFalse((path.parent / "loop-evidence").exists())

    def test_verify_timeout_option_reaches_verify_command(self):
        # FIX-708 R8N N-5 (DEC-639, DEC-640/P11): loop verify --timeout is an
        # option of the existing command; omitting it passes None.
        import argparse
        from unittest.mock import patch
        parser = argparse.ArgumentParser()
        loop_workflow.add_arguments(parser)
        with_timeout = parser.parse_args(["verify", "--unit", "probe", "--timeout", "5"])
        with patch.object(loop_workflow, "verify_command", return_value={"decision": "exit"}) as command:
            self.assertEqual(loop_workflow.run(self.root, with_timeout), {"decision": "exit"})
        command.assert_called_once_with(self.root, "probe", timeout_seconds=5)
        without_timeout = parser.parse_args(["verify", "--unit", "probe"])
        with patch.object(loop_workflow, "verify_command", return_value={"decision": "exit"}) as command:
            self.assertEqual(loop_workflow.run(self.root, without_timeout), {"decision": "exit"})
        command.assert_called_once_with(self.root, "probe", timeout_seconds=None)

    def test_amount_requires_complete_stdout_in_command_and_receipt(self):
        from checks.loop_receipts import verify_attempt
        emitter = self.root / "invoice.py"
        emitter.write_text("import sys\nfrom pathlib import Path\n"
                           "sys.stdout.buffer.write(Path('amount.bin').read_bytes())\n", encoding="utf-8")
        amount = self.root / "amount.bin"
        for index, wrong in enumerate((b"USD 30", b"USD 310", b"USD 31 extra")):
            uid = f"invoice-{index}"
            self.cli("loop", "start", "--unit", uid, "--tier", "inner", "--goal", "Show the requested invoice amount",
                     "--acceptance", "The displayed total matches USD 31", "--check-command",
                     json.dumps([sys.executable, str(emitter)]), "--expect-output", "USD 31")
            amount.write_bytes(wrong)
            self.assertEqual(self.cli("loop", "verify", "--unit", uid, ok=False)["decision"], "iterate")
            unit = self.state(uid)
            attempt = unit["gate_history"][-1]
            verify_attempt(self.root, unit, attempt, 0)
            with self.assertRaisesRegex(ValueError, "result differs"):
                verify_attempt(self.root, unit, dict(attempt, result="APPROVED"), 0)
            amount.write_bytes(b"USD 31\r\n")
            self.assertEqual(self.cli("loop", "verify", "--unit", uid)["decision"], "exit")
            self.assertEqual(self.cli("loop", "status", "--unit", uid)["runtime_status"], "completed")
        receipt = self.state(uid)["gate_history"][-1]["evidence_ref"]
        (self.root / ".governance" / receipt).write_bytes(b"tampered")
        self.assertEqual(self.cli("loop", "status", "--unit", uid, ok=False)["runtime_status"], "unverified")

    def test_stdout_comparison_preserves_spaces_extra_lines_and_unreadable_bytes(self):
        from checks.loop_receipts import command_observation_passes
        for actual, expected, accepted in (("A\r\nB\n", "A\nB", True), ("USD 31", "USD 31\n", True),
                                           (" USD 31", "USD 31", False), ("USD 31 ", "USD 31", False),
                                           ("USD 31\n\n", "USD 31", False), ("USD 31" + " " * 100000, "USD 31", False)):
            with self.subTest(actual=actual[:30], expected=expected):
                self.assertEqual(command_observation_passes({"returncode": 0, "stdout": actual, "expected_output": expected}), accepted)
        self.assertFalse(command_observation_passes({"returncode": 0, "expected_output": "any"}))
        self.assertFalse(command_observation_passes({"returncode": 1, "stdout": "USD 31", "expected_output": "USD 31"}))
        self.start("encoding", "inner", check_command=[sys.executable, "-c", "import sys;sys.stdout.buffer.write(bytes([255]))"],
                   expect_output="\ufffd")
        self.assertEqual(loop_workflow.verify_command(self.root, "encoding")["decision"], "iterate")
        state = self.state("encoding")
        ref = state["gate_history"][-1]["evidence_ref"]
        observation = json.loads((self.root / ".governance" / ref).read_bytes())
        self.assertIn("not valid UTF-8", observation["error"])
        self.assertNotIn("stdout", observation)

    def test_intake_and_dependency_admission_on_fresh_host(self):
        args = ("change-triage", "--task", "FIX-611", "--priority", "P1", "--files", "item.py",
                "--demand-source", "active-defect", "--title", "Correct output", "--acceptance", "Print accepted value")
        self.assertEqual("FIX-611", self.cli(*args)["unit"])
        self.assertTrue(self.cli(*args)["replayed"])
        self.start("second", "inner", dependencies=["FIX-611"])
        self.assertEqual("dormant", self.state("second")["runtime_status"])
        self.assertNotIn("error", self.review("FIX-611", "APPROVED"))
        self.assertNotIn("error", self.review("second", "APPROVED"))
        self.assertEqual("completed", self.state("second")["runtime_status"])

    def test_reviewer_role_follows_identity_and_preserves_scope(self):
        self.start("delivery", "middle")
        report = self.root / "test.md"
        report.write_text("Observed design conforms.\n\n**审查结论**: **APPROVED**\n", encoding="utf-8")
        def record(reviewer):
            return write_review_record(task_id="delivery", round_n=0, result="APPROVED",
                                       report_path=report.name, reviewer=reviewer, root=self.root, require_loop=True)
        self.assertIn("error", record("Code Reviewer"))
        self.assertNotIn("error", record("Design Reviewer"))
        self.assertEqual("G7", self.state("delivery")["gate_state"]["gate_id"])

    def test_resume_and_ready_status_consult_current_dispatch_task_locks(self):
        task, unit = "FIX-701", "pilot"
        loop_workflow.start(self.root, unit_id=unit, task=task, tier="setup", gate="G1",
                            goal="Authorize work", acceptance="The sponsor authorizes scope")
        (self.root / "work.txt").write_text("Observed scope", encoding="utf-8")
        (self.root / "report.md").write_text("Observed blocker. **NEEDS_CHANGE**", encoding="utf-8")
        (self.root / "resolution.md").write_text("Sponsor agreed scope.", encoding="utf-8")
        record = write_review_record(task_id=task, unit_id=unit, round_n=0, result="NEEDS_CHANGE",
                                     report_path="report.md", reviewer="independent-reviewer",
                                     root=self.root, require_loop=True)
        self.assertTrue(record["wiring"]["wired"])
        resume = ("loop", "resume", "--unit", unit, "--evidence", "resolution.md", "--actor", "sponsor")
        status = ("loop", "status", "--unit", unit, "--json")
        gov = self.root / ".governance"
        def snapshot():
            return {p.relative_to(gov): p.read_bytes() if p.is_file() else None for p in gov.rglob("*")}

        acquire = ("agent-locks-acquire", "--task", task, "--files", "work.txt")
        self.cli(*acquire)
        self.cli("locks-release", "--task", task)
        self.assertNotIn("agent-locks-acquire", self.cli(*status)["next_action"])
        resolved = self.cli(*resume)
        self.assertEqual(resolved.get("note"), "task_locks_not_held")
        remedy = resolved["remedy"]
        self.assertIn("agent-locks-acquire --task FIX-701", remedy)
        before = snapshot()
        self.assertEqual(self.cli(*resume), resolved)
        warned_action = self.cli(*status)["next_action"]
        self.assertTrue(warned_action.startswith(remedy))
        self.assertEqual(snapshot(), before)
        self.assertNotIn("note", self.state(unit))

        self.cli(*acquire)
        before = snapshot()
        held = self.cli(*resume)
        self.assertNotIn("note", held)
        self.assertNotIn("remedy", held)
        action = self.cli(*status)["next_action"]
        self.assertEqual(warned_action[len(remedy):].strip(), action)
        self.assertEqual(snapshot(), before)
        self.cli("locks-release", "--task", task)
        self.cli("agent-locks-acquire", "--task", "OTHER-1", "--files", "work.txt")
        self.assertEqual(self.cli(*resume), resolved)
        self.assertEqual(self.cli(*status)["next_action"], warned_action)

        registry = gov / "agent-locks.json"
        registry.unlink()
        for shape in ("missing", "bad json", "missing registration", "unreadable"):
            with self.subTest(shape=shape):
                if shape == "bad json":
                    registry.write_bytes(b"{")
                elif shape == "missing registration":
                    registry.write_bytes(b'{"file_locks": {}}')
                elif shape == "unreadable":
                    registry.unlink()
                    registry.mkdir()
                before = snapshot()
                self.assertEqual(self.cli(*resume), held)
                self.assertEqual(self.cli(*status)["next_action"], action)
                self.assertEqual(snapshot(), before)

    def test_status_reacquire_guidance_follows_readiness_before_first_dispatch(self):
        self.start("prerequisite", "inner", task="FIX-701")
        self.start("dependent", "inner", task="FIX-702", dependencies=["prerequisite"])
        (self.root / "work.txt").write_text("Work planned.", encoding="utf-8")
        self.cli("agent-locks-acquire", "--task", "OTHER-1", "--files", "work.txt")
        report = self.cli("loop", "status", "--json")
        actions = {unit["flow_unit_id"]: unit for unit in report["units"]}
        self.assertIn("agent-locks-acquire --task FIX-701", actions["prerequisite"]["next_action"])
        self.assertEqual(actions["dependent"]["waiting_on"], ["prerequisite"])
        self.assertNotIn("agent-locks-acquire", actions["dependent"]["next_action"])
    def _blocked_recovery(self):
        self.start("recovering", "inner")
        self.assertNotIn("error", self.review("recovering", "BLOCKED"))
        (self.root / "resolution.md").write_text("Retested the documented resolution.", encoding="utf-8")
        return ("loop", "resume", "--unit", "recovering", "--actor", "owner", "--evidence", "resolution.md")

    def _historical_recheck(self):
        import loop_alignment
        self.start("historical", "inner")
        self.assertNotIn("error", self.review("historical", "APPROVED"))
        path = loop_workflow.runtime_path(self.root)
        state = loop_workflow._payload(path)
        unit = loop_workflow._unit(state, "historical")
        loop_alignment._reopen(unit, unit["gate_history"][-1]["evidence_ref"])
        path.write_bytes(loop_workflow.loop_paro_engine._serialize(state))
        return unit

    def test_resume_reclaims_capacity_once_and_replays_resolution_before_quota(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): a denial now needs a
        # project override (项目覆盖); the default line only discloses.
        (self.root / ".governance").mkdir(parents=True, exist_ok=True)
        (self.root / ".governance" / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"inner": 5}, "history": []}), encoding="utf-8")
        command = self._blocked_recovery()
        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        old = self.state("recovering")
        holders = [f"busy-{i}" for i in range(5)]
        for uid in holders:
            self.start(uid, "inner")
            loop_workflow.step(self.root, uid, "act")
        original, journal = runtime.read_bytes(), log.read_bytes()
        missing = self.cli(*command[:-1], "missing.md", ok=False)
        self.assertIn("error", missing)
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), (original, journal))
        denial = self.cli(*command, ok=False)
        self.assertIn("budget=5", denial["error"])
        self.assertEqual(runtime.read_bytes(), original)
        denied = [json.loads(row) for row in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual([(e["unit_id"], e["event_type"], e["cas_version"], e["payload"]["occupants"])
                          for e in denied], [("recovering", "wip_deny", None, holders)])
        from cli_diagnostics import Refusal
        from unittest.mock import patch
        journal = log.read_bytes()
        with patch.object(loop_workflow.loop_event_log, "append_event", side_effect=OSError("deny audit failed")):
            with self.assertRaises(Refusal) as failed:
                loop_workflow.resume(self.root, "recovering", "resolution.md", "owner")
        self.assertEqual(str(failed.exception), denial["error"])
        self.assertIs(failed.exception.details["state_committed"], False)
        self.assertEqual([(r["event_type"], r["status"]) for r in failed.exception.details["events"]],
                         [("wip_deny", "unconfirmed")])
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), (original, journal))
        self.assertNotIn("error", self.review(holders[0], "APPROVED"))
        journal = log.read_bytes()
        reopened = self.cli(*command)
        self.assertEqual(reopened["gate_history"], old["gate_history"])
        version = old["loop_state"]["cas_version"]
        self.assertEqual((reopened["runtime_status"], reopened["gate_state"]["status"],
                          reopened["loop_state"]["cas_version"]), ("active", "pending", version + 1))
        events = [json.loads(row) for row in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual([(e["event_type"], e["from_version"], e["cas_version"]) for e in events],
                         [("wip_admit", None, None), ("phase_enter", version, version + 1)])
        self.assertEqual(events[1]["payload"], reopened["resolution"])
        self.assertEqual(events[1]["evidence_ref"], "resolution.md")
        continued = loop_workflow.step(self.root, "recovering", "act")
        original, journal = runtime.read_bytes(), log.read_bytes()
        self.assertEqual(self.cli(*command), continued)
        (self.root / "resolution.md").write_text("Different bytes.", encoding="utf-8")
        self.assertIn("only a blocked unit", self.cli(*command, ok=False)["error"])
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), (original, journal))
        from checks.flow_unit_runtime_v2 import validate_loop_runtime_v2_with_transitions
        self.assertEqual(validate_loop_runtime_v2_with_transitions(json.loads(original), log), [])

    def test_recheck_counts_a_peer_who_committed_before_the_cas_lock(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): keep the denial branch under
        # a project override (项目覆盖); the default line only discloses.
        (self.root / ".governance").mkdir(parents=True, exist_ok=True)
        (self.root / ".governance" / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"inner": 5}, "history": []}), encoding="utf-8")
        from contextlib import contextmanager
        from unittest.mock import patch
        import loop_alignment
        engine = loop_workflow.loop_paro_engine
        expected = self._historical_recheck()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        for i in range(5):
            self.start(f"busy-{i}", "inner")
            if i < 4:
                loop_workflow.step(self.root, f"busy-{i}", "act")
        lock = engine._commit_lock
        @contextmanager
        def last_slot(runtime):
            with patch.object(engine, "_commit_lock", lock):
                self.assertTrue(engine.apply_transition("busy-4", "act", runtime_file=runtime, event_log=True).success)
            with lock(runtime):
                yield
        journal = log.read_bytes()
        with patch.object(engine, "_commit_lock", last_slot), self.assertRaisesRegex(ValueError, "budget=5"):
            loop_workflow.step(self.root, "historical", "act")
        self.assertEqual(self.state("historical"), expected)
        events = [json.loads(row) for row in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual([(e["unit_id"], e["event_type"]) for e in events],
                         [("busy-4", "wip_admit"), ("busy-4", "phase_transition"), ("historical", "wip_deny")])
        self.assertNotIn("error", self.review("busy-0", "APPROVED"))
        journal = log.read_bytes()
        active = self.cli("loop", "step", "--unit", "historical", "--phase", "act")
        self.assertEqual(active["recheck"], expected["recheck"])
        self.assertEqual(active["gate_history"], expected["gate_history"])
        self.assertEqual(active["loop_state"]["fuse"], expected["loop_state"]["fuse"])
        self.assertEqual(active["loop_state"]["loop_count"], expected["loop_state"]["loop_count"])
        version = expected["loop_state"]["cas_version"]
        events = [json.loads(row) for row in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual([(e["event_type"], e["from_version"], e["cas_version"]) for e in events],
                         [("wip_admit", None, None), ("phase_enter", version, version + 1),
                          ("phase_transition", version + 1, version + 2)])
        self.assertEqual(events[1]["evidence_ref"], expected["recheck"]["evidence"])
        original, journal = path.read_bytes(), log.read_bytes()
        self.assertEqual(loop_alignment.activate_recheck(path, expected), active)
        with self.assertRaises(ValueError):
            loop_alignment.activate_recheck(path, {**expected, "recheck": {**expected["recheck"], "attempt": 99}})
        self.assertEqual((path.read_bytes(), log.read_bytes()), (original, journal))
        from checks.flow_unit_runtime_v2 import validate_loop_runtime_v2_with_transitions
        self.assertEqual(validate_loop_runtime_v2_with_transitions(json.loads(original), log), [])

    def test_reopening_event_faults_retain_receipts_and_stop_before_further_work(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from loop_commands import cmd_loop
        subject = self._historical_recheck()
        self._blocked_recovery()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        original, journal = path.read_bytes(), log.read_bytes()
        events = loop_workflow.loop_event_log
        append = events.append_event
        for uid, args in (
            ("historical", SimpleNamespace(action="step", unit="historical", phase="act")),
            ("recovering", SimpleNamespace(action="resume", unit="recovering", evidence="resolution.md", actor="owner")),
        ):
            for fail, after in (({"wip_admit"}, False), ({"phase_enter"}, False),
                                ({"wip_admit", "phase_enter"}, False), ({"wip_admit"}, True)):
                with self.subTest(unit=uid, fail=fail, after=after):
                    path.write_bytes(original)
                    log.write_bytes(journal)
                    previous = self.state(uid)["loop_state"]["cas_version"]
                    def faulty(event, **kwargs):
                        if event["event_type"] not in fail or after:
                            append(event, **kwargs)
                        if event["event_type"] in fail:
                            raise OSError("injected event write failure")
                    output = []
                    with patch.object(events, "append_event", faulty), self.assertRaises(SystemExit) as exit_status:
                        cmd_loop(args, host_root=self.root, write_json=lambda obj, **kw: output.append(obj))
                    self.assertEqual(exit_status.exception.code, 2)
                    detail = output[0]["details"]
                    self.assertEqual((detail["unit"], detail["state_committed"], detail["from_cas_version"],
                                      detail["new_cas_version"]), (uid, True, previous, previous + 1))
                    self.assertEqual(self.state(uid)["loop_state"]["agent_phase"], "plan")
                    self.assertEqual(self.state(uid)["loop_state"]["cas_version"], previous + 1)
                    self.assertEqual([r["event_type"] for r in detail["events"]], ["wip_admit", "phase_enter"])
                    saved = {json.loads(row)["event_id"] for row in log.read_bytes()[len(journal):].splitlines()}
                    for receipt in detail["events"]:
                        confirmed = receipt["event_type"] not in fail or after
                        self.assertEqual(receipt["status"], "confirmed" if confirmed else "unconfirmed")
                        self.assertEqual(receipt["event_id"] in saved, confirmed)
                        self.assertEqual("error" in receipt, receipt["event_type"] in fail)
                    recovery = loop_workflow.loop_paro_engine.recover_state(path, log)
                    synthetic = [event for event in recovery.synthetic_events if event["unit_id"] == uid]
                    self.assertEqual([e["event_type"] for e in synthetic],
                                     ["phase_recovery"] if "phase_enter" in fail and not after else [])
                    before_replay = path.read_bytes(), log.read_bytes()
                    if uid == "recovering":
                        loop_workflow.resume(self.root, uid, "resolution.md", "owner")
                    else:
                        from loop_alignment import activate_recheck
                        activate_recheck(path, subject)
                    self.assertEqual((path.read_bytes(), log.read_bytes()), before_replay)

    def test_reopening_runtime_write_readback_preserves_commit_uncertainty(self):
        from unittest.mock import patch
        from cli_diagnostics import Refusal
        self._blocked_recovery()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        original, journal = path.read_bytes(), log.read_bytes()
        writer = loop_workflow.loop_paro_engine
        atomic_write = writer._atomic_replace_bytes
        for outcome, committed in (("before", False), ("after", True), ("unreadable", None)):
            with self.subTest(outcome=outcome):
                path.write_bytes(original)
                log.write_bytes(journal)
                previous = self.state("recovering")["loop_state"]["cas_version"]
                def faulty(target, data):
                    if outcome == "after":
                        atomic_write(target, data)
                    elif outcome == "unreadable":
                        target.write_bytes(b"invalid")
                    raise OSError("injected runtime replace failure")
                with patch.object(writer, "_atomic_replace_bytes", faulty), self.assertRaises(Refusal) as refused:
                    loop_workflow.resume(self.root, "recovering", "resolution.md", "owner")
                detail = refused.exception.details
                self.assertIs(detail["state_committed"], committed)
                self.assertIn("injected runtime replace failure", detail["write_error"])
                self.assertEqual(detail["new_cas_version"], previous + 1 if committed else None)
                self.assertEqual([r["event_type"] for r in detail["events"]],
                                 ["wip_admit", "phase_enter"] if committed else [])
                if committed:
                    self.assertEqual(self.state("recovering")["loop_state"]["cas_version"], previous + 1)
                else:
                    self.assertEqual(log.read_bytes(), journal)
                    self.assertEqual(path.read_bytes(), b"invalid" if outcome == "unreadable" else original)

    def test_historical_step_uses_the_dependency_certified_during_activation(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        self._historical_recheck()
        self.start("peer", "inner")
        for phase in ("act", "observe", "reflect"):
            loop_workflow.step(self.root, "peer", phase)
        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        engine = loop_workflow.loop_paro_engine
        state = loop_workflow._payload(runtime)
        old = loop_workflow._unit(state, "historical")
        old["dependencies"] = ["peer"]
        runtime.write_bytes(engine._serialize(state))
        before, journal = runtime.read_bytes(), log.read_bytes()
        with self.assertRaisesRegex(ValueError, "unresolved dependencies: peer"):
            loop_workflow.step(self.root, "historical", "act")
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), (before, journal))
        self.assertNotIn("error", self.review("peer", "APPROVED"))
        receipt = self.state("peer")["gate_history"][-1]
        runtime.write_bytes(before)
        log.write_bytes(journal)
        original_lock = engine._commit_lock
        advanced = []
        @contextmanager
        def complete_before_lock(path):
            if not advanced:
                advanced.append(True)
                program = ("import sys; sys.path.insert(0, sys.argv[1]); "
                           "from loop_gate_processor import process_gate_result; "
                           "result = process_gate_result('peer', 'G6', 'APPROVED', actor=sys.argv[2], "
                           "evidence_ref=sys.argv[3], runtime_file=sys.argv[4], event_log=True, "
                           "verified_native_review=True); assert result.success, result.reason")
                subprocess.run([sys.executable, "-I", "-B", "-c", program, str(INFRA), receipt["actor"],
                                receipt["evidence_ref"], str(path)], check=True, timeout=15, capture_output=True)
            with original_lock(path):
                yield
        with patch.object(engine, "_commit_lock", complete_before_lock):
            result = loop_workflow.step(self.root, "historical", "act")
        self.assertEqual(result["loop_state"]["cas_version"], old["loop_state"]["cas_version"] + 2)
        self.assertEqual(result["loop_state"]["agent_phase"], "act")
        self.assertEqual(result["gate_history"], old["gate_history"])
        self.assertEqual(self.state("peer")["runtime_status"], "completed")
        suffix = [json.loads(b) for b in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual([(x["unit_id"], x["event_type"]) for x in suffix],
                         [("peer", "gate_result"), ("peer", "loop_exit"), ("historical", "wip_admit"),
                          ("historical", "phase_enter"), ("historical", "phase_transition")])

    def test_already_active_historical_replay_checks_dependencies_before_further_work(self):
        from loop_alignment import activate_recheck
        waiting = self._historical_recheck()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        activate_recheck(path, waiting)
        self.start("unresolved", "inner")
        state = loop_workflow._payload(path)
        current = loop_workflow._unit(state, "historical")
        current["dependencies"] = ["unresolved"]
        path.write_bytes(loop_workflow.loop_paro_engine._serialize(state))
        old, journal = path.read_bytes(), log.read_bytes()
        self.assertEqual(activate_recheck(path, waiting), current)
        with self.assertRaisesRegex(ValueError, "unresolved dependencies: unresolved"):
            loop_workflow._admit(path, waiting)
        self.assertEqual((path.read_bytes(), log.read_bytes()), (old, journal))

    def test_reopening_decoder_failures_preserve_the_original_write_error(self):
        from unittest.mock import patch
        from cli_diagnostics import Refusal
        self._historical_recheck()
        self._blocked_recovery()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        runtime, journal = path.read_bytes(), log.read_bytes()
        engine = loop_workflow.loop_paro_engine
        loads = json.loads
        damaged = '{"readback_fault":true}'
        def write_failure(target, body):
            target.write_bytes(damaged.encode("utf-8"))
            raise OSError("original recovery write failed")
        for unit in ("recovering", "historical"):
            for problem in (ValueError, RecursionError):
                with self.subTest(unit=unit, decoder=problem.__name__):
                    path.write_bytes(runtime)
                    version = self.state(unit)["loop_state"]["cas_version"]
                    def decode(data, *args, **kwargs):
                        if data == damaged:
                            raise problem("cannot decode the replacement image")
                        return loads(data, *args, **kwargs)
                    with patch.object(engine, "_atomic_replace_bytes", write_failure), patch.object(json, "loads", decode):
                        with self.assertRaises(Refusal) as failure:
                            if unit == "historical":
                                loop_workflow.step(self.root, unit, "act")
                            else:
                                loop_workflow.resume(self.root, unit, "resolution.md", "owner")
                    details = failure.exception.details
                    self.assertIn("original recovery write failed", str(failure.exception))
                    self.assertIn("original recovery write failed", details["write_error"])
                    self.assertIn(problem.__name__, details["readback_error"])
                    self.assertEqual((details["unit"], details["from_cas_version"], details["candidate_cas_version"]),
                                     (unit, version, version + 1))
                    self.assertIsNone(details["state_committed"])
                    self.assertIsNone(details["new_cas_version"])
                    self.assertEqual(details["events"], [])
                    self.assertTrue(details["recovery"])
                    self.assertEqual((path.read_bytes(), log.read_bytes()), (damaged.encode("utf-8"), journal))

    def test_historical_continuation_preserves_a_competing_withdrawal(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from cli_diagnostics import Refusal
        old = self._historical_recheck()
        runtime = loop_workflow.runtime_path(self.root)
        log = runtime.with_name("loop-event-log.jsonl")
        engine = loop_workflow.loop_paro_engine
        lock = engine._commit_lock
        peer = []
        @contextmanager
        def withdraw_after_reopening(path):
            with lock(path):
                yield
            if not peer:
                program = ("import sys; sys.path.insert(0, sys.argv[1]); "
                           "from loop_paro_engine import apply_transition; "
                           "result = apply_transition('historical', 'withdrawn', runtime_file=sys.argv[2], "
                           "event_log=True, actor='peer'); assert result.success, result.reason")
                subprocess.run([sys.executable, "-I", "-B", "-c", program, str(INFRA), str(path)],
                               check=True, timeout=15, capture_output=True)
                peer.append((path.read_bytes(), log.read_bytes()))
        with patch.object(engine, "_commit_lock", withdraw_after_reopening), self.assertRaises(Refusal) as result:
            loop_workflow.step(self.root, "historical", "act")
        self.assertEqual((runtime.read_bytes(), log.read_bytes()), peer[0])
        self.assertEqual(self.state("historical")["runtime_status"], "withdrawn")
        rows = [json.loads(line) for line in log.read_bytes().splitlines()]
        version = old["loop_state"]["cas_version"]
        actual = result.exception.details["reopening"]
        self.assertTrue(actual["state_committed"])
        self.assertEqual((actual["unit"], actual["from_cas_version"], actual["new_cas_version"]),
                         ("historical", version, version + 1))
        self.assertEqual([r["event_id"] for r in actual["events"]], [row["event_id"] for row in rows[-3:-1]])

    def test_historical_continuation_returns_both_stages_after_phase_log_errors(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from loop_commands import cmd_loop
        unit = self._historical_recheck()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        runtime, original = path.read_bytes(), log.read_bytes()
        events = loop_workflow.loop_event_log
        append = events.append_event
        for persisted in (False, True):
            with self.subTest(persisted=persisted):
                path.write_bytes(runtime)
                log.write_bytes(original)
                def fail_on_phase(row, **kwargs):
                    if row["event_type"] != "phase_transition" or persisted:
                        append(row, **kwargs)
                    if row["event_type"] == "phase_transition":
                        raise OSError("phase append reported failure")
                output = []
                args = SimpleNamespace(action="step", unit="historical", phase="act")
                with patch.object(events, "append_event", fail_on_phase):
                    try:
                        cmd_loop(args, host_root=self.root, write_json=lambda result, **kw: output.append(result))
                    except SystemExit as exc:
                        self.assertEqual(exc.code, 2)
                self.assertEqual(len(output), 1)
                detail = output[0]["details"]
                reopening = detail["reopening"]
                version = unit["loop_state"]["cas_version"]
                self.assertTrue(reopening["state_committed"])
                self.assertEqual((reopening["from_cas_version"], reopening["new_cas_version"]), (version, version + 1))
                self.assertTrue(detail["state_committed"])
                self.assertEqual((detail["from_cas_version"], detail["new_cas_version"]), (version + 1, version + 2))
                self.assertEqual(self.state("historical")["loop_state"]["cas_version"], version + 2)
                audit = [json.loads(line) for line in log.read_bytes()[len(original):].splitlines()]
                self.assertEqual([r["event_type"] for r in reopening["events"]], ["wip_admit", "phase_enter"])
                self.assertEqual([r["event_id"] for r in reopening["events"]], [e["event_id"] for e in audit[:2]])
                self.assertEqual([r["event_type"] for r in detail["events"]], ["phase_transition"])
                receipt = detail["events"][0]
                self.assertEqual(receipt["status"], "confirmed" if persisted else "unconfirmed")
                self.assertIn("phase append reported failure", receipt["error"])
                self.assertEqual([r["event_id"] for r in audit[2:]], [receipt["event_id"]] if persisted else [])
                recovery = loop_workflow.loop_paro_engine.recover_state(path, log)
                self.assertEqual([r["event_type"] for r in recovery.synthetic_events], [] if persisted else ["phase_recovery"])

    def _acceptance_probe(self, uid="probe", *, dependencies=(), challenger=False):
        script = self.root / "actual-check.py"
        script.write_text(
            "import json, pathlib, subprocess, sys\n"
            "root = pathlib.Path.cwd()\n"
            "state = json.loads((root / '.governance/flow-unit-runtime.json').read_bytes())\n"
            "unit = next(u for u in state['flow_units'] if u['flow_unit_id'] == sys.argv[1])\n"
            "report = {'cas': unit['loop_state']['cas_version']}\n"
            "if len(sys.argv) > 2:\n"
            "    run = subprocess.run([sys.executable, '-B', sys.argv[2], '--project-root', str(root), "
            "'loop', 'step', '--unit', 'rival', '--phase', 'act'], capture_output=True, timeout=15)\n"
            "    report['challenger'] = run.returncode\n"
            "(root / 'command-marker.json').write_text(json.dumps(report))\n"
            "print('certified')\n", encoding="utf-8")
        command = [sys.executable, "-B", script.name, uid]
        if challenger:
            command.append(str(INFRA / "verify_workflow.py"))
        return self.start(uid, "inner", check_command=command, expect_output="certified", dependencies=dependencies)

    def test_verify_owns_its_slot_before_executing_the_declared_command(self):
        # FIX-708 R7 (design §7 L2, DEC-639/P11): the default line no longer
        # denies; keep the no-slot refusal under a project override (项目覆盖).
        (self.root / ".governance").mkdir(parents=True, exist_ok=True)
        (self.root / ".governance" / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"inner": 5}, "history": []}), encoding="utf-8")
        self._acceptance_probe(challenger=True)
        self.start("rival", "inner")
        for i in range(5):
            self.start(f"busy-{i}", "inner")
            loop_workflow.step(self.root, f"busy-{i}", "act")
        path = loop_workflow.runtime_path(self.root)
        original = path.read_bytes()
        denied = self.cli("loop", "verify", "--unit", "probe", ok=False)
        self.assertIn("busy-4", denied["error"])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.root / "command-marker.json").exists())
        self.assertFalse((path.parent / "loop-evidence").exists())
        self.assertNotIn("error", self.review("busy-0", "BLOCKED"))
        self.assertEqual(self.cli("loop", "verify", "--unit", "probe")["decision"], "exit")
        witness = json.loads((self.root / "command-marker.json").read_bytes())
        self.assertGreater(witness["cas"], 0)
        self.assertEqual(witness["challenger"], 2)
        self.assertEqual(self.state("rival")["loop_state"]["cas_version"], 0)

    def test_accept_validates_the_product_and_replay_before_writing_an_observation(self):
        from tests.test_loop_alignment import OutcomeWorkflowTest
        product = OutcomeWorkflowTest()
        product.setUp()
        self.addCleanup(product.doCleanups)
        self.root = product.root
        product.start()
        # FIX-708 R7 (design §7 L2, DEC-639/P11): the default line no longer
        # denies; keep the two-slot middle refusal under a project override (项目覆盖).
        (self.root / ".governance" / "loop-wip-budget.json").write_text(
            json.dumps({"schema_version": 1, "budgets": {"middle": 2}, "history": []}), encoding="utf-8")
        for uid in ("busy-0", "busy-1"):
            self.start(uid, "middle")
            loop_workflow.step(self.root, uid, "act")
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        before, journal = path.read_bytes(), log.read_bytes()
        self.assertIn("delivery", self.cli("loop", "accept", "--unit", "invoice", ok=False)["error"])
        self.assertEqual((path.read_bytes(), log.read_bytes()), (before, journal))
        for key in product.labels:
            product.observation(key, "PASS", "Observed " + key + " in the released product.")
        self.assertIn("busy-1", self.cli("loop", "accept", "--unit", "invoice", ok=False)["error"])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((path.parent / "loop-evidence").exists())
        self.assertNotIn("error", self.review("busy-0", "BLOCKED"))
        self.assertEqual(self.cli("loop", "accept", "--unit", "invoice")["decision"], "exit")
        self.start("replacement", "middle")
        loop_workflow.step(self.root, "replacement", "act")
        before, journal = path.read_bytes(), log.read_bytes()
        self.assertTrue(self.cli("loop", "accept", "--unit", "invoice")["replayed"])
        self.assertEqual((path.read_bytes(), log.read_bytes()), (before, journal))

    def test_dormant_acceptance_preflight_and_first_work_are_atomic(self):
        from unittest.mock import patch
        self.start("prerequisite", "inner")
        self._acceptance_probe(dependencies=["prerequisite"])
        self.start("invalid", "inner", dependencies=["prerequisite"])
        self.assertNotIn("error", self.review("prerequisite", "APPROVED"))
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        before, journal = path.read_bytes(), log.read_bytes()
        for command in ("verify", "accept"):
            self.assertIn("error", self.cli("loop", command, "--unit", "invalid", ok=False))
            self.assertEqual((path.read_bytes(), log.read_bytes()), (before, journal))
        writer = loop_workflow.loop_paro_engine._atomic_replace_bytes
        versions = []
        def observe_published(target, data):
            writer(target, data)
            if target == path:
                versions.append(self.state("probe")["loop_state"].get("cas_version"))
        with patch.object(loop_workflow.loop_paro_engine, "_atomic_replace_bytes", observe_published):
            self.assertEqual(loop_workflow.verify_command(self.root, "probe")["decision"], "exit")
        self.assertEqual(versions[0], 1)
        self.assertNotIn(0, versions)
        self.assertEqual(versions[-1], self.state("probe")["loop_state"]["cas_version"])
        suffix = [json.loads(row) for row in log.read_bytes()[len(journal):].splitlines()]
        self.assertEqual(sum(row["event_type"] == "wip_admit" for row in suffix), 1)
        self.assertEqual([row["cas_version"] for row in suffix if row["event_type"] == "phase_enter"], [0])
        self.assertEqual(json.loads((self.root / "command-marker.json").read_bytes())["cas"], 1)
        from checks.flow_unit_runtime_v2 import validate_loop_runtime_v2_with_transitions
        self.assertEqual(validate_loop_runtime_v2_with_transitions(json.loads(path.read_bytes()), log), [])

    def test_acceptance_revalidates_witness_evidence_in_its_commit_snapshot(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from tests.test_loop_alignment import OutcomeWorkflowTest
        product = OutcomeWorkflowTest()
        product.setUp()
        self.addCleanup(product.doCleanups)
        self.root = product.root
        product.start()
        for key in product.labels:
            product.observation(key, "PASS", "Independent acceptance of " + key)
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        before, journal = path.read_bytes(), log.read_bytes()
        lock = loop_workflow.loop_paro_engine._commit_lock
        changed = []
        @contextmanager
        def change_before_commit(runtime):
            if not changed:
                changed.append(True)
                subprocess.run([sys.executable, "-I", "-B", "-c",
                                "from pathlib import Path; Path('open.log').write_text('new observation')"],
                               cwd=self.root, check=True, capture_output=True, timeout=15)
            with lock(runtime):
                yield
        with patch.object(loop_workflow.loop_paro_engine, "_commit_lock", change_before_commit):
            with self.assertRaises(ValueError):
                loop_workflow.accept_delivery(self.root, "invoice", ordinary_only=True)
        self.assertEqual((path.read_bytes(), log.read_bytes()), (before, journal))
        self.assertFalse((path.parent / "loop-evidence").exists())

    def test_first_acceptance_diagnoses_failed_commits_and_audits_before_external_work(self):
        from unittest.mock import patch
        from cli_diagnostics import Refusal
        self.start("dep", "inner")
        self._acceptance_probe(dependencies=["dep"])
        self.assertNotIn("error", self.review("dep", "APPROVED"))
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        original, journal = path.read_bytes(), log.read_bytes()
        engine = loop_workflow.loop_paro_engine
        writer, append = engine._atomic_replace_bytes, loop_workflow.loop_event_log.append_event
        for fault in ("write-before", "write-after", "write-unknown", "enter", "admit-before", "admit-after", "act"):
            with self.subTest(fault=fault):
                path.write_bytes(original)
                log.write_bytes(journal)
                def replace(target, data):
                    if fault == "write-before":
                        raise OSError("replacement failed")
                    if fault == "write-unknown":
                        target.write_bytes(b"unreadable")
                        raise OSError("replacement failed")
                    writer(target, data)
                    if fault == "write-after":
                        raise OSError("replacement failed")
                def audit(event, **kwargs):
                    kind = event["event_type"]
                    damaged = ((kind == "phase_enter" and fault == "enter") or
                               (kind == "wip_admit" and fault.startswith("admit")) or
                               (kind == "phase_transition" and fault == "act"))
                    if not damaged or fault == "admit-after":
                        append(event, **kwargs)
                    if damaged:
                        raise OSError("event append failed")
                with patch.object(engine, "_atomic_replace_bytes", replace), patch.object(
                        loop_workflow.loop_event_log, "append_event", audit), self.assertRaises(Refusal) as failure:
                    loop_workflow.verify_command(self.root, "probe")
                detail = failure.exception.details
                expected = {"write-before": False, "write-unknown": None}.get(fault, True)
                self.assertIs(detail["state_committed"], expected)
                self.assertIsNone(detail["from_cas_version"])
                self.assertEqual(detail["candidate_cas_version"], 1)
                self.assertFalse((self.root / "command-marker.json").exists())
                self.assertFalse((path.parent / "loop-evidence").exists())
                if expected:
                    self.assertEqual(self.state("probe")["loop_state"]["cas_version"], 1)
                    seen = {json.loads(b)["event_id"] for b in log.read_bytes()[len(journal):].splitlines()}
                    self.assertEqual(sorted(r["event_type"] for r in detail["events"]),
                                     ["phase_enter", "phase_transition", "wip_admit"])
                    for receipt in detail["events"]:
                        self.assertEqual(receipt["status"] == "confirmed", receipt["event_id"] in seen)
                else:
                    self.assertEqual(detail["events"], [])
                    self.assertEqual(log.read_bytes(), journal)
                    self.assertEqual(path.read_bytes(), original if expected is False else b"unreadable")

    def test_acceptance_gate_preserves_a_competing_withdrawal(self):
        from unittest.mock import patch
        from tests.test_loop_alignment import OutcomeWorkflowTest

        self._acceptance_probe()
        product = OutcomeWorkflowTest()
        product.setUp()
        self.addCleanup(product.doCleanups)
        product.start()
        for key in product.labels:
            product.observation(key, "PASS", "Observed " + key + " in the delivered product.")

        for root, uid, acceptance in (
            (self.root, "probe", loop_workflow.verify_command),
            (product.root, "invoice", loop_workflow.accept_delivery),
        ):
            with self.subTest(unit=uid):
                path = loop_workflow.runtime_path(root)
                log = path.with_name("loop-event-log.jsonl")
                engine = loop_workflow.loop_paro_engine
                transition = engine.apply_transition
                competitor = {}

                def compete(unit_id, phase, event=None, **options):
                    if phase == engine.EXIT and not competitor:
                        self.assertEqual(unit_id, uid)
                        result = transition(unit_id, engine.WITHDRAWN, runtime_file=path, event_log=True)
                        self.assertTrue(result.success, result.reason)
                        competitor.update(runtime=path.read_bytes(), journal=log.read_bytes())
                    return transition(unit_id, phase, event, **options)

                with patch.object(engine, "apply_transition", side_effect=compete), self.assertRaises(ValueError):
                    acceptance(root, uid)
                self.assertEqual(path.read_bytes(), competitor["runtime"])
                self.assertEqual(log.read_bytes(), competitor["journal"])
                withdrawn = loop_workflow._unit(json.loads(path.read_bytes()), uid)
                self.assertEqual(withdrawn["runtime_status"], "withdrawn")
                self.assertFalse(withdrawn.get("gate_history"))

    def test_verify_does_not_apply_old_evidence_to_another_reflect_round(self):
        from unittest.mock import patch
        from checks.loop_receipts import receipt_issues

        self.start("probe", "inner", check_command=[sys.executable, "-c", "print('wrong')"],
                   expect_output="expected")
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        gate = loop_workflow.process_gate_result
        engine = loop_workflow.loop_paro_engine
        competitor = {}

        def advance_then_finish(unit_id, gate_id, verdict, **kwargs):
            # Another native writer legitimately consumes this failed observation first.
            first = gate(unit_id, gate_id, verdict, **kwargs)
            self.assertTrue(first.success, first.reason)
            for phase in (engine.ACT, engine.OBSERVE, engine.REFLECT):
                step = engine.apply_transition(unit_id, phase, runtime_file=path, event_log=True)
                self.assertTrue(step.success, step.reason)
            self.assertEqual(receipt_issues(self.root), [])
            competitor.update(runtime=path.read_bytes(), journal=log.read_bytes())
            return gate(unit_id, gate_id, verdict, **kwargs)

        with patch.object(loop_workflow, "process_gate_result", side_effect=advance_then_finish):
            with self.assertRaises(ValueError):
                loop_workflow.verify_command(self.root, "probe")
        self.assertEqual(path.read_bytes(), competitor["runtime"])
        self.assertEqual(log.read_bytes(), competitor["journal"])
        self.assertEqual(len(self.state("probe")["gate_history"]), 1)

    def test_acceptance_gate_preserves_write_errors_and_each_event_receipt(self):
        from unittest.mock import patch
        from cli_diagnostics import Refusal
        self._acceptance_probe()
        path = loop_workflow.runtime_path(self.root)
        log = path.with_name("loop-event-log.jsonl")
        runtime, journal = path.read_bytes(), log.read_bytes()
        engine = loop_workflow.loop_paro_engine
        writer, append = engine._atomic_replace_bytes, loop_workflow.loop_event_log.append_event
        for fault in ("write-before", "write-after", "result-before", "result-after", "both-events"):
            with self.subTest(fault=fault):
                path.write_bytes(runtime)
                log.write_bytes(journal)
                def replace(target, data):
                    gate = target == path and bool(loop_workflow._unit(json.loads(data), "probe").get("gate_history"))
                    if gate and fault == "write-before":
                        raise OSError("gate replacement failed")
                    writer(target, data)
                    if gate and fault == "write-after":
                        raise OSError("gate replacement failed")
                def audit(event, **kwargs):
                    kind = event["event_type"]
                    failure = ((kind == "gate_result" and fault.startswith("result-"))
                               or (fault == "both-events" and kind in ("gate_result", "loop_exit")))
                    if not failure or fault == "result-after":
                        append(event, **kwargs)
                    if failure:
                        raise OSError("gate append failed")
                with patch.object(engine, "_atomic_replace_bytes", replace), patch.object(
                        loop_workflow.loop_event_log, "append_event", audit), self.assertRaises(Refusal) as failed:
                    loop_workflow.verify_command(self.root, "probe")
                detail = failed.exception.details
                self.assertTrue(detail["first_work"]["state_committed"])
                committed = fault != "write-before"
                self.assertIs(detail["state_committed"], committed)
                self.assertEqual(self.state("probe")["runtime_status"] == "completed", committed)
                if fault.startswith("write-"):
                    self.assertIn("gate replacement failed", detail["write_error"])
                self.assertEqual([r["event_type"] for r in detail["events"]],
                                 ["gate_result", "loop_exit"] if committed else [])
                ids = {json.loads(row)["event_id"] for row in log.read_bytes()[len(journal):].splitlines()}
                for receipt in detail["events"]:
                    self.assertEqual(receipt["status"] == "confirmed", receipt["event_id"] in ids)
                    expected_error = fault == "both-events" or (fault.startswith("result-") and receipt["event_type"] == "gate_result")
                    self.assertEqual("error" in receipt, expected_error)

    def test_g1_escalation_requires_observed_resolution_and_new_review(self):
        loop_workflow.start(self.root, unit_id="init", tier="setup", gate="G1",
                            goal="Authorize the work", acceptance="The project sponsor authorizes the scope")
        self.assertNotIn("error", self.review("init", "NEEDS_CHANGE"))
        self.assertEqual("blocked", self.state("init")["runtime_status"])
        (self.root / "resolution.md").write_text("Sponsor adjusted the agreed scope.", encoding="utf-8")
        recovered = self.cli("loop", "resume", "--unit", "init", "--evidence", "resolution.md", "--actor", "sponsor")
        self.assertEqual(("active", "pending"), (recovered["runtime_status"], recovered["gate_state"]["status"]))
        self.assertNotIn("error", self.review("init", "APPROVED"))
        with self.assertRaisesRegex(ValueError, "one-time"):
            loop_workflow.start(self.root, unit_id="other", tier="setup", gate="G1",
                                goal="Second request", acceptance="Scope authorization")

    def test_fuse_trip_then_resume_returns_the_unit_to_plan(self):
        """FIX-690 K3 (redo-k2.r5 §2.3, §5.3 item 2, first half).

        A loop fuse still blocks the unit and records ``fuse_trip``; the next
        local step is ``loop resume`` (after the path-switch record), which
        returns the unit to active/plan. The <=10-minute blocked bound is
        guaranteed by that execution order — no timer check is added — so this
        test pins the order: the resume's ``phase_enter(plan)`` event comes
        after the ``fuse_trip`` event.

        FIX-690 KI2 (K3 review N-6, design §2.3): the resume preserves the
        accumulated record (gate_history, both last_result fields,
        round_evidence, return_to, fuse.max_rounds) and the loop continues —
        one more gate result after the recovery enters the next round instead
        of being refused or re-tripping.
        """
        unit = "fused"
        loop_workflow.start(self.root, unit_id=unit, tier="setup", gate="G2",
                            goal="Deliver " + unit,
                            acceptance="The specified behavior is observed")
        # setup max_rounds=2: failures at counts 0,1,2 iterate; the fourth
        # failure sees loop_count=3 > 2 and trips the fuse.
        for _ in range(4):
            self.assertNotIn("error", self.review(unit, "NEEDS_CHANGE"))
        blocked = self.state(unit)
        self.assertEqual("blocked", blocked["runtime_status"])
        self.assertTrue(blocked["loop_state"]["fuse"]["tripped"])
        self.assertEqual("blocked", blocked["gate_state"]["status"])
        action = self.cli("loop", "status", "--unit", unit, "--json")["next_action"]
        self.assertIn("do not ask the user", action)
        self.assertIn("path-switch", action)
        self.assertIn("loop resume", action)
        self.assertNotIn("Resolve the escalation", action)
        # The resident bootstrap projection clips next_action at 100 chars;
        # the two required actions must survive that bound.
        self.assertIn("do not ask the user", action[:100])
        self.assertIn("path switch", action[:100])
        self.assertIn("loop resume", action[:100])

        (self.root / "resolution.md").write_text(
            "Registered the path switch for this review line; resuming the same gate.",
            encoding="utf-8")
        resumed = self.cli("loop", "resume", "--unit", unit, "--evidence", "resolution.md",
                           "--actor", "coordinator")
        self.assertEqual(("active", "pending"),
                         (resumed["runtime_status"], resumed["gate_state"]["status"]))
        self.assertFalse(resumed["loop_state"]["fuse"]["tripped"])
        self.assertEqual("plan", resumed["loop_state"]["agent_phase"])
        self.assertEqual(0, resumed["loop_state"]["loop_count"])

        # K3 review N-6 (FIX-690 KI2): design §2.3 says the resume RESETS the
        # counters but PRESERVES the accumulated record — gate history, both
        # last-result fields, round evidence, return_to and the fuse's
        # max_rounds. The old test pinned only the reset values.
        # KI2-N1 (integration small batch 2 note 1): ``return_to`` lives in
        # ``loop_state`` (the reader reads it there), not at the unit top
        # level; this fixture is a setup-G2 fuse resume and writes no
        # rework frames, so the field is empty — pin that emptiness instead
        # of comparing two absent top-level keys. The two last-result fields
        # get the non-empty guards they were missing.
        self.assertEqual(resumed["gate_history"], blocked["gate_history"])
        self.assertTrue(resumed["gate_state"]["last_result"])
        self.assertEqual(resumed["gate_state"]["last_result"],
                         blocked["gate_state"]["last_result"])
        self.assertTrue(resumed["loop_state"]["last_gate_result"])
        self.assertEqual(resumed["loop_state"]["last_gate_result"],
                         blocked["loop_state"]["last_gate_result"])
        self.assertEqual(resumed["loop_state"]["round_evidence"],
                         blocked["loop_state"]["round_evidence"])
        self.assertEqual([], resumed["loop_state"].get("return_to", []))
        self.assertEqual(resumed["loop_state"].get("return_to"),
                         blocked["loop_state"].get("return_to"))
        self.assertEqual(resumed["loop_state"]["fuse"]["max_rounds"],
                         blocked["loop_state"]["fuse"]["max_rounds"])
        self.assertTrue(resumed["gate_history"])
        self.assertTrue(resumed["loop_state"]["round_evidence"])

        log = self.root / ".governance" / "loop-event-log.jsonl"
        events = [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()]
        fuse_at = next(index for index, event in enumerate(events)
                       if event.get("unit_id") == unit and event["event_type"] == "fuse_trip")
        resume_at = next(index for index, event in enumerate(events)
                         if index > fuse_at and event.get("unit_id") == unit
                         and event["event_type"] == "phase_enter" and event.get("to_phase") == "plan")
        self.assertLess(fuse_at, resume_at,
                        "the fuse_trip event must precede the resume's phase_enter(plan)")

        # K3 review N-6 (FIX-690 KI2): the loop continues after the recovery
        # — one more gate result is accepted and enters round 1 of the same
        # gate (no refusal, no immediate re-trip).
        after = self.review(unit, "NEEDS_CHANGE")
        self.assertNotIn("error", after)
        continuing = self.state(unit)
        self.assertEqual("active", continuing["runtime_status"])
        self.assertEqual("plan", continuing["loop_state"]["agent_phase"])
        self.assertEqual(1, continuing["loop_state"]["loop_count"])
        self.assertFalse(continuing["loop_state"]["fuse"]["tripped"])
        self.assertEqual(len(resumed["gate_history"]) + 1,
                         len(continuing["gate_history"]))

    def test_fuse_hint_names_the_complete_command_shapes(self):
        # KI1 item 1 (K5R/K2 merge N-1, N-2, N-3): the old hint printed a
        # goal-line command without --line-key/--unresolved-findings/
        # trigger_review= and a bare "Task-only line: evidence-append" — all
        # refused when executed. Both channels now carry their full shapes,
        # the route rule, and the do-not-resume-after-a-refusal sentence.
        # FIX-690 MK6R M1: the task-level channel also names --artifacts and
        # the description's 目标对齐： skeleton (the real writer refuses a
        # description without it); the shapes are the canonical constants
        # pinned against the docs by the reconciliation test below.
        unit = "fuse-hint"
        loop_workflow.start(self.root, unit_id=unit, tier="setup", gate="G2",
                            goal="Deliver " + unit,
                            acceptance="The specified behavior is observed")
        for _ in range(4):
            self.assertNotIn("error", self.review(unit, "NEEDS_CHANGE"))
        action = self.cli("loop", "status", "--unit", unit, "--json")["next_action"]
        for fragment in (
                "--line-key <task>:<gate>", "--idea",
                "--unresolved-findings", "trigger_id=<trigger-id>",
                "trigger_review=<REVIEW-{task}-R{n}>",
                "--path-trigger-id", "--path-trigger-review",
                "--path-switch-type", "--path-unresolved-findings",
                "--path-line record_only", "任务级线", "do not resume"):
            self.assertIn(fragment, action)
        # KI1 item 5 / KI2 item 8: the task-level command names the
        # evidence-append base required fields too (the five --path-* alone
        # would be refused), and the goal-line guidance is relaxed to "at its
        # limit" — a marker only discloses/accelerates; the entry verifies
        # the limit round against the ledger without one (design §2.2).
        for fragment in ("--task <task-id>", "--description", "--basis",
                         "--artifacts", "base required fields", "目标对齐："):
            self.assertIn(fragment, action)
        self.assertNotIn("at its limit and carries a marker", action)
        self.assertNotIn("Task-only line", action)
        # MK6R-M3 (P11): the goal line requires a usable goal artifact and an
        # enabled bridge — "at its limit" alone is NOT the route condition.
        # The previous assertion pinned the unconditional route as correct;
        # it encoded an incomplete assumption and is replaced here.
        self.assertIn("has a usable goal line", action)
        self.assertIn("RUNNING goal artifact", action)
        self.assertIn("bridge disabled", action)
        self.assertIn("no usable goal line", action)
        # The resident projection clips next_action at 100 characters; both
        # required actions must survive that bound (MK6R M1 keeps the
        # sentence order, so the commands never push it out).
        self.assertIn("run loop resume", action[:100])

    def test_fuse_hint_commands_match_the_canonical_shapes(self):
        """FIX-690 MK6R M1: one source for the two command shapes.

        The fuse hint, ``infra/TOOLS.md`` TOOL-058 and
        ``references/behavior-protocol.md`` M7.4 4.6 must not drift; any
        hand-written command missing a required field goes red here.
        """
        from governance_readers import (GOAL_PATH_SWITCH_COMMAND,
                                        TASK_PATH_SWITCH_COMMAND)

        protocol = (INFRA.parent / "references" /
                    "behavior-protocol.md").read_text(encoding="utf-8")
        tools = (INFRA / "TOOLS.md").read_text(encoding="utf-8")
        for command in (TASK_PATH_SWITCH_COMMAND, GOAL_PATH_SWITCH_COMMAND):
            self.assertIn(command, protocol)
            self.assertIn(command, tools)

    def test_task_level_hint_command_parses_and_registers(self):
        """FIX-690 MK6R M1 (DEC-592 (1), DEC-638, DEC-640, P11).

        Replace the placeholders in the hint's task-level command with real
        data: the result must pass the REAL argparse parser (the same
        parser the CLI wires) and register through the REAL entry — a new
        ``换路径`` row on the task line. The counter-examples keep the base
        requirements: no ``--artifacts`` is an argparse error, and a
        description without ``目标对齐：`` is refused by the writer.
        """
        from governance_readers import TASK_PATH_SWITCH_COMMAND

        unit = "MKROW-690"  # a task-shaped id: the same task registers and recovers
        loop_workflow.start(self.root, unit_id=unit, tier="setup", gate="G2",
                            goal="Deliver " + unit,
                            acceptance="The specified behavior is observed")
        records = [self.review(unit, "NEEDS_CHANGE") for _ in range(4)]
        for record in records:
            self.assertNotIn("error", record)
        action = self.cli("loop", "status", "--unit", unit, "--json")["next_action"]
        start = action.index(TASK_PATH_SWITCH_COMMAND)
        command = action[start:start + len(TASK_PATH_SWITCH_COMMAND)]
        review_id = records[-1]["review_id"]
        description = ("换路径登记；目标对齐：以新的审查路径继续验证同一验收标准，"
                       "不停止等待用户，恢复后保留既有复审义务。")
        substitutions = {
            "<task-id>": unit,
            "<change note; 目标对齐：<at least 30 chars>>": description,
            "<fact basis>": review_id + " 到限回执",
            "<artifacts>": "-",
            "<trigger-id>": review_id,
            "<REVIEW-{task}-R{n}>": review_id,
            "<menu-id>": "narrow-step",
            "<unresolved finding>": "The reviewed step is still failing",
        }
        argv = [substitutions.get(token, token) for token in shlex.split(command)]

        def run(extra_args, *, expect_zero):
            proc = subprocess.run(
                [sys.executable, "-X", "utf8",
                 str(INFRA / "verify_workflow.py"),
                 "--project-root", str(self.root), *extra_args],
                cwd=self.root, capture_output=True, encoding="utf-8")
            if expect_zero:
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            else:
                self.assertNotEqual(0, proc.returncode, proc.stdout + proc.stderr)
            return proc

        run(argv, expect_zero=True)
        log = (self.root / ".governance" / "evidence-log.md").read_text(
            encoding="utf-8")
        self.assertIn("| MKROW-690 | 换路径 |", log)
        self.assertIn("path-switch evidence:", log)
        # MK6R3-N1: the LANDED row's machine fields must equal the last
        # receipt, not just the substituted placeholder.
        self.assertIn("trigger_review={0}".format(review_id), log)
        self.assertIn("trigger_id={0}".format(review_id), log)

        # Counter-example 1: --artifacts stays an argparse-required field.
        missing = list(argv)
        index = missing.index("--artifacts")
        del missing[index:index + 2]
        proc = run(missing, expect_zero=False)
        self.assertIn("--artifacts", proc.stderr)

        # Counter-example 2: a description without 目标对齐： is refused by
        # the real registration entry (Check 16 skeleton mirror).
        broken = list(argv)
        broken[broken.index("--description") + 1] = "换路径登记但描述缺少必填字段"
        proc = run(broken, expect_zero=False)
        self.assertIn("目标对齐", proc.stdout + proc.stderr)

    def test_double_limit_makes_no_user_parking_and_keeps_the_obligation(self):
        """FIX-690 MK6R M2 (DEC-592 (1), DEC-638, DEC-640, P11).

        One NEEDS_CHANGE receipt both reaches the review path window limit
        and trips the unit's loop fuse, with no user decision pending. The
        protocol no longer routes this to M5.6's observation receipt: no
        ``--awaiting-user`` flag, no BLOCKED observation row and no question
        sheet appear, and the resume keeps the existing re-review
        obligation.
        """
        from authority_ledger import LedgerWriter, obligation_key

        unit = "MKROW-690"  # task-shaped: the task-level row registers for it
        loop_workflow.start(self.root, unit_id=unit, tier="setup", gate="G2",
                            goal="Deliver " + unit,
                            acceptance="The specified behavior is observed")
        records = [self.review(unit, "NEEDS_CHANGE") for _ in range(4)]
        last = records[-1]
        self.assertNotIn("error", last, last)
        self.assertNotIn("awaiting_user", last)
        # MK6R-N2: the key exists on the pre-limit warning too; check this is
        # the ACTUAL limit branch, then execute the final output's command.
        guidance = last["next_round_guidance"]
        self.assertIn("the limit is reached", guidance)
        self.assertNotIn("last permitted rework round", guidance)
        blocked = self.state(unit)
        self.assertEqual("blocked", blocked["runtime_status"])
        self.assertTrue(blocked["loop_state"]["fuse"]["tripped"])

        gov = self.root / ".governance"
        evidence = (gov / "evidence-log.md").read_text(encoding="utf-8")
        self.assertNotIn("awaiting_user", evidence)
        rows = [line for line in evidence.splitlines()
                if line.startswith("| REVIEW-")]
        self.assertTrue(rows)
        self.assertFalse([line for line in rows if "BLOCKED" in line])
        questions = gov / "pending-questions.json"
        if questions.exists():
            payload = json.loads(questions.read_text(encoding="utf-8"))
            self.assertFalse(payload.get("questions") or payload.get("items"))

        obligations = [obligation_key(item) for item in
                       LedgerWriter(gov).state["open_recheck_obligations"]]
        self.assertTrue(obligations)
        # MK6R-N2: register ONE real path switch from the final output, for
        # the same task that was fused (no goal artifact -> task-level exit).
        review_id = last["review_id"]
        substitutions = {
            "<trigger-id>": review_id,
            "<REVIEW-{task}-R{n}>": review_id,
            "<change note; 目标对齐：<at least 30 chars>>":
                "换路径登记；目标对齐：以新的审查路径继续验证同一验收标准，"
                "不停止等待用户，恢复后保留既有复审义务。",
            "<fact basis>": review_id + " 到限回执",
            "<artifacts>": "-",
            "<menu-id>": "narrow-step",
            "<unresolved finding>": "The reviewed step is still failing",
        }
        argv = []
        for token in shlex.split(guidance[guidance.index("evidence-append"):
                                          guidance.index("; do not stop")]):
            for key, value in substitutions.items():
                token = token.replace(key, value)
            argv.append(token)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8",
             str(INFRA / "verify_workflow.py"),
             "--project-root", str(self.root), *argv],
            cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        log = (gov / "evidence-log.md").read_text(encoding="utf-8")
        path_rows = [line for line in log.splitlines()
                     if line.startswith("| EVD-") and
                     "| {0} | 换路径 |".format(unit) in line]
        self.assertEqual(1, len(path_rows), path_rows)
        # MK6R3-N1: the landed machine fields equal the last receipt.
        self.assertIn("trigger_review={0}".format(review_id), path_rows[0])
        self.assertIn("trigger_id={0}".format(review_id), path_rows[0])
        (self.root / "resolution.md").write_text(
            "Registered the path switch for this review line; resuming the "
            "same gate.", encoding="utf-8")
        resumed = self.cli("loop", "resume", "--unit", unit,
                           "--evidence", "resolution.md", "--actor", "coordinator")
        self.assertEqual("active", resumed["runtime_status"])
        self.assertEqual(obligations,
                         [obligation_key(item) for item in
                          LedgerWriter(gov).state["open_recheck_obligations"]])

        # The protocol sentence is the defect this case guards: N-10 must
        # not route a double limit to M5.6 step 4's observation receipt.
        protocol = (INFRA.parent / "references" /
                    "behavior-protocol.md").read_text(encoding="utf-8")
        self.assertNotIn("适用 M5.6「停放怎么落」第 4 条的观察回执", protocol)
        self.assertIn("同一触发只登记一次有效换路径", protocol)

    def test_legacy_escalated_status_hint_covers_both_sides(self):
        # KI1 item 3 / KI2 item 8: no current writer produces gate_status
        # "escalated" (the gate processor maps every escalate decision to
        # "blocked"); only old data carries it.  For a blocked old record the
        # hint says so (at the END, so the first 100 characters keep both
        # actions) and the resume command works.  For a non-blocked old
        # record the branch is DEFENSIVE: the runtime validator judges the
        # combination invalid (an escalated gate requires a blocked unit), so
        # the text is one truthful repair pointer — no command resume would
        # refuse.
        from governance_readers import _pending_unit_action

        unit = {
            "flow_unit_id": "legacy", "runtime_status": "blocked",
            "loop_state": {"fuse": {"tripped": False}, "active_loop": True},
            "gate_state": {"status": "escalated"}, "blockers": [],
            "dependencies": [], "open_children": [],
        }
        action = _pending_unit_action(unit, [], [])
        self.assertIn("Legacy escalated status: treat it as blocked", action)
        self.assertTrue(action.endswith(
            "Legacy escalated status: treat it as blocked."), action)
        self.assertIn("loop resume --unit legacy", action)
        self.assertIn("run loop resume", action[:100])
        legacy = {**unit, "runtime_status": "escalated"}
        action = _pending_unit_action(legacy, [], [])
        self.assertIn("the loop runtime validator judges this record invalid",
                      action)
        self.assertNotIn("Resume: loop resume --unit legacy", action)

    def test_fuse_hint_goal_line_flow_runs_without_a_refusal(self):
        # KI1 item 1: the review line is at its limit WITH a marker, so the
        # hint's goal line is the channel that works: register the line-level
        # path switch, resume, then send the next review/gate result — no
        # step is refused.
        import goal_bridge as gb

        gov = self.root / ".governance"
        task = "FIX-690"
        gb.record_execution("goal-x", rounds=1, task_ref=task,
                            governance_dir=gov)
        gb.write_checkpoint("goal-x", task_ref=task, governance_dir=gov)
        loop_workflow.start(self.root, unit_id=task, tier="setup", gate="G2",
                            goal="Deliver the fused line",
                            acceptance="The specified behavior is observed")
        for _ in range(4):
            self.assertNotIn("error", self.review(task, "NEEDS_CHANGE"))
        artifact = json.loads(
            (gov / "goal-bridge" / "goal-x.json").read_text(encoding="utf-8"))
        marker = artifact["path_state"]["line_pending"][task + ":G2"]
        action = self.cli("loop", "status", "--unit", task, "--json")["next_action"]
        self.assertIn("Goal line (目标线)", action)
        registered = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow the failing step",
            stagnation_evidence=(
                "observed the same failure trigger_id={0} "
                "trigger_review={1}".format(marker["trigger_id"],
                                            marker["trigger_review"])),
            unresolved_findings="The reviewed step still fails",
            line_key=task + ":G2", governance_dir=gov)
        self.assertFalse(registered.get("error"), registered)
        (self.root / "resolution.md").write_text(
            "Registered the path switch for this review line.",
            encoding="utf-8")
        resumed = loop_workflow.resume(
            self.root, task, "resolution.md", "coordinator")
        self.assertEqual(("active", "pending"),
                         (resumed["runtime_status"],
                          resumed["gate_state"]["status"]))
        next_round = self.review(task, "NEEDS_CHANGE")
        self.assertNotIn("error", next_round)
        unit = self.state(task)
        self.assertEqual("active", unit["runtime_status"])
        self.assertFalse(unit["loop_state"]["fuse"]["tripped"])

    def test_fuse_hint_task_line_flow_runs_without_a_refusal(self):
        # KI1 item 1: the fuse trips while the review line is NOT at its
        # limit (the R3 limit marker was consumed by a goal-line switch;
        # R4..R6 add no new marker), so the task-level line is the working
        # channel: evidence-append --type 换路径 with the five --path-*
        # options, then resume and the next review.  No step is refused.
        import goal_bridge as gb
        import governance_store as gs

        gov = self.root / ".governance"
        task = "FIX-690"
        goal_text = ("目标对齐：任务级审查线的换路径登记与停放由同一套机器"
                     "校验把住，与项目目标（过程自动、到限不停下问用户）一致。")
        gb.record_execution("goal-x", rounds=1, task_ref=task,
                            governance_dir=gov)
        gb.write_checkpoint("goal-x", task_ref=task, governance_dir=gov)
        loop_workflow.start(self.root, unit_id=task, tier="inner", gate="G6",
                            goal="Deliver the fused line",
                            acceptance="The specified behavior is observed")
        for _ in range(4):
            self.assertNotIn("error", self.review(task, "NEEDS_CHANGE"))
        artifact = json.loads(
            (gov / "goal-bridge" / "goal-x.json").read_text(encoding="utf-8"))
        marker = artifact["path_state"]["line_pending"][task + ":G6"]
        consumed = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow the failing step",
            stagnation_evidence=(
                "observed the same failure trigger_id={0} "
                "trigger_review={1}".format(marker["trigger_id"],
                                            marker["trigger_review"])),
            unresolved_findings="The reviewed step still fails",
            line_key=task + ":G6", governance_dir=gov)
        self.assertFalse(consumed.get("error"), consumed)
        for _ in range(3):
            self.assertNotIn("error", self.review(task, "NEEDS_CHANGE"))
        unit = self.state(task)
        self.assertEqual("blocked", unit["runtime_status"])
        self.assertTrue(unit["loop_state"]["fuse"]["tripped"])
        artifact = json.loads(
            (gov / "goal-bridge" / "goal-x.json").read_text(encoding="utf-8"))
        self.assertNotIn(task + ":G6", artifact["path_state"]["line_pending"])
        self.assertNotIn(task + ":G6", artifact["path_state"]["line_parked"])
        action = self.cli("loop", "status", "--unit", task, "--json")["next_action"]
        self.assertIn("Task-level line (任务级线)", action)
        row = gs.evidence_append(
            task_id=task, evd_type="换路径",
            description=goal_text, basis="事实依据：按提示登记任务级线的换路径",
            artifacts="evidence-log.md", actor="coordinator",
            date="2026-12-19", gate="G6", conclusion="✅ 完成",
            governance_dir=gov, repo_root=self.root,
            path_trigger_id="loop-fuse-FIX-690",
            path_trigger_review="REVIEW-FIX-690-R6",
            path_switch_type="probe-prototype",
            path_unresolved_findings="The reviewed step still fails",
            path_line="record_only")
        self.assertFalse(row.get("error"), row)
        (self.root / "resolution.md").write_text(
            "Registered the task-level path switch for this review line.",
            encoding="utf-8")
        resumed = loop_workflow.resume(
            self.root, task, "resolution.md", "coordinator")
        self.assertEqual(("active", "pending"),
                         (resumed["runtime_status"],
                          resumed["gate_state"]["status"]))
        next_round = self.review(task, "NEEDS_CHANGE")
        self.assertNotIn("error", next_round)
        unit = self.state(task)
        self.assertEqual("active", unit["runtime_status"])
        self.assertFalse(unit["loop_state"]["fuse"]["tripped"])

    def test_inner_test_gate_reworks_then_returns_to_its_original_scope(self):
        unit = loop_workflow.start(self.root, unit_id="tested", tier="inner", gate="G7",
                                   goal="Validate the repair", acceptance="Replaying the witnessed defect succeeds")
        self.assertNotIn("title", unit)
        self.assertNotIn("decomposition_confirmed", loop_workflow._payload(loop_workflow.runtime_path(self.root)))
        for gate, verdict, next_gate in (("G7", "NEEDS_CHANGE", "G6"), ("G6", "APPROVED", "G7"),
                                         ("G7", "APPROVED", "G7")):
            self.assertNotIn("error", self.review("tested", verdict, gate=gate))
            self.assertEqual(next_gate, self.state("tested")["gate_state"]["gate_id"])
        self.assertEqual("completed", self.state("tested")["runtime_status"])

    def test_combined_wait_cycle_is_refused_without_mutation(self):
        self.start("P", "middle")
        self.start("B", "inner", dependencies=["P"])
        path = loop_workflow.runtime_path(self.root)
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "cyclic child/dependency"):
            self.start("C", "inner", parent="P", dependencies=["B"])
        self.assertEqual(original, path.read_bytes())

    def test_consumers_require_their_predecessors_actual_evidence(self):
        self.start("P", "middle")
        self.start("child", "inner", parent="P", check_command=[sys.executable, "-c", "print('actual')"], expect_output="actual")
        loop_workflow.verify_command(self.root, "child")
        self.assertNotIn("error", self.review("P", "APPROVED"))
        closed = self.state("child")
        receipt = self.root / ".governance" / closed["gate_history"][-1]["evidence_ref"]
        receipt.unlink()
        for kwargs in ({"dependencies": ["child"]}, {"after": "child"}):
            with self.assertRaisesRegex(ValueError, "completion evidence unavailable"):
                self.start("next", "inner", **kwargs)
        self.assertEqual("loop_gate_pending", self.review("P", "APPROVED")["code"])
        self.assertEqual("G7", self.state("P")["gate_state"]["gate_id"])

    def test_contradictory_gate_is_invalid_and_unchanged(self):
        self.start("live", "inner")
        path = loop_workflow.runtime_path(self.root)
        state = json.loads(path.read_bytes())
        state["flow_units"][0]["gate_state"]["status"] = "passed"
        path.write_text(json.dumps(state), encoding="utf-8")
        original = path.read_bytes()
        self.assertEqual("invalid", self.cli("loop", "status", "--json", ok=False)["state"])
        with self.assertRaisesRegex(ValueError, "conflicts with gate"):
            self.start("next", "inner")
        self.assertEqual(original, path.read_bytes())

    def test_formal_reviewers_can_serve_multiple_local_gates(self):
        for tier, gate, reviewer, next_gate in (
            ("setup", "G1", "Requirement Reviewer", "G1"), ("setup", "G2", "Requirement Reviewer", "G3"),
            ("setup", "G3", "Tech Reviewer", "G4"), ("setup", "G4", "Design Reviewer", "G4"),
            ("middle", "G8", "Release Reviewer", "G9"), ("inner", "G7", "Test Reviewer", "G7"),
            ("outer", "G10", "Retro Reviewer", "G11"), ("outer", "G11", "Retro Reviewer", "G11"),
        ):
            with self.subTest(gate=gate):
                with tempfile.TemporaryDirectory() as d:
                    root = Path(d)
                    loop_workflow.start(root, unit_id="work", tier=tier, gate=gate,
                                        goal="Check observed behavior", acceptance="Review receipt identifies result")
                    report = root / "reported.md"
                    report.write_text("Observed the user path.\n\n**审查结论**: **APPROVED**\n", encoding="utf-8")
                    record = write_review_record(task_id="work", round_n=0, result="APPROVED", reviewer=reviewer,
                                                 report_path=report.name, root=root, require_loop=True)
                    self.assertNotIn("error", record)
                    state = loop_workflow._payload(loop_workflow.runtime_path(root))["flow_units"][0]
                    self.assertEqual(next_gate, state["gate_state"]["gate_id"])

    def test_fix661_sibling_unit_review_is_never_selected(self):
        """DEC-570: the line is (task, gate, unit); a sibling's higher round is not ours."""
        from unittest.mock import patch
        from governance_readers import release_review_next_action

        for unit_id in ("rel-a", "rel-b"):
            loop_workflow.start(self.root, unit_id=unit_id, task="REL-900", tier="middle", gate="G9",
                                 goal="Release " + unit_id, acceptance=unit_id + " verified",
                                 release_version="1.2.0")

        def register(unit_id, round_n):
            report = self.root / f"{unit_id}-{round_n}.md"
            report.write_text(f"Candidate 1.2.0 for {unit_id}.\n**审查结论**: **APPROVED**\n", encoding="utf-8")
            with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("gate unavailable")):
                record = write_review_record(task_id="REL-900", unit_id=unit_id, gate_id="G9",
                                             round_n=round_n, result="APPROVED", report_path=report.name,
                                             reviewer="Release Reviewer", root=self.root, require_loop=True)
            self.assertEqual(record.get("code"), "loop_gate_pending", record)
            self.assertEqual(record.get("review_id"), f"REVIEW-REL-900-R{round_n}")

        register("rel-a", 1)
        register("rel-b", 2)
        text_a, review_a = release_review_next_action(self.root, self.state("rel-a"))
        self.assertEqual(review_a, "REVIEW-REL-900-R1")
        self.assertIn("--unit rel-a", text_a)
        self.assertEqual(release_review_next_action(self.root, self.state("rel-b"))[1],
                         "REVIEW-REL-900-R2")

        # A consumed sibling still must not stand in for this unit's review.
        consumed = self.cli("loop", "gate", "--unit", "rel-b", "--gate", "G9",
                            "--review", "REVIEW-REL-900-R2")
        self.assertEqual(consumed["decision"], "exit", consumed)
        self.assertEqual(release_review_next_action(self.root, self.state("rel-a"))[1],
                         "REVIEW-REL-900-R1")
        self.assertEqual(release_review_next_action(self.root, self.state("rel-b")), (None, None))
