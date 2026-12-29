import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const { createGoalTreeBudget } = await import("../lib/dsh-native/goal-tree-budget.js");
const { registerGoalAdmission } = await import("../lib/dsh-native/goal-admission.js");

const REPO = fileURLToPath(new URL("..", import.meta.url));
const INFRA = path.join(REPO, "skills", "software-project-governance", "infra");
const GOAL_ID = "goal-restart";
const SESSION_ID = "session-restart";
const CONTRACT = "c".repeat(64);
const STOP_ID = "e".repeat(32);
const ORIGINAL = Symbol.for("cordis.original");
const MARKER_LIMIT = 16 * 1024;
const TAIL_OBJECTIVE = "Complete FIX-734 restart journey";

function pythonCommand() {
  const candidates = process.platform === "win32" ? ["python.exe", "python"] : ["python3", "python"];
  for (const candidate of candidates) {
    const probe = spawnSync(candidate, ["--version"], { stdio: "ignore" });
    if (!probe.error && probe.status === 0) return candidate;
  }
  return null;
}

const PYTHON = pythonCommand();
const sha256 = (text) => createHash("sha256").update(text).digest("hex");

function pythonEnv() {
  const env = { ...process.env };
  delete env.GOVERNANCE_GOAL_BRIDGE;
  delete env.GOVERNANCE_GOAL_BRIDGE_DISABLED;
  return env;
}

function nativeCall(root, payload) {
  assert.ok(PYTHON, "Python is required for the native bridge tail tests");
  const result = spawnSync(PYTHON, [path.join(INFRA, "dsh_goal_native.py"), "--project-root", root], {
    input: JSON.stringify(payload), encoding: "utf8", env: pythonEnv(), timeout: 15000,
  });
  assert.equal(result.status, 0, result.stderr + "\n" + result.stdout);
  return JSON.parse(result.stdout);
}

function bridgeCall(root, action, args) {
  assert.ok(PYTHON, "Python is required for the native bridge tail tests");
  const result = spawnSync(PYTHON, [
    path.join(INFRA, "goal_bridge.py"), "--project-root", root, "goal-bridge",
    "--goal", GOAL_ID, "--action", action, ...args,
  ], { encoding: "utf8", env: pythonEnv(), timeout: 15000 });
  let json = null;
  try { json = JSON.parse(result.stdout); } catch { /* keep raw stdout for diagnostics */ }
  return { status: result.status, stdout: result.stdout, stderr: result.stderr, json };
}

function prepareNativeTail(root) {
  const profile = {
    schema_version: 1,
    intent_sha256: sha256(TAIL_OBJECTIVE),
    budget: { max_rounds: 10, max_tokens: 1000, max_seconds: 60 },
    contract: {
      release_version: "1.0", artifact: "product.txt", entrypoint: "/",
      producer: "builder", verifier: "independent-qa",
      criteria: { journey: "The user can complete the main journey" },
    },
  };
  writeAtomic(path.join(root, ".governance", "dsh-goal.json"), profile);
  const base = {
    schema_version: 1, session_id: SESSION_ID, goal_id: GOAL_ID,
    objective: TAIL_OBJECTIVE, max_rounds: 10,
  };
  const admitted = nativeCall(root, {
    ...base, action: "admit", revision: 1, usage: { rounds: 0 },
  });
  assert.deepEqual([admitted.status, admitted.code], ["ALLOW", "ADMITTED"]);
  const runtimePath = path.join(root, ".governance", "flow-unit-runtime.json");
  const runtime = JSON.parse(readFileSync(runtimePath, "utf8"));
  const unit = runtime.flow_units.find((row) => row.flow_unit_id === GOAL_ID);
  assert.ok(unit, "the admitted native goal must have a delivery unit");
  unit.gate_history = [...(unit.gate_history ?? []), {
    gate: "G9", tier: "middle", iteration: 1, result: "NEEDS_CHANGE", decision: "iterate",
    actor: "reviewer", cas_version: 0, evidence_ref: "review.log",
  }];
  unit.gate_state.last_result = "NEEDS_CHANGE";
  unit.loop_state.last_gate_result = "NEEDS_CHANGE";
  writeAtomic(runtimePath, runtime);
  const stopId = "f".repeat(32);
  const stopped = nativeCall(root, {
    ...base, action: "tree-stop", revision: 1,
    usage: { rounds: 1, tokens: 1025, seconds: 59 },
    tree: {
      id: stopId,
      observation: { sessions: 1, open_steps: 1, missing_sessions: 0, missing_usage: 0, flush_failures: 0 },
    },
  });
  assert.deepEqual([stopped.status, stopped.code], ["HOLD", "PATH_SWITCH_REQUIRED"]);
  assert.equal(stopped.tree_stop.status, "PENDING");
  return stopId;
}

