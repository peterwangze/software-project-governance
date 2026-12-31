"""FEAT-152 / D6 — E1 startup read gate (design §8.2, DEC-697 calibration).

The D6 read chain replaces behavior-protocol.md *sections* with scenario cards
(≤ 2,000 tok each), reads ``loop status --brief`` and drops the on-demand
``overview.md`` from the default entry set. These tests pin the measurement
mechanism — the task set is well-formed, every card step exists and is within
budget, the verdict logic is exact, the CLI exit contract holds — and the
structural fact that the D6 chain reads less than the D0 chain. The absolute
E1 reading (fixed 5-task mean vs the 20,000-token DEC-697 target) is recorded
in the unit materials, not asserted here: it depends on how far SKILL.md is
compressed, which is a content decision reviewed separately.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
REPO = INFRA.parents[2]
sys.path.insert(0, str(INFRA))

from baseline import read_chain as rc  # noqa: E402
from checks.injection_budget import estimate_surface_tokens  # noqa: E402


class TaskSetTests(unittest.TestCase):
    def test_d6_set_keeps_the_five_d0_tasks_and_drops_section_steps(self):
        d0, d6 = rc.default_task_set(), rc.d6_task_set()
        self.assertEqual([t["id"] for t in d6["tasks"]], [t["id"] for t in d0["tasks"]])
        self.assertEqual(d6["task_count"], 5)
        self.assertEqual(d6["caliber"]["e1_target_tokens"], 20000)
        for task in d6["tasks"]:
            self.assertFalse([s for s in task["steps"] if s.get("section")], task["id"])
            self.assertTrue([s for s in task["steps"] if s["type"] == "card"], task["id"])
        self.assertNotIn({"type": "file", "path": "commands/governance/overview.md"}, d6["tasks"][0]["steps"])
        self.assertIn("--brief", d6["tasks"][0]["steps"][-2]["args"])

    def test_every_card_step_exists_and_is_within_the_card_budget(self):
        index = json.loads((REPO / "skills/software-project-governance/core/cards/index.json").read_text(encoding="utf-8"))
        by_id = {entry["id"]: entry for entry in index["cards"]}
        for task in rc.d6_task_set()["tasks"]:
            cards = [s["card"] for s in task["steps"] if s["type"] == "card"]
            self.assertLessEqual(len(cards), 4, task["id"])
            for card_id in cards:
                with self.subTest(task=task["id"], card=card_id):
                    self.assertIn(card_id, by_id)
                    path = REPO / by_id[card_id]["path"]
                    self.assertTrue(path.is_file())
                    self.assertLessEqual(estimate_surface_tokens(path.read_text(encoding="utf-8")), 2000)

    def test_entry_doc_names_the_cards_the_task_set_reads(self):
        """The read chain is honest only if SKILL.md directs agents to these cards."""
        skill = (REPO / "skills/software-project-governance/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("governance-card", skill)
        for task in rc.d6_task_set()["tasks"]:
            for card_id in [s["card"] for s in task["steps"] if s["type"] == "card"]:
                self.assertIn(f"`{card_id}`", skill, f"{task['id']} -> {card_id}")


class VerdictTests(unittest.TestCase):
    def test_verdict_logic(self):
        def result(mean):
            return {"summary": {"tokens_gate": {"mean": mean}}}
        self.assertEqual(rc.e1_verdict(result(20000)), {"target_tokens": 20000, "mean_tokens": 20000,
                                                        "headroom_tokens": 0, "verdict": "PASS"})
        self.assertEqual(rc.e1_verdict(result(20000.1))["verdict"], "FAIL")
        self.assertEqual(rc.e1_verdict(result(19999), 19999)["verdict"], "PASS")
        self.assertEqual(rc.e1_verdict({})["verdict"], "NOT_MEASURED")


class MeasurementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d6 = rc.measure_command_chain(str(REPO), task_set="d6", timeout=240)
        cls.d0 = rc.measure_command_chain(str(REPO), task_ids=["session_resume"], task_set="d0", timeout=240)

    def test_cards_are_recorded_per_task_and_within_budget(self):
        loaded = self.d6["cards_loaded"]
        self.assertEqual(len(loaded), sum(len(t["cards"]) for t in self.d6["tasks"]))
        for item in loaded:
            self.assertLessEqual(item["tokens_gate"], 2000, item)
        for task in self.d6["tasks"]:
            self.assertTrue(all((REPO / s["path"]).is_file() for s in task["steps"] if s["type"] == "card"))

    def test_every_step_resolved(self):
        # ``.governance/`` is git-ignored runtime state (design: local
        # governance records, not product assets). A clean CI checkout has no
        # session-snapshot.md; the runtime-governance step is then legitimately
        # absent, while every tracked entry/card and every command must resolve.
        gov_runtime = (REPO / ".governance").is_dir()
        for task in self.d6["tasks"]:
            for step in task["steps"]:
                if step["type"] in ("file", "card"):
                    if step["path"] == ".governance/session-snapshot.md" and not gov_runtime:
                        continue
                    self.assertTrue(step.get("found"), f"{task['id']}: {step['path']}")
                else:
                    if not gov_runtime and step["args"][:2] == ["loop", "materials"]:
                        # ``loop materials`` reads the git-ignored local
                        # governance store; without it the command exits 2
                        # (missing governance) — a clean CI checkout fact.
                        self.assertEqual(step.get("exit_code"), 2,
                                         f"{task['id']}: {step['args']}")
                        continue
                    self.assertEqual(step.get("exit_code"), 0, f"{task['id']}: {step['args']}")

    def test_d6_chain_reads_less_than_the_d0_section_chain(self):
        """Structural improvement: the same session_resume task, D0 vs D6 chain."""
        d0_resume = self.d0["tasks"][0]["totals"]["tokens_gate"]
        d6_resume = self.d6["tasks"][0]["totals"]["tokens_gate"]
        self.assertLess(d6_resume, d0_resume)
        self.assertLess(self.d6["summary"]["tokens_gate"]["mean"], 40107)  # baseline_0 (DEC-697)

    def test_e1_verdict_rides_the_d6_measurement(self):
        self.assertIn("e1", self.d6)
        self.assertEqual(self.d6["e1"]["target_tokens"], 20000)
        self.assertEqual(self.d6["e1"]["verdict"],
                         "PASS" if self.d6["summary"]["tokens_gate"]["mean"] <= 20000 else "FAIL")
        self.assertNotIn("e1", self.d0)

    def test_cli_exit_contract(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        script = str(INFRA / "baseline" / "read_chain.py")
        base = [sys.executable, script, "measure", "--project-root", str(REPO), "--task-set", "d6",
                "--task", "exploration"]
        import tempfile
        out = os.path.join(tempfile.mkdtemp(prefix="spg-e1-"), "m.json")
        miss = subprocess.run([*base, "--e1-target", "1", "--fail-on-target-miss", "--out", out],
                              capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(miss.returncode, 1, miss.stdout + miss.stderr)
        self.assertEqual(json.loads(miss.stdout)["e1"]["verdict"], "FAIL")
        hit = subprocess.run([*base, "--e1-target", "999999", "--fail-on-target-miss", "--out", out + "2"],
                             capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(hit.returncode, 0, hit.stdout + hit.stderr)
        self.assertEqual(json.loads(hit.stdout)["e1"]["verdict"], "PASS")
        self.assertEqual(json.loads(hit.stdout)["task_set"], "read-chain-tasks/2-d6")
        plain = subprocess.run([*base, "--out", out + "3"], capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(plain.returncode, 0)
        # The D6 task set carries its own DEC-697 target: the verdict is always reported.
        self.assertEqual(json.loads(plain.stdout)["e1"]["target_tokens"], 20000)


if __name__ == "__main__":
    unittest.main()
