import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

const { registerGoalAdmission } = await import("../lib/dsh-native/goal-admission.js");

const ORIGINAL = Symbol.for("cordis.original");
const CONTRACT = "a".repeat(64);
const STOP_ID = "b".repeat(32);
const ROUND_LIMIT_EDIT = Object.freeze({
  old_max_rounds: 256,
  new_max_rounds: 384,
  rounds_started: 256,
  reason: "resume_after_rounds_exhausted",
});

function createHarness({ phase = "active", pauseThrows = false, withResume = true, withEdit = true,
  staged = null, admit, artifact = {}, held = false, completePolicy, adoptFails = false,
  coldSeed = false } = {}) {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix688-admission-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  const goal = {
    id: "goal-fix688", revision: 3, objective: "Fix 688",
    maxGoalRounds: 32, roundsStarted: 1, phase, activation: "armed",
  };
  writeFileSync(path.join(root, ".governance", "goal-bridge", `${goal.id}.json`), JSON.stringify({
    goal_id: goal.id, state: "RUNNING", revision: 4,
    native_dsh: { session_id: "session-1" },
    path_state: { current_path_id: "path-1" },
    ...artifact,
  }));
  const calls = { block: [], pause: [], adopt: [], watch: [], resume: [], edit: [], ack: [], admit: [],
    isGoalHeld: [], completePolicy: [] };
  const logs = [];
  const handlers = new Map();
  const service = {};
  service.complete = function complete(agent, ref) { calls.complete = { agent, ref }; };
  const goals = {
    [ORIGINAL]: service,
    get: () => ({ ...goal }),
    block: (agent, ref, reason) => { calls.block.push({ agent, ref, reason }); },
    pause: (agent, ref) => {
      calls.pause.push({ agent, ref });
      if (pauseThrows) {
        throw Object.assign(new Error(`goal "${goal.id}" is not active`), { code: "GOAL_INVALID_TRANSITION" });
      }
      goal.phase = "paused";
      goal.activation = "disarmed";
      goal.revision += 1;
    },
  };
  if (withResume) goals.resume = (...args) => { calls.resume.push(args); };
  if (withEdit) goals.edit = (...args) => { calls.edit.push(args); };
  const supervisor = {
    watch: (payload) => { calls.watch.push(payload); return false; },
    adopt: (payload) => { calls.adopt.push(payload); return !adoptFails; },
    isGoalHeld: (sessionId, goalId) => {
      calls.isGoalHeld.push([sessionId, goalId]);
      return held || coldSeed;
    },
    isColdSeeded: () => coldSeed,
    goalIdFor: () => (held ? goal.id : null),
    goalNotice: () => "",
    roundLimitEdit: () => staged,
    ackRoundLimitEdit: (sessionId, goalId) => { calls.ack.push([sessionId, goalId]); },
  };
  const agent = {
    session: { id: "session-1", header: { cwd: root, origin: "desk" }, snapshotEvents: () => [] },
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const ctx = {
    goals,
    on: (name, handler) => { handlers.set(name, handler); return () => {}; },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; },
      refreshContext: () => {},
    },
    logger: { warn: (message) => logs.push(message), info: (message) => logs.push(message) },
  };
  let nextCalled = false;
  const registration = registerGoalAdmission(ctx, {
    admit: async (projectRoot, request, signal) => {
      calls.admit.push({ projectRoot, request, signal });
      return admit ? admit(goal) : { status: "HOLD", code: "PATH_SWITCH_REQUIRED" };
    },
    completePolicy: completePolicy ?? ((projectRoot, request) => {
      calls.completePolicy.push({ projectRoot, request });
      return { status: "ALLOW", code: "DELIVERY_ACCEPTED", contract_sha256: CONTRACT };
    }),
    tree: () => supervisor,
  });
  async function runPreStep(messages = [{
    id: "message-1",
    source: { kind: "goal", goalId: goal.id, revision: goal.revision, round: goal.roundsStarted + 1 },
  }], turn = 1) {
    const handler = handlers.get("agent/pre-step");
    nextCalled = false;
    const result = await handler({ agent, messages, signal: undefined, turn },
      () => { nextCalled = true; });
    return { result, nextCalled };
  }
  function dispose() {
    try { registration.dispose?.(); } catch { /* test teardown */ }
    rmSync(root, { recursive: true, force: true });
  }
  return { root, goal, calls, logs, handlers, agent, ctx, service, registration, runPreStep, dispose };
}

