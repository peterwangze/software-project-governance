"""FIX-733 — DSH policy timeouts, lock contention and residual target locks.

The adapter's policy subprocess timeout used to be shorter than the policy
process's 10s target-lock wait.  A contended or slow policy process was killed
at 4s while it held ``.governance-store-locks/<goal>.json.lock``; because the
kill skipped ``__exit__`` the lock stayed behind as a dead-PID residual lock.
This module covers the isolated-copy mechanism at the Python boundary: bounded
lock waiting, taking over a killed holder's residual lock, and the FIX-718
dead-PID expiry association used by a following ``path-switch``.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_INFRA = Path(__file__).resolve().parent.parent
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

import governance_store as gs  # noqa: E402
from delivery_acceptance import CONTRACT  # noqa: E402
from dsh_goal_native import PROFILE  # noqa: E402


class DshPolicyLockTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.env = os.environ.copy()
        for switch in ("GOVERNANCE_GOAL_BRIDGE", "GOVERNANCE_GOAL_BRIDGE_DISABLED"):
            self.env.pop(switch, None)
        self.objective = "完成真实用户旅程。\n  保留原始空格。 "
        self.request = {"schema_version": 1, "action": "admit", "session_id": "native-session",
                        "goal_id": "native-goal-733", "revision": 1, "objective": self.objective,
                        "max_rounds": 10, "usage": {"rounds": 0}}
        self.budget = {"max_rounds": 10, "max_tokens": 1_000, "max_seconds": 60}
        self.template = {"release_version": "1.0", "artifact": "product.txt", "entrypoint": "/",
                         "producer": "builder", "verifier": "independent-qa",
                         "criteria": {"journey": "The user can complete the main journey"}}
        self.profile = {"schema_version": 1, "intent_sha256": self.sha(self.objective.encode("utf-8")),
                        "budget": self.budget, "contract": self.template}
        self.state_path = self.gov / "goal-bridge" / (self.request["goal_id"] + ".json")
        self.lock_path = (self.state_path.parent / gs.LOCK_DIR_NAME
                          / (self.state_path.name + ".lock"))
        self.write_json(self.root / PROFILE, self.profile)

    @staticmethod
    def sha(payload):
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def write_json(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def subprocess(self, script, *args, input=None, exit_code=0, timeout=15):
        result = subprocess.run([sys.executable, str(_INFRA / script), *args], input=input,
                                capture_output=True, env=self.env, timeout=timeout)
        self.assertEqual(exit_code, result.returncode, result.stdout + result.stderr)
        if input is not None:
            self.assertNotIn(self.objective.strip(), result.stdout.decode("utf-8"))
        return json.loads(result.stdout)

    def native(self, status, code, **updates):
        request = {**self.request, **updates}
        result = self.subprocess("dsh_goal_native.py", "--project-root", str(self.root),
                                 input=json.dumps(request).encode("utf-8"))
        self.assertEqual((status, code), (result["status"], result["code"]))
        return result

    def bridge(self, action, *args, exit_code=0):
        return self.subprocess("goal_bridge.py", "--project-root", str(self.root), "goal-bridge",
                               "--goal", self.request["goal_id"], "--action", action, *args,
                               exit_code=exit_code)

    def write_lock(self, pid):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(str(pid), encoding="ascii")
        return self.lock_path

    def live_process(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

        def stop():
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)

        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not gs._pid_exists(proc.pid):
            time.sleep(0.01)
        self.assertTrue(gs._pid_exists(proc.pid))
        return proc

    def make_progress_visible(self):
        runtime_path = self.gov / "flow-unit-runtime.json"
        runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
        for unit in runtime["flow_units"]:
            if unit["flow_unit_id"] == self.request["goal_id"]:
                unit.setdefault("gate_history", []).append({
                    "gate": "G9", "tier": "middle", "iteration": 1,
                    "result": "NEEDS_CHANGE", "decision": "iterate",
                    "actor": "reviewer", "cas_version": 0,
                    "evidence_ref": "review.log"})
                unit["gate_state"]["last_result"] = "NEEDS_CHANGE"
                unit["loop_state"]["last_gate_result"] = "NEEDS_CHANGE"
                break
        else:
            raise AssertionError("native goal unit missing")
        self.write_json(runtime_path, runtime)

    def kill_mid_lock(self):
        """Leave a real killed holder's fresh target lock (the 0.103.4 residue)."""
        code = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(_INFRA)!r})\n"
            "from pathlib import Path\n"
            "from governance_store import _TargetLock\n"
            f"with _TargetLock(Path({str(self.state_path)!r}), timeout_seconds=30):\n"
            "    print('LOCKED', flush=True)\n"
            "    time.sleep(60)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.lock_path.exists() and self.lock_path.read_text(
                        encoding="ascii").strip() == str(proc.pid):
                    break
                if proc.poll() is not None:
                    self.fail("holder exited before acquiring the target lock")
                time.sleep(0.01)
            else:
                self.fail("holder did not acquire the target lock")
            proc.kill()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        self.assertFalse(gs._pid_exists(proc.pid))
        self.assertTrue(self.lock_path.exists(), "a killed holder leaves its target lock")
        self.assertEqual(self.lock_path.read_text(encoding="ascii").strip(), str(proc.pid))
        return proc.pid

    def test_live_lock_contention_returns_bounded_lock_contention_not_old_wait(self):
        holder = self.live_process()
        self.write_lock(holder.pid)
        started = time.monotonic()
        result = self.subprocess("dsh_goal_native.py", "--project-root", str(self.root),
                                 input=json.dumps(self.request).encode("utf-8"), timeout=15)
        elapsed = time.monotonic() - started
        self.assertEqual(("HOLD", "LOCK_CONTENTION"),
                         (result["status"], result["code"]), result)
        self.assertGreaterEqual(elapsed, 4.5, "the policy must wait for active contention")
        self.assertLess(elapsed, 8.0,
                        "the explicit lock wait must stay below the adapter timeout")
        self.assertTrue(self.lock_path.exists())
        self.assertEqual(self.lock_path.read_text(encoding="ascii").strip(), str(holder.pid))
        self.assertFalse((self.root / CONTRACT).exists())

    def test_dead_pid_residual_lock_admission_succeeds_without_residual_lock(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=30)
        self.assertFalse(gs._pid_exists(dead.pid))
        self.write_lock(dead.pid)
        result = self.subprocess("dsh_goal_native.py", "--project-root", str(self.root),
                                 input=json.dumps(self.request).encode("utf-8"))
        self.assertEqual(("ALLOW", "ADMITTED"), (result["status"], result["code"]), result)
        self.assertFalse(self.lock_path.exists())

    def test_killed_holder_residual_lock_path_switch_succeeds_without_contention(self):
        self.native("ALLOW", "ADMITTED", usage={"rounds": 1, "tokens": 600, "seconds": 5})
        self.make_progress_visible()
        self.native("HOLD", "PATH_SWITCH_REQUIRED", revision=2,
                    usage={"rounds": 2, "tokens": 1_025, "seconds": 10})
        status = self.bridge("status")
        token = status["path_state"]["pending_switch"]["trigger_id"]
        pid = self.kill_mid_lock()
        started = time.monotonic()
        switched = self.bridge("path-switch", "--path-id", "path-2",
                               "--switch-type", "probe-prototype",
                               "--idea", "Probe the unknown with a prototype",
                               "--unresolved-findings", "The unknown step is still failing",
                               "--stagnation-evidence", "trigger_id=" + token)
        elapsed = time.monotonic() - started
        self.assertFalse(switched.get("error"), switched)
        self.assertEqual("path-2", switched["current_path_id"])
        self.assertEqual("RUNNING", switched["state"])
        self.assertLess(elapsed, 5.0,
                        f"dead-PID takeover should not wait for lock expiry (PID {pid})")
        self.assertFalse(self.lock_path.exists())


if __name__ == "__main__":
    unittest.main()
