"""FIX-734 — DSH paused-goal restart recovery and the adapter recovery marker.

Runs the real adapter modules in separate Node processes over one isolated
workspace: the first process pauses a native goal and must write the private
recovery marker; after a simulated out-of-session path-switch and a host
restart, the second process must restore the paused goal from that marker and
resume it once, then remove the marker.  Corrupt markers are disclosed and
never auto-recovered.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]

_NODE_SCRIPT = r"""
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const [, , repo, workspace, sessionId, goalId, mode] = process.argv
const { registerGoalAdmission } = await import(
  pathToFileURL(join(repo, 'lib', 'dsh-native', 'goal-admission.js')).href)
const { createGoalTreeBudget } = await import(
  pathToFileURL(join(repo, 'lib', 'dsh-native', 'goal-tree-budget.js')).href)
const ORIGINAL = Symbol.for('cordis.original')
const CONTRACT = 'c'.repeat(64)
const bridgeDir = join(workspace, '.governance', 'goal-bridge')
const artifactPath = join(bridgeDir, `${goalId}.json`)
const markerPath = join(bridgeDir, `${goalId}.adapter-recovery.json`)
mkdirSync(bridgeDir, { recursive: true })
const writeAtomic = (target, value) => {
  const temp = `${target}.tmp-${process.pid}`
  writeFileSync(temp, typeof value === 'string' ? value : JSON.stringify(value))
  renameSync(temp, target)
}

const calls = { resume: [], pause: [], admit: [] }
const logs = []
const handlers = new Map()
const events = [{
  seq: 0, type: 'goal/change', time: 1,
  data: { operation: 'create', goal: { id: goalId } },
}]
const session = {
  id: sessionId,
  header: { id: sessionId, cwd: workspace, origin: 'desk' },
  inheritedEventCount: 0,
  seq: events.length,
  snapshotEvents: (start, end) => events.slice(start, end),
}
const goal = {
  id: goalId, revision: mode === 'pause' ? 3 : 4, objective: 'Complete FIX-734',
  maxGoalRounds: 8, roundsStarted: 1,
  phase: mode === 'pause' ? 'active' : 'paused',
  activation: mode === 'pause' ? 'armed' : 'disarmed',
}
const agent = {
  session, status: 'idle', cancel: () => {},
  inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
}
const service = {}
service.complete = function complete(agent, ref) {}
const goals = {
  [ORIGINAL]: service,
  get: (candidate) => (candidate === agent ? { ...goal } : null),
  block: (candidate, ref, reason) => { calls.block = [...(calls.block ?? []), { ref, reason }] },
  pause: (candidate, ref) => {
    calls.pause.push(ref)
    if (goal.phase === 'active') {
      goal.phase = 'paused'
      goal.activation = 'disarmed'
      goal.revision = ref.revision + 1
    }
  },
  resume: (candidate, ref) => {
    calls.resume.push(ref)
    if (goal.phase === 'paused') {
      goal.phase = 'active'
      goal.activation = 'armed'
      goal.revision = ref.revision + 1
    }
  },
  edit: (candidate, ref, request) => {
    goal.maxGoalRounds = request.maxGoalRounds
    goal.revision = ref.revision + 1
  },
}
const ctx = {
  goals,
  sessions: { get: (id) => (id === sessionId ? session : undefined), flush: async () => true },
  sessionPersistence: {
    open: async (id) => ({
      header: { id }, inheritedEventCount: 0,
      read: async (start, count) => ({ events: events.slice(start, start + count) }),
      close: async () => {},
    }),
  },
  agents: { get: (id) => (id === sessionId ? agent : undefined) },
  subagents: { interrupt: () => {} },
  on: (name, handler) => { handlers.set(name, handler); return () => {} },
  effect: () => () => {},
  agentPresets: { presetForSession: () => 'governance' },
  systemPrompt: {
    context: (registration) => { ctx.context = registration; return () => {} },
    refreshContext: () => {},
  },
  logger: { info: (message) => logs.push(message), warn: (message) => logs.push(message) },
}
let admitOutcome = { status: 'ALLOW', code: 'ADMITTED', contract_sha256: CONTRACT }
if (mode === 'pause') {
  admitOutcome = {
    status: 'HOLD', code: 'PATH_SWITCH_REQUIRED', artifact_revision: 5,
    path_state: { current_path_id: 'path-2' }, trigger_id: 'trigger-1',
    switch_menu: [{ id: 'narrow-step', description: 'smaller step' }],
  }
}
const budget = createGoalTreeBudget(ctx)
const registration = registerGoalAdmission(ctx, {
  admit: async (projectRoot, request) => { calls.admit.push(request); return admitOutcome },
  completePolicy: () => ({ status: 'ALLOW', code: 'DELIVERY_ACCEPTED', contract_sha256: CONTRACT }),
  tree: () => budget,
})
const preStep = handlers.get('agent/pre-step')
const runPreStep = async (messages, turn = 1) => {
  let nextCalled = false
  const result = await preStep({ agent, messages, turn, signal: undefined },
    () => { nextCalled = true; })
  return { result, nextCalled }
}