test("PATH_SWITCH_REQUIRED pauses the native goal and hands the pause to shared supervision", async (t) => {
  const harness = createHarness({
    admit: () => ({
      status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 5,
      path_state: { current_path_id: "path-2" }, switch_menu: [], trigger_id: "trigger-1",
    }),
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep();
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.block.length, 0);
  assert.deepEqual(harness.calls.pause.map((call) => call.ref), [{ id: "goal-fix688", revision: 3 }]);
  assert.equal(harness.calls.adopt.length, 1);
  const [adopted] = harness.calls.adopt;
  assert.equal(adopted.pause.pause_reason, "PATH_SWITCH_REQUIRED");
  assert.equal(adopted.pause.path_id_at_pause, "path-2");
  assert.equal(adopted.pause.artifact_revision_at_pause, 5);
  assert.equal(adopted.pause.tree_stop, null);
  assert.match(adopted.pause.paused_at, /^\d{4}-\d{2}-\d{2}T/u);
  assert.equal(adopted.request.action, "admit");
  assert.equal(adopted.root, harness.root);
});

test("GOAL_PARKED reads the top-level path/revision fields and carries a present tree_stop", async (t) => {
  const harness = createHarness({
    admit: () => ({
      status: "HOLD", code: "GOAL_PARKED", current_path_id: "path-3", artifact_revision: 7,
      handoff: { handoff_id: "handoff-1" },
      tree_stop: { id: STOP_ID, status: "PENDING", revision: 3 },
    }),
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep();
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.block.length, 0);
  assert.equal(harness.calls.pause.length, 1);
  const [adopted] = harness.calls.adopt;
  assert.equal(adopted.pause.pause_reason, "GOAL_PARKED");
  assert.equal(adopted.pause.path_id_at_pause, "path-3");
  assert.equal(adopted.pause.artifact_revision_at_pause, 7);
  assert.deepEqual(adopted.pause.tree_stop, { id: STOP_ID, status: "PENDING", revision: 3 });
});

test("a failed native pause is caught but supervision handoff still happens", async (t) => {
  const harness = createHarness({
    pauseThrows: true,
    admit: () => ({
      status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 5,
      path_state: { current_path_id: "path-2" },
    }),
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep();
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.pause.length, 1);
  assert.equal(harness.calls.adopt.length, 1);
  assert.equal(harness.calls.block.length, 0);
  assert.ok(harness.logs.some((line) => line.includes("NATIVE_PAUSE_FAILED")));
});

test("a goal already paused by the driver is adopted without a second pause", async (t) => {
  const harness = createHarness({
    admit: (goal) => {
      goal.phase = "paused";
      goal.activation = "disarmed";
      return {
        status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 5,
        path_state: { current_path_id: "path-2" },
      };
    },
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep();
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.pause.length, 0);
  assert.equal(harness.calls.adopt.length, 1);
  assert.equal(harness.calls.adopt[0].pause.pause_reason, "PATH_SWITCH_REQUIRED");
});

test("other non-ALLOW responses still use the native block path", async (t) => {
  const harness = createHarness({
    admit: () => ({ status: "HOLD", code: "AUTHORIZED_RESUME_REQUIRED" }),
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep();
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.block.length, 1);
  assert.equal(harness.calls.block[0].reason.code, "governance-admission");
  assert.equal(harness.calls.pause.length, 0);
  assert.equal(harness.calls.adopt.length, 0);
});

test("a reserved round with a persisted tree stop goes to the policy, not a local pre-gate", async (t) => {
  const harness = createHarness({
    artifact: { tree_stop: { id: STOP_ID, status: "PENDING", revision: 3 } },
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep(undefined, 2);
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.admit.length, 1);
  assert.equal(harness.calls.watch.length, 0);
  assert.equal(harness.calls.adopt.length, 1);
  assert.equal(harness.calls.adopt[0].pause.pause_reason, "PATH_SWITCH_REQUIRED");

  const manual = await harness.runPreStep([{ id: "manual", source: { kind: "user" } }], 2);
  assert.equal(manual.nextCalled, true);
  assert.equal(manual.result, undefined);
  assert.equal(harness.calls.watch.at(-1)?.outcome?.cold_seed, true,
    "a manual step seeds cold supervision without rejecting");
});

test("a post-resume reserved round reaches admit with the round-limit edit before resumed_revision exists", async (t) => {
  const harness = createHarness({
    artifact: { tree_stop: { id: STOP_ID, status: "SETTLED", revision: 3 } },
    staged: ROUND_LIMIT_EDIT,
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
      round_limit_extension_recorded: true, budget: { zones: {} },
    }),
  });
  t.after(() => harness.dispose());
  const { result, nextCalled } = await harness.runPreStep(undefined, 2);
  assert.equal(nextCalled, true);
  assert.equal(result, undefined);
  assert.equal(harness.calls.admit.length, 1);
  assert.deepEqual(harness.calls.admit[0].request.adapter_round_limit_edit, ROUND_LIMIT_EDIT);
  assert.deepEqual(harness.calls.ack, [["session-1", "goal-fix688"]]);
});

test("a same-turn no-reservation step keeps the admitted course text", async (t) => {
  const harness = createHarness({
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
      budget: { zones: {}, path_budget: {
        tokens: { line: 1e9, triggered: false }, wall_clock: { line: 1e9, triggered: false } } },
      path_state: { current_path_id: "path-1" },
    }),
  });
  t.after(() => harness.dispose());
  const first = await harness.runPreStep(undefined, 1);
  assert.equal(first.nextCalled, true);
  const text = harness.ctx.context.text({ agent: harness.agent });
  assert.match(text, /Governance goal admission/u);

  const manual = await harness.runPreStep([{ id: "manual", source: { kind: "user" } }], 1);
  assert.equal(manual.nextCalled, true);
  assert.equal(harness.ctx.context.text({ agent: harness.agent }), text);
});

test("a failed supervision handoff surfaces its own notice until the next ALLOW", async (t) => {
  let calls = 0;
  const harness = createHarness({
    adoptFails: true,
    admit: () => {
      calls += 1;
      return calls === 1
        ? { status: "HOLD", code: "PATH_SWITCH_REQUIRED" }
        : { status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
          budget: { zones: {}, path_budget: {
            tokens: { line: 1e9, triggered: false }, wall_clock: { line: 1e9, triggered: false } } },
          path_state: { current_path_id: "path-1" } };
    },
  });
  t.after(() => harness.dispose());
  const first = await harness.runPreStep(undefined, 1);
  assert.deepEqual(first.result, { kind: "reject" });
  assert.match(harness.ctx.context.text({ agent: harness.agent }), /GOAL_RECOVERY_API_UNAVAILABLE/u);

  harness.goal.phase = "active";
  harness.goal.activation = "armed";
  const second = await harness.runPreStep(undefined, 2);
  assert.equal(second.nextCalled, true);
  assert.doesNotMatch(harness.ctx.context.text({ agent: harness.agent }), /GOAL_RECOVERY_API_UNAVAILABLE/u);
});

test("a cold-seeded hold lets a manually recovered reserved round reach admit", async (t) => {
  const harness = createHarness({
    coldSeed: true,
    artifact: { tree_stop: { id: STOP_ID, status: "SETTLED", revision: 3 } },
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
      budget: { zones: {}, path_budget: {
        tokens: { line: 1e9, triggered: false }, wall_clock: { line: 1e9, triggered: false } } },
      path_state: { current_path_id: "path-2" },
    }),
  });
  t.after(() => harness.dispose());
  const { result, nextCalled } = await harness.runPreStep(undefined, 2);
  assert.equal(nextCalled, true);
  assert.equal(result, undefined);
  assert.equal(harness.calls.admit.length, 1);
});