const delay = (ms = 80) => new Promise((resolve) => setTimeout(resolve, ms));
async function waitUntil(check, what, timeoutMs = 2500) {
  for (let waited = 0; waited <= timeoutMs; waited += 10) {
    if (check()) return;
    await delay(10);
  }
  assert.fail(`timed out after ${timeoutMs}ms waiting for ${what}`);
}

const artifactPath = (root, goalId = GOAL_ID) =>
  path.join(root, ".governance", "goal-bridge", `${goalId}.json`);
const markerPath = (root, goalId = GOAL_ID) =>
  path.join(root, ".governance", "goal-bridge", `${goalId}.adapter-recovery.json`);

function makeRoot() {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix734-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  return root;
}

function writeAtomic(target, payload) {
  const temp = `${target}.tmp-${process.pid}`;
  writeFileSync(temp, typeof payload === "string" ? payload : JSON.stringify(payload));
  renameSync(temp, target);
}

function writeArtifact(root, value) {
  writeAtomic(artifactPath(root), value);
}

function writeMarker(root, value) {
  writeAtomic(markerPath(root), value);
}

function pauseSnapshot({
  reason = "PATH_SWITCH_REQUIRED", pathId = "path-1", artifactRevision = 5,
  triggerId = "trigger-1", treeStop = null, menu = [{ id: "narrow-step", description: "smaller step" }],
} = {}) {
  return {
    pause_reason: reason,
    path_id_at_pause: pathId,
    artifact_revision_at_pause: artifactRevision,
    paused_at: "2026-12-29T00:00:00.000Z",
    tree_stop: treeStop,
    trigger_id: triggerId,
    switch_menu: menu,
  };
}

function markerRecord({
  goalId = GOAL_ID, sessionId = SESSION_ID, pause = pauseSnapshot(),
} = {}) {
  return { schema_version: 1, goal_id: goalId, session_id: sessionId, pause };
}

function releasedArtifact({
  goalId = GOAL_ID, sessionId = SESSION_ID, revision = 7, lastRecovery = 6,
  pathId = "path-2", state = "RUNNING", switchPending = false, parked = false,
  extraPath = {},
} = {}) {
  return {
    goal_id: goalId,
    state,
    revision,
    native_dsh: { session_id: sessionId, revision, profile_sha256: CONTRACT },
    path_state: {
      current_path_id: pathId,
      switch_pending: switchPending,
      parked,
      last_recovery_revision: lastRecovery,
      ...extraPath,
    },
  };
}

function goalState({
  id = GOAL_ID, revision = 7, phase = "paused", activation = "disarmed",
  roundsStarted = 0, maxGoalRounds = 8, objective = "Complete FIX-734",
} = {}) {
  return { id, revision, roundsStarted, maxGoalRounds, objective, phase, activation };
}