if (mode === 'pause') {
  const reservation = [{
    id: 'message-1',
    source: { kind: 'goal', goalId, revision: goal.revision, round: goal.roundsStarted + 1 },
  }]
  const { result } = await runPreStep(reservation, 1)
  assert.deepEqual(result, { kind: 'reject' })
  const markerText = existsSync(markerPath) ? readFileSync(markerPath, 'utf8') : null
  process.stdout.write(JSON.stringify({
    resumed: calls.resume.length, paused: goal.phase, pauseCalls: calls.pause.length,
    marker: markerText === null ? null : JSON.parse(markerText),
  }))
} else if (mode === 'restart') {
  handlers.get('agent/created')({ agent, source: 'restore' })
  handlers.get('agent/created')({ agent, source: 'restore' })
  await runPreStep([{ id: 'manual', source: { kind: 'user' } }])
  const text = ctx.context.text({ agent })
  process.stdout.write(JSON.stringify({
    resumed: calls.resume.length, refs: calls.resume, phase: goal.phase,
    held: budget.isGoalHeld(sessionId, goalId), markerExists: existsSync(markerPath),
    text, logs,
  }))
} else if (mode === 'disclose') {
  writeAtomic(markerPath, '{ corrupt marker')
  handlers.get('agent/created')({ agent, source: 'restore' })
  await runPreStep([{ id: 'manual', source: { kind: 'user' } }])
  process.stdout.write(JSON.stringify({
    resumed: calls.resume.length, phase: goal.phase, markerExists: existsSync(markerPath),
    text: ctx.context.text({ agent }), logs,
  }))
} else {
  throw new Error(`unknown mode ${mode}`)
}
registration.dispose()
budget.dispose()
"""


@unittest.skipUnless(shutil.which("node"), "Node is unavailable")
class DshRestartRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.goal_id = "goal-fix734"
        self.session_id = "session-fix734"
        self.bridge = self.root / ".governance" / "goal-bridge"
        self.bridge.mkdir(parents=True, exist_ok=True)
        self.artifact = self.bridge / f"{self.goal_id}.json"
        self.marker = self.bridge / f"{self.goal_id}.adapter-recovery.json"

    def write_artifact(self, **updates):
        artifact = {
            "goal_id": self.goal_id,
            "state": "RUNNING",
            "revision": 5,
            "native_dsh": {
                "session_id": self.session_id,
                "revision": 5,
                "profile_sha256": "c" * 64,
            },
            "path_state": {
                "current_path_id": "path-1",
                "switch_pending": False,
                "parked": False,
                "last_recovery_revision": 5,
            },
        }
        artifact.update(updates)
        self.artifact.write_text(json.dumps(artifact), encoding="utf-8")

    def run_node(self, mode):
        result = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-", str(_ROOT), str(self.root),
             self.session_id, self.goal_id, mode],
            input=_NODE_SCRIPT, text=True, encoding="utf-8", capture_output=True,
            timeout=20, cwd=str(self.root),
        )
        self.assertEqual(0, result.returncode, result.stderr + "\n" + result.stdout)
        return json.loads(result.stdout)

    def test_restart_recovers_paused_goal_once_from_marker_and_removes_it(self):
        self.write_artifact()
        paused = self.run_node("pause")
        self.assertEqual("paused", paused["paused"])
        self.assertEqual(1, paused["pauseCalls"])
        self.assertEqual(0, paused["resumed"])
        self.assertTrue(self.marker.is_file(), "pause must persist the adapter recovery marker")
        marker = paused["marker"]
        self.assertEqual(1, marker["schema_version"])
        self.assertEqual(self.goal_id, marker["goal_id"])
        self.assertEqual(self.session_id, marker["session_id"])
        self.assertEqual("PATH_SWITCH_REQUIRED", marker["pause"]["pause_reason"])
        self.assertEqual(5, marker["pause"]["artifact_revision_at_pause"])
        self.assertEqual("path-2", marker["pause"]["path_id_at_pause"])
        self.assertEqual("trigger-1", marker["pause"]["trigger_id"])
        raw = self.marker.read_bytes()
        self.assertLessEqual(len(raw), 16 * 1024)
        if os.name != "nt":
            self.assertEqual(0o600, stat.S_IMODE(self.marker.stat().st_mode))

        # Simulated out-of-session path-switch while the host is down.
        self.write_artifact(
            revision=6,
            path_state={
                "current_path_id": "path-2", "switch_pending": False, "parked": False,
                "last_recovery_revision": 6,
            },
            native_dsh={"session_id": self.session_id, "revision": 6,
                        "profile_sha256": "c" * 64},
        )
        restarted = self.run_node("restart")
        self.assertEqual(1, restarted["resumed"], restarted)
        self.assertEqual([{"id": self.goal_id, "revision": 4}], restarted["refs"])
        self.assertEqual("active", restarted["phase"])
        self.assertFalse(restarted["held"])
        self.assertFalse(self.marker.exists(), "successful resume must remove the marker")
        self.assertEqual("", restarted["text"])
        self.assertTrue(any("GOAL_RESUMED" in line for line in restarted["logs"]))

    def test_corrupt_marker_is_disclosed_and_does_not_auto_recover(self):
        self.write_artifact(
            revision=6,
            path_state={
                "current_path_id": "path-1", "switch_pending": True,
                "pending_switch": {"trigger_id": "trigger-1"}, "parked": False,
                "last_recovery_revision": 5,
            },
        )
        self.marker.write_text("{ corrupt marker", encoding="utf-8")
        result = self.run_node("disclose")
        self.assertEqual(0, result["resumed"], result)
        self.assertEqual("paused", result["phase"])
        self.assertTrue(self.marker.exists(), "a corrupt marker is not silently repaired")
        self.assertIn("GOAL_RECOVERY_MARKER_INVALID", result["text"])
        self.assertIn(f"goal-bridge --goal {self.goal_id} --action status", result["text"])
        self.assertIn(f"goal-bridge --goal {self.goal_id} --action path-switch", result["text"])
        self.assertIn("/goal resume", result["text"])
        self.assertTrue(any("GOAL_RECOVERY_MARKER_INVALID" in line for line in result["logs"]))


if __name__ == "__main__":
    unittest.main()