test("a cold-seeded hold leaves an unreleased reserved round to the bridge", async (t) => {
  const harness = createHarness({
    coldSeed: true,
    artifact: { tree_stop: { id: STOP_ID, status: "SETTLED", revision: 3 } },
    admit: () => ({ status: "HOLD", code: "NATIVE_RESUME_REQUIRED", artifact_revision: 1 }),
  });
  t.after(() => harness.dispose());
  const { result } = await harness.runPreStep(undefined, 2);
  assert.deepEqual(result, { kind: "reject" });
  assert.equal(harness.calls.admit.length, 1, "the bridge decides, not the adapter");
  assert.equal(harness.calls.adopt.length, 1);
  assert.equal(harness.calls.adopt[0].pause.pause_reason, "NATIVE_RESUME_REQUIRED");
});

test("tail and pause holds supervise the goal without blocking it", async (t) => {
  for (const code of ["NATIVE_RESUME_REQUIRED", "TREE_BUDGET_STOPPED", "TREE_STOP_MISMATCH"]) {
    await t.test(code, async (subtest) => {
      const harness = createHarness({
        admit: () => ({
          status: "HOLD", code, artifact_revision: 5,
          path_state: { current_path_id: "path-2" },
        }),
      });
      subtest.after(() => harness.dispose());
      const { result } = await harness.runPreStep();
      assert.deepEqual(result, { kind: "reject" });
      assert.equal(harness.calls.block.length, 0);
      assert.equal(harness.calls.adopt.length, 1);
      assert.equal(harness.calls.adopt[0].pause.pause_reason, code);
    });
  }
});