function createHost({ root, goal, sessionId = SESSION_ID, admit } = {}) {
  const calls = { resume: [], pause: [], edit: [], block: [], admit: [], completePolicy: [] };
  const logs = [];
  const handlers = new Map();
  const events = [{
    seq: 0, type: "goal/change", time: 1,
    data: { operation: "create", goal: { id: goal?.id ?? GOAL_ID } },
  }];
  const session = {
    id: sessionId,
    header: { id: sessionId, cwd: root, origin: "desk" },
    inheritedEventCount: 0,
    seq: events.length,
    snapshotEvents: () => events,
  };
  const agent = {
    session,
    status: "idle",
    cancel: () => {},
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const service = {};
  service.complete = function complete(agent, ref) {};
  const goals = {
    [ORIGINAL]: service,
    get: (candidate) => (candidate === agent && goal ? { ...goal } : null),
    block: (candidate, ref, reason) => { calls.block.push({ candidate, ref, reason }); },
    pause: (candidate, ref) => {
      calls.pause.push({ candidate, ref });
      if (goal && goal.phase === "active") {
        goal.phase = "paused";
        goal.activation = "disarmed";
        goal.revision = ref.revision + 1;
      }
    },
    resume: (candidate, ref) => {
      calls.resume.push({ candidate, ref });
      if (goal && goal.phase === "paused") {
        goal.phase = "active";
        goal.activation = "armed";
        goal.revision = ref.revision + 1;
      }
    },
    edit: (candidate, ref, request) => {
      calls.edit.push({ candidate, ref, request });
      if (goal) {
        goal.maxGoalRounds = request.maxGoalRounds;
        goal.revision = ref.revision + 1;
      }
    },
  };
  const ctx = {
    goals,
    sessions: {
      get: (id) => (id === sessionId ? session : undefined),
      flush: async () => true,
    },
    sessionPersistence: {
      open: async (id) => ({
        header: { id },
        inheritedEventCount: 0,
        read: async (start, count) => ({ events: events.slice(start, start + count) }),
        close: async () => {},
      }),
    },
    agents: { get: (id) => (id === sessionId ? agent : undefined) },
    subagents: { interrupt: () => {} },
    on: (name, handler) => { handlers.set(name, handler); return () => {}; },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; },
      refreshContext: () => {},
    },
    logger: { info: (message) => logs.push(message), warn: (message) => logs.push(message) },
  };
  const budget = createGoalTreeBudget(ctx);
  const registration = registerGoalAdmission(ctx, {
    admit: async (projectRoot, request) => {
      calls.admit.push({ projectRoot, request });
      return admit ? admit(request) : {
        status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
      };
    },
    completePolicy: () => ({ status: "ALLOW", code: "DELIVERY_ACCEPTED", contract_sha256: CONTRACT }),
    tree: () => budget,
  });
  return {
    root, goal, calls, logs, handlers, session, agent, ctx, budget, registration,
    fireCreated() {
      handlers.get("agent/created")?.({ agent, source: "restore" });
    },
    async runPreStep(messages = [{ id: "manual", source: { kind: "user" } }], turn = 1) {
      let nextCalled = false;
      const result = await handlers.get("agent/pre-step")?.({ agent, messages, signal: undefined, turn },
        () => { nextCalled = true; });
      return { result, nextCalled };
    },
    trigger() {
      handlers.get("session/event")?.(session, {
        type: "assistant/message", time: Date.now(), data: { turn: 1 },
      });
    },
    contextText() { return ctx.context?.text({ agent }) ?? ""; },
    dispose() {
      try { registration.dispose?.(); } catch { /* teardown */ }
      try { budget?.dispose(); } catch { /* teardown */ }
      rmSync(root, { recursive: true, force: true });
    },
  };
}

