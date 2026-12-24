"""Project WIP budgets through the published CLI and native runtime."""

from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


INFRA = Path(__file__).resolve().parents[1]
ENGINE = INFRA / "verify_workflow.py"
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))


class ProjectWipBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sandbox = Path(temporary.name)
        self.root = self.sandbox / "project"
        self.cwd = self.sandbox / "third-directory"
        for path in (self.root, self.cwd):
            path.mkdir()
        self.gov = self.root / ".governance"
        self.config = self.gov / "loop-wip-budget.json"
        self.runtime = self.gov / "flow-unit-runtime.json"
        self.log = self.gov / "loop-event-log.jsonl"

    def command(self, *args, root=None):
        return [sys.executable, "-I", "-B", "-X", "utf8", str(ENGINE), "--project-root",
                str(root or self.root), *args]

    def cli(self, *args, code=0, root=None):
        result = subprocess.run(self.command(*args, root=root), cwd=self.cwd, capture_output=True, timeout=40)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def change(self, *args, actor="Coordinator", reason="Use the capacity of the current team", code=0, root=None):
        return self.cli("loop", "budget", *args, "--actor", actor, "--reason", reason, code=code, root=root)

    def start(self, name, tier="inner", *options):
        return self.cli("loop", "start", "--unit", name, "--tier", tier, "--goal", "Deliver the test artifact",
                        "--acceptance", "Verify the test artifact", *options)

    def step(self, name, phase="act", code=0):
        return self.cli("loop", "step", "--unit", name, "--phase", phase, code=code)

    def events(self, name=None):
        rows = [json.loads(l) for l in self.log.read_bytes().splitlines()]
        return [e for e in rows if name is None or e["unit_id"] == name]

    @staticmethod
    def footprint(root):
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
                for p in sorted(root.rglob("*"))}

    def test_defaults_partial_overrides_and_independent_project_roots(self):
        empty = self.cli("loop", "budget")
        self.assertFalse(self.gov.exists())
        first = self.cli("loop", "status")
        for tier, number in zip(("setup", "inner", "middle", "outer"), (1, 5, 2, 1)):
            self.assertEqual(empty["budgets"][tier], {"effective_budget": number, "budget_source": "default"})
            self.assertEqual(first["summary"]["wip_by_tier"][tier]["occupants"], [])
        self.assertFalse(self.gov.exists())
        changed = self.change("--set", "inner=0", "--set", "middle=2")
        self.assertEqual(changed["receipt"]["actor"], "Coordinator")
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.log.exists())
        second_root = self.sandbox / "other"
        second_root.mkdir()
        self.change("--set", "outer=0", root=second_root)
        self.assertEqual(self.cli("loop", "budget", root=second_root)["budgets"]["inner"], empty["budgets"]["inner"])
        before = self.footprint(self.sandbox)
        result = self.cli("loop", "status")
        limits = result["summary"]["wip_by_tier"]
        self.assertEqual((limits["inner"]["budget"], limits["inner"]["occupied"]), (0, 0))
        self.assertEqual(limits["middle"]["budget_source"], "project")
        self.assertEqual(self.footprint(self.sandbox), before)
        self.assertFalse(self.change("--set", "middle=2")["changed"])
        restored = self.change("--reset", "middle")
        self.assertEqual(restored["budgets"]["middle"], empty["budgets"]["middle"])
        self.assertEqual(restored["history"][0]["change_id"], changed["receipt"]["change_id"])

    def _fill_inner_and_keep_a_candidate(self):
        for i in range(5):
            self.start(f"holder-{i}")
            self.step(f"holder-{i}")
        self.start("candidate")

    def test_status_default_full_line_discloses_and_keeps_the_slot_requestable(self):
        # FIX-708 R7S (DEC-639, DEC-640, P11): budget_full stays the occupancy
        # fact; the default line adds a disclosure-only effect and wording.
        self._fill_inner_and_keep_a_candidate()
        wip = self.cli("loop", "status", "--unit", "candidate")["wip"]
        self.assertEqual(wip["state"], "budget_full")
        self.assertEqual(wip["line_effect"], "disclosure_only")
        self.assertIn("default line only discloses", wip["reason"])
        self.assertIn("still request a slot", wip["reason"])

    def test_status_defensive_fuse_flag_uses_the_next_step_reason(self):
        # KI1 item 9 / KI2 item 8: DEFENSIVE branch. A real fuse write sets
        # the flag AND runtime_status="blocked" together, and the blocked
        # branch earlier in the reader already returns the next-step reason;
        # this fixture hand-makes the inconsistent record (flag true, status
        # active) to exercise the fallback. The point stays the same: the
        # default-line "this unit can still request a slot" wording must not
        # sit beside a tripped fuse's own next step.
        self._fill_inner_and_keep_a_candidate()
        state = json.loads(self.runtime.read_text(encoding="utf-8"))
        unit = next(item for item in state["flow_units"]
                    if item["flow_unit_id"] == "candidate")
        unit["loop_state"]["fuse"]["tripped"] = True
        self.runtime.write_text(json.dumps(state), encoding="utf-8")
        wip = self.cli("loop", "status", "--unit", "candidate")["wip"]
        self.assertEqual(wip["available"], 0)
        self.assertEqual(wip["state"], "blocked")
        self.assertIn("do not ask the user", wip["reason"])
        self.assertNotIn("still request a slot", wip["reason"])

    def test_status_project_full_line_keeps_the_admission_limit_wording(self):
        # FIX-708 R7S: a project override still limits admission; the original
        # reason is unchanged and the effect field names the limit.
        self.change("--set", "inner=5")
        self._fill_inner_and_keep_a_candidate()
        wip = self.cli("loop", "status", "--unit", "candidate")["wip"]
        self.assertEqual(wip["state"], "budget_full")
        self.assertEqual(wip["line_effect"], "limits_admission")
        self.assertEqual(wip["reason"],
                         "No slot is available for this unit in the current tier.")

    def test_invalid_request_and_unsafe_repair_do_not_write(self):
        clean = self.footprint(self.root)
        for arguments in (
            ("--set", "inner=-1", "--actor", "Coordinator", "--reason", "Capacity"),
            ("--set", "inner=2", "--set", "outer=1.5", "--actor", "Coordinator", "--reason", "Capacity"),
            ("--set", "inner=2", "--reset", "inner", "--actor", "Coordinator", "--reason", "Capacity"),
            ("--set", "innre=2", "--actor", "Coordinator", "--reason", "Capacity"),
            ("--set", "inner=2", "--reason", "Capacity"),
            ("--set", "inner=2", "--actor", "Coordinator", "--reason", "   "),
        ):
            with self.subTest(arguments=arguments):
                self.cli("loop", "budget", *arguments, code=2)
                self.assertEqual(self.footprint(self.root), clean)
        self.gov.mkdir()
        self.config.write_bytes(b'{"schema_version":1,"budgets":{"inner":1,"inner":3,"middle":1,'
                                b'"outer":true,"setup":-1,"innre":2},"history":[]}\n')
        before = self.footprint(self.root)
        read = self.cli("loop", "budget")
        self.assertEqual(read["budgets"]["inner"], {"effective_budget": 5, "budget_source": "default"})
        self.assertEqual(read["budgets"]["middle"], {"effective_budget": 1, "budget_source": "project"})
        self.assertEqual({p["key"] for p in read["diagnostics"]},
                         {"budgets.inner", "budgets.outer", "budgets.setup", "budgets.innre"})
        refused = self.change("--set", "outer=2", code=2)
        self.assertIn("budgets.inner", refused["error"])
        self.assertEqual(self.footprint(self.root), before)

        repaired = self.change("--set", "inner=3")
        inner = repaired["receipt"]["changes"]["inner"]
        self.assertEqual(inner["old_duplicate_values"], [1, 3])
        self.assertEqual((inner["old_effective_budget"], inner["new_effective_budget"]), (5, 3))
        doc = json.loads(self.config.read_bytes())
        self.assertEqual(doc["budgets"], {"inner": 3, "middle": 1, "outer": True, "setup": -1, "innre": 2})
        doc["history"] = ["corrupt"]
        self.config.write_text(json.dumps(doc), encoding="utf8")
        before = self.footprint(self.root)
        read = self.cli("loop", "budget")
        self.assertEqual(read["budgets"]["inner"]["effective_budget"], 3)
        self.assertIsNone(read["history"])
        self.change("--set", "outer=2", code=2)
        self.assertEqual(self.footprint(self.root), before)

    def test_real_slot_first_work_for_all_layers_and_no_eager_claim(self):
        self.change("--set", "setup=0", "--set", "middle=0", "--set", "outer=0", "--set", "inner=3")
        for tier in ("setup", "middle", "outer"):
            with self.subTest(tier=tier):
                name = f"zero-{tier}"
                self.start(name, tier)
                self.assertFalse([e for e in self.events(name) if e["event_type"].startswith("wip_")])
                denied = self.step(name, code=2)
                self.assertIn("budget_source=project", denied["error"])
                event = self.events(name)[-1]
                self.assertEqual((event["event_type"], event["payload"]["budget"]), ("wip_deny", 0))
        for i in range(4):
            self.start(f"worker-{i}")
        for i in range(3):
            self.step(f"worker-{i}")
        error = self.step("worker-3", code=2)
        self.assertIn("budget=3", error["error"])
        denied = self.events("worker-3")[-1]
        self.assertEqual(denied["payload"]["occupants"], ["worker-0", "worker-1", "worker-2"])
        self.assertEqual((denied["payload"]["effective_budget"], denied["payload"]["budget_source"]), (3, "project"))
        current = self.cli("loop", "status", "--unit", "worker-3")
        self.assertEqual((current["wip"]["state"], current["wip"]["available"]), ("budget_full", 0))
        self.change("--set", "inner=0")
        self.step("worker-0", phase="observe")
        scope = self.cli("loop", "status")["summary"]["wip_by_tier"]["inner"]
        self.assertEqual((scope["budget"], scope["occupied"]), (0, 3))
        self.assertEqual(denied, next(e for e in self.events("worker-3") if e["event_type"] == "wip_deny"))

    def test_blocked_unit_reopens_only_with_a_current_slot(self):
        self.change("--set", "inner=1")
        name = "FIX-8171"
        self.start(name)
        self.step(name)
        source = self.root / "waiting.md"
        source.write_text("Awaiting a decision on the delivery.\n", encoding="utf8")
        self.cli("review-record", "--task", name, "--unit", name, "--round", "0", "--reviewer", "coordinator",
                 "--report", source.name, "--result", "BLOCKED", "--awaiting-user")
        resolution = self.root / "resolution.md"
        resolution.write_text("User chose the prior approach.\n", encoding="utf8")
        command = ("loop", "resume", "--unit", name, "--evidence", resolution.name, "--actor", "coordinator")
        self.change("--set", "inner=0")
        before = self.runtime.read_bytes()
        self.cli(*command, code=2)
        self.assertEqual(self.runtime.read_bytes(), before)
        self.assertEqual(self.events(name)[-1]["payload"]["effective_budget"], 0)
        self.change("--set", "inner=1")
        self.cli(*command)
        current = self.log.read_bytes()
        self.cli(*command)
        self.assertEqual(self.log.read_bytes(), current)
        resumed = [e for e in self.events(name) if e["event_type"] == "wip_admit"]
        self.assertEqual([(e["payload"]["effective_budget"], e["payload"]["budget_source"]) for e in resumed],
                         [(1, "project"), (1, "project")])

    def test_filesystem_advice_honors_only_standard_paths_and_explicit_dicts(self):
        from loop_admission import check_wip_budget

        self.change("--set", "inner=0")
        self.start("worker")
        actual = check_wip_budget("inner", runtime_file=self.runtime)
        self.assertEqual((actual.budget, actual.budget_source, actual.admitted), (0, "project", False))
        for override in ({}, {"setup": 9}):
            decision = check_wip_budget("inner", runtime_file=self.runtime, budgets=override)
            self.assertEqual((decision.budget, decision.budget_source), (0, "explicit"))
        for other in (self.root / self.runtime.name, self.gov / "custom-runtime.json"):
            other.write_bytes(self.runtime.read_bytes())
            decision = check_wip_budget("inner", runtime_file=other)
            self.assertEqual((decision.budget, decision.budget_source, decision.admitted), (5, "default", True))

    def test_two_process_configuration_merges_and_last_slot_is_unique(self):
        def pair(arguments):
            children = [subprocess.Popen(self.command(*args), cwd=self.cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        for args in arguments]
            self.assertNotEqual(children[0].pid, children[1].pid)
            rows = []
            for child in children:
                data, errors = child.communicate(timeout=40)
                self.assertTrue(data, errors)
                rows.append((child.returncode, json.loads(data)))
            return rows

        both = pair([("loop", "budget", "--set", entry, "--actor", "worker", "--reason", "Set one tier")
                     for entry in ("inner=1", "middle=3")])
        self.assertEqual([code for code, _ in both], [0, 0])
        history = self.cli("loop", "budget")["history"]
        self.assertEqual({next(iter(change["changes"])) for change in history}, {"inner", "middle"})
        serial = pair([("loop", "budget", "--set", value, "--actor", "worker", "--reason", "Revise same tier")
                       for value in ("middle=4", "middle=5")])
        self.assertEqual([code for code, _ in serial], [0, 0])
        changes = [r["changes"]["middle"] for r in self.cli("loop", "budget")["history"] if "middle" in r["changes"]]
        self.assertEqual([change["old_override"] for change in changes[1:]], [3, changes[1]["new_override"]])
        for work in ("last-one", "last-two"):
            self.start(work)
        result = pair([("loop", "step", "--unit", work, "--phase", "act") for work in ("last-one", "last-two")])
        self.assertEqual(sorted(code for code, _ in result), [0, 2])
        last = [e for e in self.events() if e["event_type"] in {"wip_admit", "wip_deny"}]
        self.assertCountEqual([(e["event_type"], e["payload"]["effective_budget"]) for e in last],
                              [("wip_admit", 1), ("wip_deny", 1)])

    def test_coherent_read_retries_full_configuration_and_reports_busy_without_claim(self):
        self.change("--set", "inner=1")
        self.start("work")
        schedule = r"""
import pathlib,runpy,subprocess,sys
engine,root,mode=sys.argv[1:4]
target=pathlib.Path(root)/'.governance/flow-unit-runtime.json'
read=pathlib.Path.read_text
writes=0
reads=0
def budget(value):
    subprocess.run([sys.executable,'-I','-B',engine,'--project-root',root,'loop','budget','--set',
                    f'inner={value}','--actor','Writer','--reason','Independent writer'],
                    capture_output=True,check=True,timeout=20)
def sample(self,*args,**kwargs):
    global writes,reads
    content=read(self,*args,**kwargs)
    if self==target:
        reads+=1
    if self==target and (writes==0 or mode=='busy'):
        if writes==0 and mode=='step':
            subprocess.run([sys.executable,'-I','-B',engine,'--project-root',root,'loop','step',
                            '--unit','work','--phase','act'],capture_output=True,check=True,timeout=20)
        budget(0 if writes % 2 == 0 else 1)
        if mode=='aba':
            budget(1)
        writes+=1
    return content
pathlib.Path.read_text=sample
sys.argv=[engine,'--project-root',root,'loop','status',*sys.argv[4:]]
try:
    runpy.run_path(engine,run_name='__main__')
finally:
    print(f"runtime samples={reads}",file=sys.stderr)
"""
        for mode, selection, expected in (("aba", [], (1, 0)), ("step", [], (0, 1)),
                                           ("busy", ["--unit", "work"], None)):
            with self.subTest(mode=mode):
                before = self.cli("loop", "budget")["history"]
                if mode == "busy":
                    self.change("--set", "inner=1")
                run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", schedule,
                                      str(ENGINE), str(self.root), mode, *selection], cwd=self.cwd,
                                     capture_output=True, timeout=60)
                self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
                self.assertIn(b"runtime samples=3" if mode == "busy" else b"runtime samples=2", run.stderr)
                state = json.loads(run.stdout)
                if selection:
                    self.assertEqual(state["runtime_status"], "active")
                    self.assertIsNone(state["wip"]["occupied"])
                    self.assertIsNone(state["wip"]["available"])
                    self.assertNotEqual(state["wip"]["state"], "budget_full")
                    self.assertIn("retry", state["wip"]["reason"])
                else:
                    observed = state["summary"]["wip_by_tier"]["inner"]
                    self.assertEqual((observed["budget"], observed["occupied"]), expected)
                    self.assertTrue(state["summary"]["wip_coherent"])
                if mode == "aba":
                    self.assertEqual(len(self.cli("loop", "budget")["history"]), len(before) + 2)

    def test_bad_runtime_has_unknown_occupancy_and_reads_do_not_repair(self):
        self.change("--set", "outer=1")
        self.runtime.write_bytes(b"{broken")
        before = self.footprint(self.root)
        state = self.cli("loop", "status", code=2)
        self.assertEqual(state["state"], "invalid")
        self.assertEqual((state["summary"]["wip_by_tier"]["outer"]["budget"],
                          state["summary"]["wip_by_tier"]["outer"]["occupied"]), (1, None))
        self.assertEqual(self.footprint(self.root), before)

    def test_dormant_first_step_and_public_verify_are_fenced_by_the_current_quota(self):
        marker = self.root / "verified.txt"
        command = json.dumps([sys.executable, "-c",
                              "from pathlib import Path; Path('verified.txt').write_text('ran'); print('ready')"])
        self.change("--set", "inner=0")
        self.start("proof", "inner", "--check-command", command, "--expect-output", "ready")
        self.start("dependent", "inner", "--depends-on", "proof")
        before = self.runtime.read_bytes()
        self.cli("loop", "verify", "--unit", "proof", code=2)
        self.assertFalse(marker.exists())
        self.assertEqual(self.runtime.read_bytes(), before)
        self.change("--set", "inner=1")
        self.cli("loop", "verify", "--unit", "proof")
        self.assertTrue(marker.is_file())
        self.change("--set", "inner=0")
        before = self.runtime.read_bytes()
        prior_events = len(self.events("dependent"))
        self.step("dependent", code=2)
        self.assertEqual(self.runtime.read_bytes(), before)
        self.assertEqual([e["event_type"] for e in self.events("dependent")[prior_events:]], ["wip_deny"])
        self.change("--set", "inner=1")
        self.step("dependent")
        events = self.events("dependent")
        admitted = [e for e in events if e["event_type"] == "wip_admit"]
        self.assertEqual(len(admitted), 1)
        self.assertEqual((admitted[0]["payload"]["effective_budget"], admitted[0]["payload"]["budget_source"]),
                         (1, "project"))

    def test_actual_intake_preview_has_no_work_slot(self):
        from loop_workflow import start

        self.change("--set", "inner=0")
        before = self.footprint(self.root)
        preview = start(self.root, unit_id="manual-awaiting", goal="Verify the result", tier="inner",
                        acceptance="Observe the result", dry_run=True)
        self.assertEqual((preview["runtime_status"], preview["loop_state"]["cas_version"]), ("active", 0))
        self.assertEqual(self.footprint(self.root), before)
        (self.root / "item.py").write_text("pass\n", encoding="utf8")
        self.cli("change-triage", "--task", "FIX-8172", "--priority", "P1", "--files", "item.py",
                 "--title", "Actual native intake", "--acceptance", "Observe the result",
                 "--demand-source", "active-defect")
        actual = self.cli("loop", "status", "--unit", "FIX-8172")
        self.assertEqual((actual["runtime_status"], actual["wip"]["state"]), ("active", "budget_full"))
        self.assertFalse([e for e in self.events("FIX-8172") if e["event_type"].startswith("wip_")])


    def test_unrelated_edit_preserves_decimal_and_explicit_repair_records_it(self):
        self.gov.mkdir()
        for literal in ("3.125", "3.141592653589793238462643383279502884197"):
            with self.subTest(literal=literal):
                previous = Decimal(literal)
                self.config.write_bytes(
                    ('{"schema_version":1,"budgets":{"outer":' + literal +
                     ',"middle":1},"history":[]}\n').encode("utf-8")
                )
                read = self.cli("loop", "budget")
                self.assertEqual(read["budgets"]["outer"], {"effective_budget": 1, "budget_source": "default"})
                self.assertTrue(any(problem["key"] == "budgets.outer" for problem in read["diagnostics"]))
                self.change("--set", "inner=3")
                self.assertEqual(json.loads(self.config.read_bytes(), parse_float=Decimal)["budgets"]["outer"],
                                 previous)

                command = self.command("loop", "budget", "--set", "outer=1", "--actor", "Coordinator",
                                       "--reason", "Repair the invalid decimal override")
                result = subprocess.run(command, cwd=self.cwd, capture_output=True, timeout=40)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                receipt = json.loads(result.stdout, parse_float=Decimal)["receipt"]
                self.assertEqual(receipt["changes"]["outer"]["old_override"], previous)
                stored = json.loads(self.config.read_bytes(), parse_float=Decimal)
                self.assertEqual(stored["history"][-1], receipt)
                self.assertEqual(stored["budgets"]["outer"], 1)
                self.change("--set", "middle=2")
                stored = json.loads(self.config.read_bytes(), parse_float=Decimal)
                self.assertEqual(stored["history"][-2], receipt)

    def test_contradictory_receipt_blocks_edits_and_preserves_valid_budget_read(self):
        self.change("--set", "inner=1")
        accepted = self.config.read_bytes()
        for field, incompatible in (("new_override", 0), ("new_budget_source", "default")):
            with self.subTest(field=field):
                prior = json.loads(accepted)
                prior["history"][0]["changes"]["inner"][field] = incompatible
                self.config.write_text(json.dumps(prior), encoding="utf-8")
                footprint = self.footprint(self.root)

                read = self.cli("loop", "budget")
                self.assertEqual(read["budgets"]["inner"], {"effective_budget": 1, "budget_source": "project"})
                self.assertIsNone(read["history"])
                self.assertTrue(any(problem["key"] == "history" and "inner" in problem["message"]
                                    for problem in read["diagnostics"]))
                self.change("--set", "middle=1", code=2)
                self.assertEqual(self.footprint(self.root), footprint)

    def test_valid_history_survives_manual_configuration_change(self):
        initial = self.change("--set", "inner=1")["receipt"]
        prior = json.loads(self.config.read_bytes())
        prior["budgets"]["inner"] = 0
        self.config.write_text(json.dumps(prior), encoding="utf-8")

        current = self.change("--set", "outer=0")
        self.assertFalse(current["diagnostics"])
        self.assertEqual(current["budgets"]["inner"], {"effective_budget": 0, "budget_source": "project"})
        self.assertEqual(current["history"][0], initial)


    def test_explicit_prior_override_conflict_leaves_budget_readable_and_blocks_writes(self):
        self.change("--set", "inner=4")
        self.change("--set", "inner=1")
        config = json.loads(self.config.read_bytes())
        prior = config["history"][1]["changes"]["inner"]
        self.assertIs(prior["old_override_present"], True)
        self.assertEqual(prior["old_budget_source"], "project")
        self.assertEqual((prior["old_override"], prior["old_effective_budget"]), (4, 4))
        prior["old_effective_budget"] = 0
        self.config.write_text(json.dumps(config), encoding="utf-8")
        footprint = self.footprint(self.root)

        read = self.cli("loop", "budget")
        self.assertEqual(read["budgets"]["inner"], {"effective_budget": 1, "budget_source": "project"})
        self.assertIsNone(read["history"])
        self.assertTrue(any(problem["key"] == "history" and "history[1].changes.inner" in problem["message"]
                            for problem in read["diagnostics"]))
        self.change("--set", "outer=1", code=2)
        self.assertEqual(self.footprint(self.root), footprint)


if __name__ == "__main__":
    unittest.main()