test("a held goal no longer freezes user messages or unaddressed steps", async (t) => {
  const harness = createHarness({ held: true });
  t.after(() => harness.dispose());

  const user = await harness.runPreStep([{ id: "manual", source: { kind: "user" } }], 2);
  assert.equal(user.nextCalled, true);
  assert.equal(user.result, undefined);
  assert.equal(harness.calls.block.length, 0);
  assert.equal(harness.calls.pause.length, 0);
  assert.equal(harness.calls.adopt.length, 0);
  assert.equal(harness.calls.admit.length, 0);

  const reserved = await harness.runPreStep(undefined, 2);
  assert.deepEqual(reserved.result, { kind: "reject" });
  assert.equal(harness.calls.admit.length, 0);
  assert.deepEqual(harness.calls.isGoalHeld.at(-1), ["session-1", "goal-fix688"]);
});

test("a no-reservation step never re-runs admission, even in the same turn", async (t) => {
  const harness = createHarness({
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT, budget: { zones: {} },
    }),
  });
  t.after(() => harness.dispose());
  const first = await harness.runPreStep(undefined, 1);
  assert.equal(first.nextCalled, true);
  assert.equal(harness.calls.admit.length, 1);

  const manual = await harness.runPreStep([{ id: "manual", source: { kind: "user" } }], 1);
  assert.equal(manual.nextCalled, true);
  assert.equal(manual.result, undefined);
  assert.equal(harness.calls.admit.length, 1);
});

test("completion is held only for the paused goal ref", (t) => {
  const harness = createHarness({ held: true });
  t.after(() => harness.dispose());
  const ref = { id: harness.goal.id, revision: harness.goal.revision };
  assert.throws(() => harness.service.complete(harness.agent, ref), /TREE_BUDGET_STOPPED/u);
  assert.deepEqual(harness.calls.isGoalHeld.at(-1), ["session-1", "goal-fix688"]);
  assert.equal(harness.calls.completePolicy.length, 0);
});

test("completion for a goal that is not held still runs the completion policy", (t) => {
  const harness = createHarness({ held: false });
  t.after(() => harness.dispose());
  const ref = { id: harness.goal.id, revision: harness.goal.revision };
  const result = harness.service.complete(harness.agent, ref);
  assert.equal(harness.calls.completePolicy.length, 1);
  assert.ok(harness.calls.complete);
  assert.deepEqual(harness.calls.isGoalHeld.at(-1), ["session-1", "goal-fix688"]);
  assert.equal(result, undefined);
});

test("registration records resume/edit capability bits and discloses a missing recovery API", (t) => {
  const missing = createHarness({ withResume: false, withEdit: false });
  t.after(() => missing.dispose());
  assert.equal(missing.registration.registered, true);
  assert.deepEqual(missing.registration.capabilities, { resume: false, edit: false });
  assert.ok(missing.logs.some((line) => line.includes("GOAL_RECOVERY_API_UNAVAILABLE")));

  const present = createHarness();
  t.after(() => present.dispose());
  assert.deepEqual(present.registration.capabilities, { resume: true, edit: true });
  assert.ok(!present.logs.some((line) => line.includes("GOAL_RECOVERY_API_UNAVAILABLE")));
});

test("a staged round-limit edit travels on the next admit request and is acknowledged", async (t) => {
  const harness = createHarness({
    staged: ROUND_LIMIT_EDIT,
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
      round_limit_extension_recorded: true, budget: { zones: {} },
    }),
  });
  t.after(() => harness.dispose());
  const { result, nextCalled } = await harness.runPreStep();
  assert.equal(nextCalled, true);
  assert.equal(result, undefined);
  assert.equal(harness.calls.admit.length, 1);
  assert.deepEqual(harness.calls.admit[0].request.adapter_round_limit_edit, ROUND_LIMIT_EDIT);
  assert.deepEqual(harness.calls.ack, [["session-1", "goal-fix688"]]);
});

test("admit requests omit the optional round-limit edit when nothing is staged", async (t) => {
  const harness = createHarness({
    admit: () => ({
      status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT, budget: { zones: {} },
    }),
  });
  t.after(() => harness.dispose());
  await harness.runPreStep();
  assert.equal(Object.hasOwn(harness.calls.admit[0].request, "adapter_round_limit_edit"), false);
  assert.equal(harness.calls.ack.length, 0);
});