test("a paused goal auto-recovers once after host restart using the marker pause revision", async (t) => {
  const root = makeRoot();
  // Current artifact revision is 7, last recovery is 6.  The marker pause
  // revision is 5: only the marker value makes both comparisons true.
  writeArtifact(root, releasedArtifact({ revision: 7, lastRecovery: 6, pathId: "path-2" }));
  writeMarker(root, markerRecord({ pause: pauseSnapshot({ artifactRevision: 5 }) }));
  const goal = goalState({ revision: 7, phase: "paused" });
  const host = createHost({ root, goal });
  t.after(() => host.dispose());

  host.fireCreated();
  await waitUntil(() => host.calls.resume.length === 1, "the restore resume");
  assert.deepEqual(host.calls.resume[0].ref, { id: GOAL_ID, revision: 7 });
  assert.equal(goal.phase, "active");
  assert.equal(existsSync(markerPath(root)), false, "the marker is removed after resume");
  assert.equal(host.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
  assert.equal(host.contextText(), "");
  assert.ok(host.logs.some((line) => line.includes("GOAL_RESUMED")));

  // A repeated attach, a manual step and a timer tick must not resume twice.
  host.fireCreated();
  const manual = await host.runPreStep([{ id: "manual", source: { kind: "user" } }]);
  assert.equal(manual.nextCalled, true);
  await delay(600);
  assert.equal(host.calls.resume.length, 1, "duplicate resume is suppressed");
});

test("restart restores the pause from the marker and recovers after the bridge releases it", async (t) => {
  const root = makeRoot();
  writeArtifact(root, releasedArtifact({
    revision: 7, lastRecovery: 5, pathId: "path-1",
  }));
  writeMarker(root, markerRecord({
    pause: pauseSnapshot({
      reason: "PATH_SWITCH_REQUIRED", pathId: "path-1", artifactRevision: 5,
      triggerId: "trigger-1", menu: [{ id: "narrow-step", description: "smaller step" }],
    }),
  }));
  const goal = goalState({ revision: 6, phase: "paused" });
  const host = createHost({ root, goal });
  t.after(() => host.dispose());

  host.fireCreated();
  await delay(40);
  assert.equal(host.calls.resume.length, 0);
  assert.equal(existsSync(markerPath(root)), true, "the marker stays while unreleased");
  const notice = host.contextText();
  assert.match(notice, /PATH_SWITCH_REQUIRED/u);
  assert.match(notice, /artifact_revision=5/u);
  assert.match(notice, /trigger-1/u);
  assert.match(notice, /narrow-step:smaller step/u);
  assert.match(notice, /restored from the adapter recovery marker/iu);
  assert.match(notice, /goal-bridge --action path-switch/u);

  // Revision stays 7 while last_recovery advances to 6 (> marker revision 5,
  // but not > the artifact revision 7 a naive restore would have captured).
  writeArtifact(root, releasedArtifact({ revision: 7, lastRecovery: 6, pathId: "path-2" }));
  host.trigger();
  await waitUntil(() => host.calls.resume.length === 1, "the released recovery");
  assert.deepEqual(host.calls.resume[0].ref, { id: GOAL_ID, revision: 6 });
  assert.equal(goal.phase, "active");
  assert.equal(existsSync(markerPath(root)), false);
  assert.equal(host.contextText(), "");
});

test("a missing, corrupt, oversized or invalid recovery marker is disclosed and never auto-recovers", async (t) => {
  for (const kind of ["missing", "corrupt", "oversized", "control-char", "null-revision"]) {
    await t.test(kind, async (subtest) => {
      const root = makeRoot();
      writeArtifact(root, releasedArtifact({
        revision: 7, lastRecovery: 6, pathId: "path-1",
        switchPending: true, extraPath: { pending_switch: { trigger_id: "trigger-1" } },
      }));
      if (kind === "corrupt") writeMarker(root, "{ corrupt");
      if (kind === "oversized") writeMarker(root, JSON.stringify({
        ...markerRecord(), padding: "x".repeat(MARKER_LIMIT),
      }));
      if (kind === "control-char") {
        const pause = pauseSnapshot({ artifactRevision: 5 });
        pause.path_id_at_pause = "path-1\nINJECTED";
        pause.trigger_id = "trigger-1\u0007";
        pause.paused_at = "2026-12-29T00:00:00.000Z\nINJECTED";
        pause.switch_menu = [{ id: "narrow\nINJECTED", description: "smaller\nINJECTED" }];
        writeMarker(root, markerRecord({ pause }));
      }
      if (kind === "null-revision") {
        writeMarker(root, markerRecord({ pause: pauseSnapshot({ artifactRevision: null }) }));
      }
      const goal = goalState({ revision: 7, phase: "paused" });
      const host = createHost({ root, goal });
      subtest.after(() => host.dispose());

      host.fireCreated();
      await host.runPreStep([{ id: "manual", source: { kind: "user" } }]);
      await delay(40);
      assert.equal(host.calls.resume.length, 0);
      const text = host.contextText();
      assert.match(text, /GOAL_RECOVERY_MARKER_INVALID/u);
      assert.match(text, new RegExp(`goal-bridge --goal ${GOAL_ID} --action status`, "u"));
      assert.match(text, new RegExp(`goal-bridge --goal ${GOAL_ID} --action path-switch`, "u"));
      assert.match(text, /\/goal resume/u);
      assert.match(text, /not blocked/u);
      assert.doesNotMatch(text, /INJECTED/u);
      assert.ok(host.logs.some((line) => line.includes("GOAL_RECOVERY_MARKER_INVALID")));
    });
  }
});

test("a new session is prompted with the executable recovery flow for another session's marker", async (t) => {
  const root = makeRoot();
  const oldSession = "session-before-restart";
  writeArtifact(root, releasedArtifact({
    sessionId: oldSession, revision: 7, lastRecovery: 6, pathId: "path-1",
    switchPending: true, extraPath: { pending_switch: { trigger_id: "trigger-1" } },
  }));
  writeMarker(root, markerRecord({ sessionId: oldSession }));
  const host = createHost({ root, goal: null, sessionId: "session-new" });
  t.after(() => host.dispose());

  host.fireCreated();
  await delay(40);
  assert.equal(host.calls.resume.length, 0);
  const text = host.contextText();
  assert.match(text, /another session/u);
  assert.match(text, new RegExp(GOAL_ID, "u"));
  assert.match(text, new RegExp(`goal-bridge --goal ${GOAL_ID} --action status`, "u"));
  assert.match(text, /goal-bridge --goal goal-restart --action path-switch/u);
  assert.match(text, /\/goal resume/u);
  assert.match(text, /not blocked/u);
  assert.equal(existsSync(markerPath(root)), true, "the foreign marker is not removed");
});

test("adopting a pause writes the recovery marker and successful recovery removes it", async (t) => {
  const root = makeRoot();
  writeArtifact(root, releasedArtifact({
    revision: 6, lastRecovery: 6, pathId: "path-1",
  }));
  const goal = goalState({ revision: 3, phase: "active", activation: "armed", roundsStarted: 1 });
  const host = createHost({
    root, goal,
    admit: () => ({
      status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 6,
      path_state: { current_path_id: "path-2" }, trigger_id: "trigger-1",
      switch_menu: [{ id: "narrow-step", description: "smaller step" }],
    }),
  });
  t.after(() => host.dispose());

  const reservation = [{
    id: "message-1",
    source: { kind: "goal", goalId: GOAL_ID, revision: 3, round: 2 },
  }];
  const { result } = await host.runPreStep(reservation, 1);
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(goal.phase, "paused");
  assert.equal(existsSync(markerPath(root)), true, "pause must persist a recovery marker");
  const info = statSync(markerPath(root));
  assert.ok(info.size > 0 && info.size <= MARKER_LIMIT);
  if (process.platform !== "win32") {
    assert.equal(info.mode & 0o777, 0o600, "the marker is owner-only on POSIX");
  }
  const marker = JSON.parse(readFileSync(markerPath(root), "utf8"));
  assert.equal(marker.schema_version, 1);
  assert.equal(marker.goal_id, GOAL_ID);
  assert.equal(marker.session_id, SESSION_ID);
  assert.equal(marker.pause.pause_reason, "PATH_SWITCH_REQUIRED");
  assert.equal(marker.pause.path_id_at_pause, "path-2");
  assert.equal(marker.pause.artifact_revision_at_pause, 6);
  assert.equal(marker.pause.trigger_id, "trigger-1");
  assert.deepEqual(marker.pause.switch_menu, [
    { id: "narrow-step", description: "smaller step" },
  ]);

  writeArtifact(root, releasedArtifact({
    revision: 7, lastRecovery: 7, pathId: "path-3",
  }));
  host.trigger();
  await waitUntil(() => host.calls.resume.length === 1, "the adopted pause recovery");
  assert.deepEqual(host.calls.resume[0].ref, { id: GOAL_ID, revision: 4 });
  assert.equal(existsSync(markerPath(root)), false, "recovery removes the marker");
  assert.equal(host.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
});

test("a stale marker for an already active goal is cleared without resuming again", async (t) => {
  const root = makeRoot();
  writeArtifact(root, releasedArtifact({ revision: 7, lastRecovery: 7, pathId: "path-2" }));
  writeMarker(root, markerRecord({ pause: pauseSnapshot({ artifactRevision: 5 }) }));
  const goal = goalState({ revision: 8, phase: "active", activation: "armed" });
  const host = createHost({ root, goal });
  t.after(() => host.dispose());

  host.fireCreated();
  await delay(40);
  assert.equal(host.calls.resume.length, 0);
  assert.equal(existsSync(markerPath(root)), false);
  assert.equal(host.contextText(), "");
});

test("a restored pending tree tail settles without resending tree-stop and keeps the marker revision", async (t) => {
  const root = makeRoot();
  const artifact = {
    ...releasedArtifact({ revision: 6, lastRecovery: 6, pathId: "path-1" }),
    tree_stop: { id: STOP_ID, status: "PENDING", revision: 3 },
  };
  writeArtifact(root, artifact);
  const goal = goalState({ revision: 6, phase: "paused" });
  const host = createHost({ root, goal });
  t.after(() => host.dispose());

  const policyCalls = [];
  const policy = async (_projectRoot, request) => {
    policyCalls.push(request);
    assert.equal(request.action, "tree-settle", "restored stop must not resend tree-stop");
    return {
      status: "HOLD", code: "TREE_TAIL_RECORDED",
      tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision },
    };
  };
  const request = {
    schema_version: 1, action: "admit", session_id: SESSION_ID, goal_id: GOAL_ID,
    revision: 6, objective: "Complete FIX-734", max_rounds: 8, usage: { rounds: 0 },
  };
  const pause = pauseSnapshot({
    artifactRevision: 6, pathId: "path-1",
    treeStop: { id: STOP_ID, status: "PENDING", revision: 3 },
  });
  assert.equal(host.budget.restore({
    agent: host.agent, root, request, pause, policy,
  }), true);
  await waitUntil(() => policyCalls.length === 1, "the restored tree-settle");
  assert.equal(policyCalls[0].action, "tree-settle");
  assert.equal(policyCalls[0].revision, 3);
  assert.equal(policyCalls[0].tree.id, STOP_ID);
  assert.equal(host.calls.pause.length, 0);
  assert.equal(host.calls.resume.length, 0);

  writeArtifact(root, releasedArtifact({
    revision: 7, lastRecovery: 7, pathId: "path-2",
  }));
  host.trigger();
  await waitUntil(() => host.calls.resume.length === 1, "the released restored pause");
  assert.deepEqual(host.calls.resume[0].ref, { id: GOAL_ID, revision: 6 });
});

test("missing or corrupt marker still cold-seeds a pending tree tail, settles it and unblocks path-switch", async (t) => {
  for (const kind of ["missing", "corrupt"]) {
    await t.test(kind, async (subtest) => {
      const root = makeRoot();
      const stopId = prepareNativeTail(root);
      if (kind === "corrupt") writeMarker(root, "{ corrupt");
      const goal = goalState({
        revision: 2, phase: "paused", activation: "disarmed", roundsStarted: 1,
        maxGoalRounds: 10, objective: TAIL_OBJECTIVE,
      });
      const host = createHost({ root, goal });
      subtest.after(() => host.dispose());

      host.fireCreated();
      await waitUntil(() => {
        try {
          const artifact = JSON.parse(readFileSync(artifactPath(root), "utf8"));
          return artifact.tree_stop && artifact.tree_stop.status !== "PENDING";
        } catch {
          return false;
        }
      }, "the cold-seeded tree tail settlement", 6000);
      assert.equal(host.calls.resume.length, 0, "cold-seeded supervision never auto-resumes");
      assert.equal(host.calls.pause.length, 0, "the paused goal is not paused again");
      assert.equal(host.calls.block.length, 0, "the goal is not blocked");
      assert.equal(goal.phase, "paused");
      assert.match(host.contextText(), /GOAL_RECOVERY_MARKER_INVALID/u);

      const settled = JSON.parse(readFileSync(artifactPath(root), "utf8"));
      assert.equal(settled.tree_stop.id, stopId);
      assert.notEqual(settled.tree_stop.status, "PENDING");
      const trigger = settled.path_state.pending_switch.trigger_id;
      const switched = bridgeCall(root, "path-switch", [
        "--path-id", "path-2", "--switch-type", "probe-prototype",
        "--idea", "Probe the unknown with a prototype",
        "--unresolved-findings", "The unknown step is still failing",
        "--stagnation-evidence", `trigger_id=${trigger}`,
      ]);
      assert.equal(switched.status, 0, switched.stderr + switched.stdout);
      assert.notEqual(switched.json?.code, "tree_tail_pending", switched.stdout);
      assert.notEqual(switched.json?.code, "TREE_TAIL_PENDING", switched.stdout);
      const afterSwitch = JSON.parse(readFileSync(artifactPath(root), "utf8"));
      assert.equal(afterSwitch.path_state.switch_pending, false);
      assert.equal(afterSwitch.path_state.current_path_id, "path-2");

      // Manual `/goal resume`: the active goal is neither resumed again nor
      // rejected/blocked by the adapter.
      goal.phase = "active";
      goal.activation = "armed";
      goal.revision += 1;
      host.trigger();
      await delay(60);
      assert.equal(host.calls.resume.length, 0);
      assert.equal(host.calls.block.length, 0);
      const admitted = await host.runPreStep([{
        id: "reserved",
        source: { kind: "goal", goalId: GOAL_ID, revision: goal.revision, round: goal.roundsStarted + 1 },
      }], 2);
      assert.equal(admitted.nextCalled, true, "the resumed goal's next round must not be held");
      assert.equal(host.calls.block.length, 0);
    });
  }
});

test("recover never resumes an already active goal even when the pause was not restored from a marker", async (t) => {
  const root = makeRoot();
  writeArtifact(root, releasedArtifact({ revision: 5, lastRecovery: 5, pathId: "path-1" }));
  const goal = goalState({ revision: 5, phase: "paused", activation: "disarmed" });
  const host = createHost({ root, goal });
  t.after(() => host.dispose());

  const request = {
    schema_version: 1, action: "admit", session_id: SESSION_ID, goal_id: GOAL_ID,
    revision: 5, objective: "Complete FIX-734", max_rounds: 8, usage: { rounds: 0 },
  };
  assert.equal(host.budget.adopt({
    agent: host.agent, root, request,
    outcome: { status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 5,
      path_state: { current_path_id: "path-1" } },
    pause: pauseSnapshot({ artifactRevision: 5, pathId: "path-1" }),
    policy: async () => ({ status: "HOLD", code: "TREE_BUDGET_NOT_REACHED" }),
  }), true);
  assert.equal(host.calls.resume.length, 0);
  assert.equal(existsSync(markerPath(root)), true);

  goal.phase = "active";
  goal.activation = "armed";
  writeArtifact(root, releasedArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" }));
  host.trigger();
  await waitUntil(() => host.logs.some((line) => line.includes("GOAL_ALREADY_ACTIVE")),
    "the already-active recovery disposition");
  assert.equal(host.calls.resume.length, 0);
  assert.equal(host.calls.block.length, 0);
  assert.equal(existsSync(markerPath(root)), false);
  assert.equal(host.contextText(), "");
});
