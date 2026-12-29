import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, renameSync, rmSync, truncateSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

const { createGoalTreeBudget } = await import("../lib/dsh-native/goal-tree-budget.js");
const { registerGoalAdmission } = await import("../lib/dsh-native/goal-admission.js");

const GOAL_ID = "goal-fix688";
const SESSION_ID = "session-1";
const CONTRACT = "c".repeat(64);
const STOP_ID = "d".repeat(32);
const ROUND_LIMIT_EDIT = Object.freeze({
  old_max_rounds: 256,
  new_max_rounds: 384,
  rounds_started: 256,
  reason: "resume_after_rounds_exhausted",
});

const delay = (ms = 80) => new Promise((resolve) => setTimeout(resolve, ms));
const flush = () => new Promise((resolve) => setImmediate(resolve));
async function waitUntil(check, what, timeoutMs = 2000) {
  for (let waited = 0; waited <= timeoutMs; waited += 10) {
    if (check()) return;
    await delay(10);
  }
  assert.fail(`timed out after ${timeoutMs}ms waiting for ${what}`);
}
const artifactPath = (root) => path.join(root, ".governance", "goal-bridge", `${GOAL_ID}.json`);

function usageEvents(tokens = 100, wallMs = 1, openTurn = false) {
  const events = [
    { type: "goal/change", time: 1000, data: { operation: "create", goal: { id: GOAL_ID } } },
    { type: "turn/start", time: 1001, data: { turn: 1 } },
    { type: "user/message", time: 1002, data: { source: { kind: "goal", goalId: GOAL_ID, round: 1 } } },
    { type: "assistant/message", time: 1003, data: { turn: 1, usage: { totalTokens: tokens } } },
    { type: "step/start", time: 1004, data: {} },
  ];
  if (!openTurn) {
    events.push({ type: "step/end", time: 1004 + wallMs, data: {} });
    events.push({ type: "turn/end", time: 1005 + wallMs, data: { turn: 1 } });
  }
  return events;
}

function allowOutcome(pathId, { tokensLine = 50, tokensTriggered = false, wallLine = 100,
  zonesWall = 3600 } = {}) {
  return {
    status: "ALLOW", code: "ADMITTED", contract_sha256: CONTRACT,
    budget: {
      zones: {
        tokens: { limit: 1000, zone: "safe" },
        wall_clock: { limit: zonesWall, zone: "safe" },
      },
      path_budget: {
        tokens: { baseline: 0, allowance: tokensLine, line: tokensLine, triggered: tokensTriggered },
        wall_clock: { baseline: 0, allowance: wallLine, line: wallLine, triggered: false },
      },
    },
    path_state: { current_path_id: pathId },
  };
}

function supervisionPause(code, { artifactRevision = 6, pathId = "path-2", treeStop = null,
  triggerId = null, menu = [] } = {}) {
  return {
    pause_reason: code,
    path_id_at_pause: pathId,
    artifact_revision_at_pause: artifactRevision,
    paused_at: "2026-12-16T00:00:00.000Z",
    tree_stop: treeStop,
    trigger_id: triggerId,
    switch_menu: menu,
  };
}

function exhaustedError(goal) {
  return Object.assign(
    new Error(`goal "${goal.id}" exhausted ${goal.maxGoalRounds} goal rounds; increase maxGoalRounds before resuming`),
    { code: "GOAL_INVALID_TRANSITION" },
  );
}

function createHarness({ withResume = true, withEdit = true, policy, roundsStarted = 0,
  wallMs = 1, openTurn = false, agentStatus = "idle", pauseThrows = false, resumeFailure = null,
  editError = false, editNoEffect = false, getAfterEditThrows = false, cancelStops = true,
  goalOverrides = {} } = {}) {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix688-budget-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  const goal = {
    id: GOAL_ID, revision: 3, roundsStarted, maxGoalRounds: 256,
    phase: "active", activation: "armed", objective: "Fix 688", ...goalOverrides,
  };
  const calls = { pause: [], resume: [], edit: [], interrupt: [], cancel: [], policy: [], flush: 0,
    block: [] };
  const logs = [];
  const handlers = new Map();
  let open = openTurn;
  const session = {
    id: SESSION_ID,
    header: { id: SESSION_ID, origin: "desk" },
    inheritedEventCount: 0,
    seq: 1,
    snapshotEvents: () => usageEvents(100, wallMs, open),
  };
  const agent = {
    session,
    status: agentStatus,
    cancel: (...args) => {
      calls.cancel.push(args);
      if (cancelStops) {
        agent.status = "idle";
        open = false;
      }
    },
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  let edited = false;
  const ctx = {
    sessions: {
      get: (id) => (id === SESSION_ID ? session : undefined),
      flush: async () => { calls.flush += 1; return true; },
    },
    sessionPersistence: {
      open: async (id) => ({
        header: { id },
        read: async (seq) => ({ events: [{ seq }] }),
        close: async () => {},
      }),
    },
    agents: { get: (id) => (id === SESSION_ID ? agent : undefined) },
    subagents: { interrupt: (...args) => calls.interrupt.push(args) },
    goals: {
      get: () => {
        if (edited && (getAfterEditThrows === true || getAfterEditThrows?.value === true)) {
          throw new Error("goal unavailable after edit");
        }
        return { ...goal };
      },
      pause: (a, ref) => {
        calls.pause.push({ ref });
        if (pauseThrows) {
          throw Object.assign(new Error(`goal "${goal.id}" is not active`), { code: "GOAL_INVALID_TRANSITION" });
        }
        if (goal.phase === "active") {
          goal.phase = "paused";
          goal.activation = "disarmed";
          goal.revision += 1;
        }
      },
      block: (a, ref, reason) => {
        calls.block.push({ ref, reason });
        goal.phase = "blocked";
        goal.activation = "disarmed";
        goal.revision = ref.revision + 1;
      },
    },
    logger: { info: (message) => logs.push(message), warn: (message) => logs.push(message) },
    on: (name, handler) => { handlers.set(name, handler); return () => {}; },
  };
  const resumeImpl = (a, ref) => {
    calls.resume.push({ ref });
    if (resumeFailure === "exhausted") throw exhaustedError(goal);
    if (resumeFailure === "other") {
      throw Object.assign(new Error("goal resume rejected"), { code: "GOAL_INVALID_TRANSITION" });
    }
    if (calls.resume.length === 1 && goal.roundsStarted >= goal.maxGoalRounds) throw exhaustedError(goal);
    goal.revision = ref.revision + 1;
  };
  const editImpl = (a, ref, request) => {
    calls.edit.push({ ref, request });
    if (editError) throw Object.assign(new Error("goal edit rejected"), { code: "GOAL_INVALID_TRANSITION" });
    edited = true;
    goal.revision = ref.revision + 1;
    if (!editNoEffect) goal.maxGoalRounds = request.maxGoalRounds;
  };
  if (withResume) ctx.goals.resume = resumeImpl;
  if (withEdit) ctx.goals.edit = editImpl;
  const policyAnswer = policy ?? (async () => ({ status: "HOLD", code: "TREE_BUDGET_NOT_REACHED" }));
  const budget = createGoalTreeBudget(ctx);
  assert.ok(budget, "tree budget must register with the fake host");
  const policyCall = async (projectRoot, request) => {
    calls.policy.push(request);
    return policyAnswer(request);
  };
  const request = {
    schema_version: 1, action: "admit", session_id: SESSION_ID, goal_id: GOAL_ID,
    revision: goal.revision, objective: goal.objective, max_rounds: goal.maxGoalRounds, usage: { rounds: 0 },
  };
  const watch = (outcome, overrides = {}) => budget.watch({
    agent, root, request: { ...request, ...overrides }, outcome, policy: policyCall,
  });
  const adopt = (code, options, outcomeExtra = {}) => {
    // Real pauses leave the native goal paused; the harness mirrors that so
    // recover() never resumes an active goal (FIX-734 P1).
    if (goal.phase === "active") {
      goal.phase = "paused";
      goal.activation = "disarmed";
    }
    return budget.adopt({
      agent, root, request,
      outcome: {
        status: "HOLD", code, artifact_revision: options?.artifactRevision ?? 6,
        path_state: { current_path_id: options?.pathId ?? "path-2" }, ...outcomeExtra,
      },
      pause: supervisionPause(code, options),
      policy: policyCall,
    });
  };
  const writeArtifact = ({ state = "RUNNING", revision, lastRecovery, pathId = "path-3",
    switchPending = false, parked = false } = {}) => {
    const pathState = { current_path_id: pathId, switch_pending: switchPending, parked };
    if (lastRecovery !== undefined) pathState.last_recovery_revision = lastRecovery;
    const target = path.join(root, ".governance", "goal-bridge", `${GOAL_ID}.json`);
    const temp = `${target}.tmp`;
    writeFileSync(temp, JSON.stringify({
      goal_id: GOAL_ID, state, revision, path_state: pathState,
    }));
    renameSync(temp, target);
  };
  const trigger = () => {
    const handler = handlers.get("session/event");
    handler(session, { type: "assistant/message", time: Date.now(), data: { turn: 1 } });
  };
  const dispose = () => { try { budget.dispose(); } catch { /* teardown */ } rmSync(root, { recursive: true, force: true }); };
  return { root, goal, request, calls, logs, handlers, agent, session, ctx, policyCall, budget,
    watch, adopt, writeArtifact, trigger, dispose };
}

test("TREE_BUDGET_REMINDER clears the stop, records the dimension and never pauses", async (t) => {
  const harness = createHarness({
    policy: async (request) => ({
      status: "ALLOW", code: "TREE_BUDGET_REMINDER", contract_sha256: CONTRACT,
      path_budget: { tokens: { line: 50, triggered: true } },
      path_state: { current_path_id: "path-1" }, artifact_revision: 4,
      ...(request.action === "tree-stop" ? { reminder: "budget line crossed with progress" } : {}),
    }),
  });
  t.after(() => harness.dispose());

  assert.equal(harness.watch(allowOutcome("path-1")), true);
  await waitUntil(() => harness.logs.some((line) => line.includes("TREE_BUDGET_REMINDER")),
    "the reminder disposition");
  assert.equal(harness.calls.policy.length, 1);
  assert.equal(harness.calls.policy[0].action, "tree-stop");
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
  assert.equal(harness.calls.pause.length, 0);
  assert.equal(harness.calls.cancel.length, 0);
  assert.ok(harness.logs.some((line) => line.includes("TREE_BUDGET_REMINDER")));

  assert.equal(harness.watch(allowOutcome("path-1", { tokensTriggered: true })), false);
  await delay();
  assert.equal(harness.calls.policy.length, 1, "the same path must not retrigger the reminded dimension");

  assert.equal(harness.watch(allowOutcome("path-1", { tokensTriggered: false })), true);
  await waitUntil(() => harness.calls.policy.length === 2, "the re-armed tree-stop submission");
  assert.equal(harness.calls.policy.length, 2, "an original-path reopen re-arms the reminded dimension");

  assert.equal(harness.watch(allowOutcome("path-2")), true);
  await waitUntil(() => harness.calls.policy.length === 3, "the new-path tree-stop submission");
  assert.equal(harness.calls.policy.length, 3, "a new path resets the reminded dimensions");
});

for (const code of ["TREE_BUDGET_STOPPED", "PATH_SWITCH_REQUIRED", "GOAL_PARKED"]) {
  test(`${code} from the tree budget path pauses, settles the tail and supervises recovery`, async (t) => {
    const harness = createHarness({
      policy: async (request) => {
        if (request.action === "tree-stop") {
          return {
            status: "HOLD", code,
            tree_stop: { id: request.tree.id, status: "PENDING", revision: request.revision },
            path_state: { current_path_id: "path-2" }, artifact_revision: 6,
            switch_menu: [], trigger_id: "trigger-1",
          };
        }
        return {
          status: "HOLD", code: "TREE_TAIL_RECORDED",
          tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision },
        };
      },
    });
    t.after(() => harness.dispose());

    assert.equal(harness.watch(allowOutcome("path-1")), true);
    await waitUntil(() => harness.calls.policy.length === 2, "the tree-stop and tree-settle submissions");
    assert.equal(harness.calls.pause.length, 1);
    assert.deepEqual(harness.calls.policy.map((request) => request.action), ["tree-stop", "tree-settle"]);
    assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);

    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    harness.trigger();
    await waitUntil(() => harness.calls.resume.length === 1, "the supervised resume");
    assert.equal(harness.calls.resume.length, 1);
    assert.deepEqual(harness.calls.resume[0].ref, { id: GOAL_ID, revision: 4 });
    assert.ok(harness.logs.some((line) => line.includes("GOAL_RESUMED")));
  });
}

test("a recovered tree path admits its newer native round instead of creating a stale stop", async (t) => {
  const harness = createHarness({
    wallMs: 1500,
    policy: async (request) => {
      if (request.action === "tree-stop") {
        return {
          status: "HOLD", code: "PATH_SWITCH_REQUIRED",
          tree_stop: { id: request.tree.id, status: "PENDING", revision: request.revision },
          path_state: { current_path_id: "path-1" }, artifact_revision: 6,
          switch_menu: [], trigger_id: "trigger-1",
        };
      }
      return {
        status: "HOLD", code: "TREE_TAIL_RECORDED",
        tree_stop: { id: request.tree.id, status: "INCOMPLETE", revision: request.revision },
      };
    },
  });
  t.after(() => harness.dispose());

  assert.equal(harness.watch(allowOutcome("path-1", { tokensLine: 50, wallLine: 1e9, zonesWall: 1e9 })), true);
  await waitUntil(() => harness.calls.policy.length === 2, "the tree-stop and tree-settle submissions");
  assert.deepEqual(harness.calls.policy.map((request) => request.action), ["tree-stop", "tree-settle"]);
  assert.equal(harness.calls.pause.length, 1);

  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-2" });
  harness.trigger();
  await waitUntil(() => harness.calls.resume.length === 1, "the supervised resume");
  assert.equal(harness.calls.resume.length, 1);

  const rescued = harness.watch(
    allowOutcome("path-2", { tokensLine: 1e9, wallLine: 2.5, zonesWall: 1 }),
    { revision: harness.goal.revision },
  );
  assert.equal(rescued, false, "the ALLOWed newer round must not be rejected again");
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
  await delay();
  assert.equal(harness.calls.policy.length, 2, "no stale tree-stop may be submitted after recovery");
});

test("admission-path supervision recovers after a new path is registered", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.equal(harness.calls.resume.length, 0);

  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.trigger();
  await waitUntil(() => harness.calls.resume.length === 1, "the admission-path supervised resume");
  assert.equal(harness.calls.pause.length, 0, "the admission path already paused before adopting");
  assert.equal(harness.calls.resume.length, 1);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
});

test("the same recovery gate resumes an original-path reopen by revision", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-2" });
  harness.adopt("GOAL_PARKED");
  await waitUntil(() => harness.calls.resume.length === 1, "the original-path reopen resume");
  assert.equal(harness.calls.resume.length, 1);
});

test("no recovery while parking, switching, the tail or the bridge revision still block it", async (t) => {
  const cases = [
    ["parked bridge state", { state: "PARKED", revision: 7, lastRecovery: 7 }],
    ["switch_pending", { revision: 7, lastRecovery: 7, switchPending: true }],
    ["parked flag", { revision: 7, lastRecovery: 7, parked: true }],
    ["bridge revision not advanced", { revision: 6, lastRecovery: 7 }],
    ["last recovery revision not advanced", { revision: 7, lastRecovery: 6 }],
    ["missing last recovery revision", { revision: 7 }],
  ];
  for (const [name, artifact] of cases) {
    await t.test(name, async (subtest) => {
      const harness = createHarness();
      subtest.after(() => harness.dispose());
      harness.writeArtifact(artifact);
      harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
      harness.trigger();
      await delay();
      assert.equal(harness.calls.resume.length, 0);
    });
  }
});

test("exhausted native rounds are extended by half (rounded up, at least one) after re-reading the revision", async (t) => {
  const harness = createHarness({ roundsStarted: 256 });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7 });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  await waitUntil(() => harness.calls.resume.length === 2, "the post-edit resume");
  assert.equal(harness.calls.resume.length, 2);
  assert.deepEqual(harness.calls.resume.map((call) => call.ref.revision), [3, 4]);
  assert.equal(harness.calls.edit.length, 1);
  assert.deepEqual(harness.calls.edit[0].ref, { id: GOAL_ID, revision: 3 });
  assert.deepEqual(harness.calls.edit[0].request, { maxGoalRounds: 384 });
  assert.deepEqual(harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID), ROUND_LIMIT_EDIT);
  harness.budget.ackRoundLimitEdit(SESSION_ID, GOAL_ID);
  assert.equal(harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID), null);
});

test("missing resume/edit capabilities disclose GOAL_RECOVERY_API_UNAVAILABLE and never recover", async (t) => {
  const harness = createHarness({ withResume: false, withEdit: false });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7 });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  harness.trigger();
  await delay();
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.ok(harness.logs.some((line) => line.includes("GOAL_RECOVERY_API_UNAVAILABLE")));
});

test("a PENDING tree tail keeps the supervision parked even when the bridge released a new path", async (t) => {
  const harness = createHarness({
    policy: async () => ({ status: "HOLD", code: "TREE_STOP_MISMATCH" }),
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7 });
  harness.adopt("PATH_SWITCH_REQUIRED", {
    artifactRevision: 6,
    treeStop: { id: STOP_ID, status: "PENDING", revision: 3 },
  });
  harness.trigger();
  await delay();
  assert.equal(harness.calls.resume.length, 0);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
});

test("supervision is scoped to the goal and registers no session-level llm/stream gate", (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
  harness.adopt("PATH_SWITCH_REQUIRED");
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, "goal-other"), false);
  assert.equal(harness.budget.isGoalHeld("session-other", GOAL_ID), false);
  assert.equal(harness.handlers.has("llm/stream"), false);
});

test("a paused goal publishes the path-switch notice and clears it after recovery", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  const menu = [{ id: "narrow-step", description: "smaller step" }];
  harness.adopt("PATH_SWITCH_REQUIRED", {
    artifactRevision: 6, pathId: "path-2", triggerId: "trigger-1", menu,
  }, { trigger_id: "trigger-1", switch_menu: menu });

  const notice = harness.budget.goalNotice(SESSION_ID);
  assert.match(notice, /goal-fix688/u);
  assert.match(notice, /PATH_SWITCH_REQUIRED/u);
  assert.match(notice, /path-2/u);
  assert.match(notice, /trigger-1/u);
  assert.match(notice, /artifact_revision=6/u);
  assert.match(notice, /narrow-step:smaller step/u);
  assert.match(notice, /not blocked/u);
  assert.equal(harness.budget.goalNotice("session-other"), "");

  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.trigger();
  await waitUntil(() => harness.calls.resume.length === 1, "the supervised resume");
  assert.equal(harness.calls.resume.length, 1);
  assert.equal(harness.budget.goalNotice(SESSION_ID), "");
});

test("a failed pause and cancel fall back to blocking only the goal", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({
    openTurn: true, agentStatus: "running", pauseThrows: true, cancelStops: false,
    policy: async (request) => request.action === "tree-stop"
      ? { status: "HOLD", code: "PATH_SWITCH_REQUIRED",
        tree_stop: { id: request.tree.id, status: "PENDING", revision: request.revision },
        path_state: { current_path_id: "path-2" }, artifact_revision: 6 }
      : { status: "HOLD", code: "TREE_TAIL_RECORDED",
        tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision } },
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 0, pathId: "path-1" });

  assert.equal(harness.watch(allowOutcome("path-1", { tokensLine: 50, wallLine: 1e9, zonesWall: 1e9 })), true);
  await flush();
  t.mock.timers.tick(8500);
  await waitUntil(() => harness.calls.block.length === 1, "the TREE_BUDGET_STOP_FAILED fallback");

  assert.equal(harness.calls.block.length, 1);
  assert.equal(harness.calls.block[0].reason.code, "governance-tree-budget");
  assert.match(harness.calls.block[0].reason.message, /TREE_BUDGET_STOP_FAILED/u);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.match(harness.budget.goalNotice(SESSION_ID), /TREE_BUDGET_STOP_FAILED/u);
  assert.doesNotMatch(harness.budget.goalNotice(SESSION_ID), /remains paused/u);
  assert.match(harness.budget.goalNotice(SESSION_ID), /ruling --authorized-by/u);
});

test("a recovered goal does not rebuild a stop from the old path line", async (t) => {
  const harness = createHarness({
    policy: async (request) => request.action === "tree-stop"
      ? { status: "HOLD", code: "PATH_SWITCH_REQUIRED",
        tree_stop: { id: request.tree.id, status: "PENDING", revision: request.revision },
        path_state: { current_path_id: "path-1" }, artifact_revision: 6 }
      : { status: "HOLD", code: "TREE_TAIL_RECORDED",
        tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision } },
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-1" });
  assert.equal(harness.watch(allowOutcome("path-1")), true);
  await waitUntil(() => harness.calls.policy.length === 2, "the tree-stop and tree-settle submissions");
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-2" });
  harness.trigger();
  await waitUntil(() => harness.calls.resume.length === 1, "the supervised resume");
  const before = harness.calls.policy.length;
  harness.trigger();
  await delay();
  assert.equal(harness.calls.policy.length, before, "no stale stop may be rebuilt from the old path lines");
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
});

test("several no-reservation steps after recovery do not re-hold the goal", async (t) => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix688-p11-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  const goal = {
    id: GOAL_ID, revision: 1, roundsStarted: 0, maxGoalRounds: 1, objective: "Fix 688",
    phase: "active", activation: "armed",
  };
  const calls = { pause: [], resume: [], edit: [], admit: [], block: [], policy: [] };
  const logs = [];
  const handlers = new Map();
  const events = [
    { type: "goal/change", time: 1000, data: { operation: "create", goal: { id: GOAL_ID } } },
    { type: "turn/start", time: 1001, data: { turn: 1 } },
    { type: "user/message", time: 1002, data: { source: { kind: "goal", goalId: GOAL_ID, round: 1 } } },
    { type: "assistant/message", time: 1003, data: { turn: 1, usage: { totalTokens: 100 } } },
    { type: "step/start", time: 1004, data: {} },
    { type: "step/end", time: 1005, data: {} },
    { type: "turn/end", time: 1006, data: { turn: 1 } },
  ];
  const session = {
    id: SESSION_ID, header: { cwd: root, origin: "desk" }, inheritedEventCount: 0,
    seq: events.length, snapshotEvents: (start, end) => events.slice(start, end),
  };
  const agent = {
    session, status: "idle", cancel: () => {},
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const service = {};
  service.complete = function complete(agent, ref) {};
  const original = Symbol.for("cordis.original");
  let stopId = null;
  const ctx = {
    goals: {
      [original]: service,
      get: () => ({ ...goal }),
      block: (a, ref) => { calls.block.push(ref); goal.phase = "blocked"; goal.revision = ref.revision + 1; },
      pause: (a, ref) => {
        calls.pause.push(ref);
        if (goal.phase === "active") { goal.phase = "paused"; goal.activation = "disarmed"; goal.revision += 1; }
      },
      resume: (a, ref) => {
        calls.resume.push(ref); goal.phase = "active"; goal.activation = "armed"; goal.revision = ref.revision + 1;
      },
      edit: (a, ref, request) => { calls.edit.push(request); goal.maxGoalRounds = request.maxGoalRounds; goal.revision = ref.revision + 1; },
    },
    sessions: { get: () => session, flush: async () => true },
    sessionPersistence: {
      open: async () => ({ header: { id: SESSION_ID }, read: async () => ({ events: [] }), close: async () => {} }),
    },
    agents: { get: () => agent },
    subagents: { interrupt: () => {} },
    on: (name, handler) => { handlers.set(name, handler); return () => handlers.delete(name); },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; }, refreshContext() {},
    },
    logger: { info: (message) => logs.push(message), warn: (message) => logs.push(message) },
  };
  const writeBridge = (revision, pathId, lastRecovery, treeStop) => {
    const target = path.join(root, ".governance", "goal-bridge", `${GOAL_ID}.json`);
    const temp = `${target}.tmp`;
    writeFileSync(temp, JSON.stringify({
      goal_id: GOAL_ID, state: "RUNNING", revision, native_dsh: { session_id: SESSION_ID },
      path_state: { current_path_id: pathId, switch_pending: false, parked: false,
        last_recovery_revision: lastRecovery },
      ...(treeStop ? { tree_stop: treeStop } : {}),
    }));
    renameSync(temp, target);
  };
  const treePolicy = async (_projectRoot, request) => {
    calls.policy.push(request.action);
    if (request.action === "tree-stop") {
      stopId = request.tree.id;
      return { status: "HOLD", code: "PATH_SWITCH_REQUIRED",
        tree_stop: { id: stopId, status: "PENDING", revision: request.revision },
        path_state: { current_path_id: "path-1" }, artifact_revision: 1 };
    }
    return { status: "HOLD", code: "TREE_TAIL_RECORDED",
      tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision } };
  };
  writeBridge(1, "path-1", 0, null);
  const budget = createGoalTreeBudget(ctx);
  let outcome = {
    status: "ALLOW", code: "ADMITTED", contract_sha256: "a".repeat(64),
    budget: { zones: {}, path_budget: {
      tokens: { line: 50, triggered: false }, wall_clock: { line: 100, triggered: false } } },
    path_state: { current_path_id: "path-1" },
  };
  const admission = registerGoalAdmission(ctx, {
    admit: async (projectRoot, request) => { calls.admit.push(request); return outcome; },
    completePolicy: () => ({ status: "ALLOW", code: "DELIVERY_ACCEPTED", contract_sha256: "a".repeat(64) }),
    tree: () => budget,
  });
  t.after(() => {
    try { admission.dispose?.(); } catch { /* teardown */ }
    try { budget.dispose(); } catch { /* teardown */ }
    rmSync(root, { recursive: true, force: true });
  });
  const run = async (messages, turn = 2) => {
    let entered = false;
    const result = await handlers.get("agent/pre-step")({ agent, messages, turn, signal: undefined },
      () => { entered = true; });
    return { result, entered };
  };
  const manual = [{ id: "manual", source: { kind: "user" } }];

  assert.equal(budget.watch({ agent, root, request: { goal_id: GOAL_ID, revision: 1, usage: { rounds: 0 } },
    outcome, policy: treePolicy }), true);
  await waitUntil(() => calls.policy.length === 2, "the tree-stop and tree-settle submissions");
  assert.equal(calls.pause.length, 1);
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.ok(stopId);

  writeBridge(2, "path-2", 2, { id: stopId, status: "SETTLED", revision: 2 });
  handlers.get("session/event")(session, { type: "assistant/message", time: Date.now(), data: { turn: 1 } });
  await waitUntil(() => calls.resume.length === 1, "the supervised resume");
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), false);

  for (let i = 0; i < 4; i += 1) {
    const step = await run(manual);
    assert.equal(step.entered, true);
    assert.equal(step.result, undefined);
  }
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), false,
    "no-reservation steps must not re-hold the recovered goal");
  assert.equal(calls.admit.length, 0);

  goal.roundsStarted = 1;
  outcome = { ...outcome, budget: { zones: {}, path_budget: {
    tokens: { line: 1000, triggered: false }, wall_clock: { line: 1000, triggered: false } } },
  path_state: { current_path_id: "path-2" } };
  const reserved = [{ id: "msg", source: { kind: "goal", goalId: GOAL_ID, revision: goal.revision, round: 2 } }];
  const next = await run(reserved);
  assert.equal(next.entered, true);
  assert.equal(calls.admit.length, 1);
});

test("a cold-seeded two-file hold lets a recovered reserved round reach admit", async (t) => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix688-p12-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  writeFileSync(path.join(root, ".governance", "goal-bridge", `${GOAL_ID}.json`), JSON.stringify({
    goal_id: GOAL_ID, state: "RUNNING", revision: 3, native_dsh: { session_id: SESSION_ID },
    path_state: { current_path_id: "path-2", last_recovery_revision: 2 },
    tree_stop: { id: "b".repeat(32), status: "SETTLED", revision: 2 },
  }));
  const goal = {
    id: GOAL_ID, revision: 6, roundsStarted: 0, maxGoalRounds: 2, objective: "Fix 688",
    phase: "active", activation: "armed",
  };
  const calls = { pause: [], resume: [], edit: [], admit: [], block: [], policy: [] };
  const handlers = new Map();
  const events = [
    { type: "goal/change", time: 1000, data: { operation: "create", goal: { id: GOAL_ID } } },
    { type: "turn/start", time: 1001, data: { turn: 1 } },
    { type: "user/message", time: 1002, data: { source: { kind: "goal", goalId: GOAL_ID, round: 1 } } },
  ];
  const session = {
    id: SESSION_ID, header: { cwd: root, origin: "desk" }, inheritedEventCount: 0,
    seq: events.length, snapshotEvents: (start, end) => events.slice(start, end),
  };
  const agent = {
    session, status: "idle", cancel: () => {},
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const service = {};
  service.complete = function complete(agent, ref) {};
  const original = Symbol.for("cordis.original");
  const ctx = {
    goals: {
      [original]: service,
      get: () => ({ ...goal }),
      block: (a, ref) => { calls.block.push(ref); },
      pause: (a, ref) => { calls.pause.push(ref); },
      resume: (a, ref) => { calls.resume.push(ref); },
      edit: (a, ref, request) => { calls.edit.push(request); },
    },
    sessions: { get: () => session, flush: async () => true },
    sessionPersistence: {
      open: async () => ({ header: { id: SESSION_ID }, read: async () => ({ events: [] }), close: async () => {} }),
    },
    agents: { get: () => agent },
    subagents: { interrupt: () => {} },
    on: (name, handler) => { handlers.set(name, handler); return () => handlers.delete(name); },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; }, refreshContext() {},
    },
    logger: { info: () => {}, warn: () => {} },
  };
  const treePolicy = async (_projectRoot, request) => ({
    status: "HOLD", code: "TREE_TAIL_RECORDED",
    tree_stop: { id: request.tree?.id ?? "a".repeat(32), status: "SETTLED", revision: request.revision },
  });
  const budget = createGoalTreeBudget(ctx);
  const admission = registerGoalAdmission(ctx, {
    admit: async (projectRoot, request) => {
      calls.admit.push(request);
      return { status: "ALLOW", code: "ADMITTED", contract_sha256: "a".repeat(64),
        budget: { zones: {}, path_budget: {
          tokens: { line: 1e9, triggered: false }, wall_clock: { line: 1e9, triggered: false } } },
        path_state: { current_path_id: "path-2" } };
    },
    completePolicy: () => ({ status: "ALLOW", code: "DELIVERY_ACCEPTED", contract_sha256: "a".repeat(64) }),
    tree: () => budget,
  });
  t.after(() => {
    try { admission.dispose?.(); } catch { /* teardown */ }
    try { budget.dispose(); } catch { /* teardown */ }
    rmSync(root, { recursive: true, force: true });
  });
  assert.equal(budget.watch({ agent, root, request: { goal_id: GOAL_ID, revision: 6, usage: { rounds: 0 } },
    outcome: { status: "HOLD", cold_seed: true,
      tree_stop: { id: "b".repeat(32), status: "SETTLED", revision: 2 },
      path_state: { current_path_id: "path-2" } },
    policy: treePolicy }), true);
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.equal(budget.isColdSeeded(SESSION_ID, GOAL_ID), true);

  let entered = false;
  const result = await handlers.get("agent/pre-step")({
    agent, messages: [{ id: "msg", source: { kind: "goal", goalId: GOAL_ID, revision: 6, round: 1 } }],
    turn: 2, signal: undefined,
  }, () => { entered = true; });
  assert.equal(result, undefined);
  assert.equal(entered, true);
  assert.equal(calls.admit.length, 1, "the cold-seeded hold must not block the recovered round");
});

test("a cold-seeded hold is marked and clears on adopt while a transient tail hold asks for no new path", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 1, lastRecovery: 0, pathId: "path-1" });
  const cold = harness.budget.watch({
    agent: harness.agent, root: harness.root, request: harness.request,
    outcome: { status: "HOLD", cold_seed: true,
      tree_stop: { id: STOP_ID, status: "SETTLED", revision: 2 },
      path_state: { current_path_id: "path-2", pending_switch: { trigger_id: "trigger-9" } } },
    policy: harness.policyCall,
  });
  assert.equal(cold, true);
  assert.equal(harness.budget.isColdSeeded(SESSION_ID, GOAL_ID), true);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  const seeded = harness.budget.goalNotice(SESSION_ID);
  assert.match(seeded, /path-2/u);
  assert.match(seeded, /trigger-9/u);

  assert.equal(harness.adopt("NATIVE_RESUME_REQUIRED", { artifactRevision: 6, pathId: "path-2" }), true);
  assert.equal(harness.budget.isColdSeeded(SESSION_ID, GOAL_ID), false);
  const transient = harness.budget.goalNotice(SESSION_ID);
  assert.match(transient, /NATIVE_RESUME_REQUIRED/u);
  assert.match(transient, /Do not register another path/u);
  assert.doesNotMatch(transient, /Register the new path/u);
});

test("a blocked bridge artifact replaces the stale path-switch notice", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6, pathId: "path-2" });
  assert.match(harness.budget.goalNotice(SESSION_ID), /Register the new path/u);

  harness.writeArtifact({ state: "BLOCKED", revision: 7, lastRecovery: 7, pathId: "path-2" });
  const notice = harness.budget.goalNotice(SESSION_ID);
  assert.match(notice, /BLOCKED/u);
  assert.match(notice, /ruling --authorized-by/u);
  assert.doesNotMatch(notice, /Register the new path/u);

  harness.trigger();
  await delay();
  assert.equal(harness.calls.resume.length, 0, "a blocked artifact stops recovery attempts");
});

test("the parked notice asks for new evidence instead of another path", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  harness.adopt("GOAL_PARKED", { artifactRevision: 6, pathId: "path-2" });
  const notice = harness.budget.goalNotice(SESSION_ID);
  assert.match(notice, /GOAL_PARKED/u);
  assert.match(notice, /new user information or new evidence/u);
  assert.doesNotMatch(notice, /Register the new path/u);
});

test("a successful cancel avoids the block fallback even when pause failed", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({
    openTurn: true, agentStatus: "running", pauseThrows: true, cancelStops: true,
    policy: async (request) => request.action === "tree-stop"
      ? { status: "HOLD", code: "PATH_SWITCH_REQUIRED",
        tree_stop: { id: request.tree.id, status: "PENDING", revision: request.revision },
        path_state: { current_path_id: "path-2" }, artifact_revision: 6 }
      : { status: "HOLD", code: "TREE_TAIL_RECORDED",
        tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision } },
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 0, pathId: "path-1" });

  assert.equal(harness.watch(allowOutcome("path-1", { tokensLine: 50, wallLine: 1e9, zonesWall: 1e9 })), true);
  await flush();
  t.mock.timers.tick(8500);
  await waitUntil(() => harness.calls.cancel.length === 1, "the in-flight cancel");

  assert.equal(harness.calls.cancel.length, 1);
  assert.equal(harness.calls.block.length, 0);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.doesNotMatch(harness.budget.goalNotice(SESSION_ID), /TREE_BUDGET_STOP_FAILED/u);
});

test("recovery failures are disclosed, never thrown, and can be triggered again", async (t) => {
  await t.test("missing artifact", async (subtest) => {
    const harness = createHarness();
    subtest.after(() => harness.dispose());
    assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
    assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_RECOVERY_FAILED/u);
    assert.equal(harness.calls.resume.length, 0);
    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    harness.adopt("PATH_SWITCH_REQUIRED");
    assert.equal(harness.calls.resume.length, 1);
  });

  await t.test("artifact too large", async (subtest) => {
    const harness = createHarness();
    subtest.after(() => harness.dispose());
    writeFileSync(artifactPath(harness.root), "");
    truncateSync(artifactPath(harness.root), 8 * 1024 * 1024 + 1);
    assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
    assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_ARTIFACT_TOO_LARGE/u);
    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    harness.adopt("PATH_SWITCH_REQUIRED");
    assert.equal(harness.calls.resume.length, 1);
  });

  await t.test("resume failure", async (subtest) => {
    const harness = createHarness({ resumeFailure: "other" });
    subtest.after(() => harness.dispose());
    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
    assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_RESUME_FAILED/u);
    assert.equal(harness.calls.resume.length, 1);
    harness.adopt("PATH_SWITCH_REQUIRED");
    assert.equal(harness.calls.resume.length, 2);
  });

  await t.test("edit failure", async (subtest) => {
    const harness = createHarness({ resumeFailure: "exhausted", editError: true });
    subtest.after(() => harness.dispose());
    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
    assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_EDIT_FAILED/u);
    assert.equal(harness.calls.edit.length, 1);
    harness.adopt("PATH_SWITCH_REQUIRED");
    assert.equal(harness.calls.edit.length, 2);
  });

  await t.test("revision re-read failure", async (subtest) => {
    const getAfterEditThrows = { value: true };
    const harness = createHarness({ resumeFailure: "exhausted", getAfterEditThrows });
    subtest.after(() => harness.dispose());
    harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
    assert.equal(harness.adopt("PATH_SWITCH_REQUIRED"), true);
    assert.match(harness.budget.goalNotice(SESSION_ID), /revision re-read failed/u);
    assert.ok(harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID), "the staged edit must survive");
    getAfterEditThrows.value = false;
    harness.adopt("PATH_SWITCH_REQUIRED");
    assert.equal(harness.calls.resume.length, 3);
    assert.equal(harness.calls.edit.length, 2);
  });
});

test("automatic round-limit edits stop at six per path", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({
    roundsStarted: 1000, goalOverrides: { maxGoalRounds: 100 }, resumeFailure: "exhausted",
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  assert.equal(harness.calls.edit.length, 1);
  for (let i = 0; i < 12 && !harness.budget.goalNotice(SESSION_ID).includes("GOAL_ROUND_LIMIT_EXTENSION_CAP"); i++) {
    t.mock.timers.tick(1000);
    await flush();
  }
  assert.equal(harness.calls.edit.length, 6);
  assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_ROUND_LIMIT_EXTENSION_CAP/u);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  t.mock.timers.tick(3000);
  await flush();
  assert.equal(harness.calls.edit.length, 6);
});

test("a new path event resets the round-limit extension cap", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({
    roundsStarted: 1000, goalOverrides: { maxGoalRounds: 100 }, resumeFailure: "exhausted",
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  for (let i = 0; i < 12 && !harness.budget.goalNotice(SESSION_ID).includes("GOAL_ROUND_LIMIT_EXTENSION_CAP"); i++) {
    t.mock.timers.tick(1000);
    await flush();
  }
  assert.equal(harness.calls.edit.length, 6);
  assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_ROUND_LIMIT_EXTENSION_CAP/u);

  harness.writeArtifact({ revision: 8, lastRecovery: 8, pathId: "path-4" });
  t.mock.timers.tick(1000);
  await waitUntil(() => harness.calls.edit.length === 7, "the new-path extension");
  assert.equal(harness.calls.edit.length, 7);
  assert.ok(!harness.budget.goalNotice(SESSION_ID).includes("GOAL_ROUND_LIMIT_EXTENSION_CAP"));
});

test("a new path event resets the recovery attempt counter", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({ resumeFailure: "other" });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  for (let i = 0; i < 70 && !harness.budget.goalNotice(SESSION_ID).includes("attempts=60"); i++) {
    t.mock.timers.tick(1000);
    await flush();
  }
  assert.equal(harness.calls.resume.length, 60);
  assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_RECOVERY_FAILED \(attempts=60\)/u);

  harness.writeArtifact({ revision: 8, lastRecovery: 8, pathId: "path-4" });
  t.mock.timers.tick(1000);
  await waitUntil(() => harness.calls.resume.length === 61, "the new-path recovery retry");
  assert.equal(harness.calls.resume.length, 61);
});

test("recovery attempts stop at sixty", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({ resumeFailure: "other" });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  for (let i = 0; i < 70 && !harness.budget.goalNotice(SESSION_ID).includes("attempts=60"); i++) {
    t.mock.timers.tick(1000);
    await flush();
  }
  assert.equal(harness.calls.resume.length, 60);
  assert.match(harness.budget.goalNotice(SESSION_ID), /GOAL_RECOVERY_FAILED \(attempts=60\)/u);
  assert.equal(harness.budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  t.mock.timers.tick(3000);
  await flush();
  assert.equal(harness.calls.resume.length, 60);
});

test("multiple automatic edits are reported FIFO across admits", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval", "Date"] });
  const harness = createHarness({
    roundsStarted: 1000, goalOverrides: { maxGoalRounds: 100 }, resumeFailure: "exhausted",
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  t.mock.timers.tick(1000);
  await waitUntil(() => harness.calls.edit.length === 2, "the second automatic edit");
  assert.equal(harness.calls.edit.length, 2);

  const first = harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID);
  assert.deepEqual(first, {
    old_max_rounds: 100, new_max_rounds: 150,
    rounds_started: 1000, reason: "resume_after_rounds_exhausted",
  });
  harness.budget.ackRoundLimitEdit(SESSION_ID, GOAL_ID);
  const second = harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID);
  assert.deepEqual(second, {
    old_max_rounds: 150, new_max_rounds: 225,
    rounds_started: 1000, reason: "resume_after_rounds_exhausted",
  });
  harness.budget.ackRoundLimitEdit(SESSION_ID, GOAL_ID);
  assert.equal(harness.budget.roundLimitEdit(SESSION_ID, GOAL_ID), null);
});

test("the bridge artifact cache re-reads after the artifact changes", async (t) => {
  const harness = createHarness();
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  harness.adopt("PATH_SWITCH_REQUIRED", { artifactRevision: 6 });
  assert.equal(harness.calls.resume.length, 0);
  harness.writeArtifact({ revision: 7, lastRecovery: 7, pathId: "path-3" });
  harness.trigger();
  await waitUntil(() => harness.calls.resume.length === 1, "the cache-refreshed resume");
  assert.equal(harness.calls.resume.length, 1);
});

test("adopting a persisted stop settles without re-sending tree-stop and keeps the pause revision", async (t) => {
  const harness = createHarness({
    policy: async (request) => request.action === "tree-settle"
      ? { status: "HOLD", code: "TREE_TAIL_RECORDED",
        tree_stop: { id: request.tree.id, status: "SETTLED", revision: request.revision } }
      : { status: "HOLD", code: "TREE_STOP_MISMATCH" },
  });
  t.after(() => harness.dispose());
  harness.writeArtifact({ revision: 6, lastRecovery: 6, pathId: "path-2" });
  assert.equal(harness.adopt("PATH_SWITCH_REQUIRED", {
    artifactRevision: 6,
    treeStop: { id: STOP_ID, status: "PENDING", revision: 2 },
  }), true);
  await waitUntil(() => harness.calls.policy.length === 1, "the adopted tree-settle submission");
  assert.deepEqual(harness.calls.policy.map((request) => request.action), ["tree-settle"]);
  assert.equal(harness.calls.policy[0].revision, 2);
  assert.equal(harness.calls.policy[0].tree.id, STOP_ID);
});

test("two-file integration releases the session, resumes and admits the newer native round", async (t) => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix688-integration-")));
  mkdirSync(path.join(root, ".governance", "goal-bridge"), { recursive: true });
  const goal = {
    id: GOAL_ID, revision: 1, roundsStarted: 0, maxGoalRounds: 1, objective: "Fix 688",
    phase: "active", activation: "armed",
  };
  const calls = { pause: [], resume: [], edit: [], admit: [], block: [] };
  const logs = [];
  const handlers = new Map();
  const events = [];
  const session = {
    id: SESSION_ID,
    header: { cwd: root, origin: "desk" },
    inheritedEventCount: 0,
    seq: 0,
    snapshotEvents: () => events,
  };
  const agent = {
    session, status: "idle", cancel: () => {},
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const service = {};
  service.complete = function complete(agent, ref) {};
  const original = Symbol.for("cordis.original");
  const ctx = {
    goals: {
      [original]: service,
      get: () => ({ ...goal }),
      block: (a, ref, reason) => {
        calls.block.push({ ref, reason });
        goal.phase = "blocked";
        goal.revision = ref.revision + 1;
      },
      pause: (a, ref) => {
        calls.pause.push(ref);
        if (goal.phase === "active") {
          goal.phase = "paused";
          goal.activation = "disarmed";
          goal.revision += 1;
        }
      },
      resume: (a, ref) => {
        calls.resume.push(ref);
        goal.phase = "active";
        goal.activation = "armed";
        goal.revision = ref.revision + 1;
      },
      edit: (a, ref, request) => {
        calls.edit.push({ ref, request });
        goal.maxGoalRounds = request.maxGoalRounds;
        goal.revision = ref.revision + 1;
      },
    },
    sessions: { get: (id) => (id === SESSION_ID ? session : undefined), flush: async () => true },
    sessionPersistence: {
      open: async (id) => ({
        header: { id },
        read: async (seq) => ({ events: [{ seq }] }),
        close: async () => {},
      }),
    },
    agents: { get: (id) => (id === SESSION_ID ? agent : undefined) },
    subagents: { interrupt: () => {} },
    on: (name, handler) => { handlers.set(name, handler); return () => handlers.delete(name); },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; },
      refreshContext() {},
    },
    logger: { info: (message) => logs.push(message), warn: (message) => logs.push(message) },
  };
  const writeBridge = (revision, pathId, lastRecovery) => {
    const target = artifactPath(root);
    const temp = `${target}.tmp`;
    writeFileSync(temp, JSON.stringify({
      goal_id: GOAL_ID, state: "RUNNING", revision,
      native_dsh: { session_id: SESSION_ID },
      path_state: { current_path_id: pathId, switch_pending: false, parked: false,
        last_recovery_revision: lastRecovery },
    }));
    renameSync(temp, target);
  };
  writeBridge(1, "path-1", 0);
  const budget = createGoalTreeBudget(ctx);
  let outcome = {
    status: "HOLD", code: "PATH_SWITCH_REQUIRED", artifact_revision: 1,
    path_state: { current_path_id: "path-1" }, trigger_id: "trigger-1",
    switch_menu: [{ id: "narrow-step", description: "smaller step" }],
  };
  const admission = registerGoalAdmission(ctx, {
    admit: async (projectRoot, request) => { calls.admit.push(request); return outcome; },
    completePolicy: () => ({ status: "ALLOW", code: "DELIVERY_ACCEPTED", contract_sha256: "a".repeat(64) }),
    tree: () => budget,
  });
  t.after(() => {
    try { admission.dispose?.(); } catch { /* teardown */ }
    try { budget.dispose(); } catch { /* teardown */ }
    rmSync(root, { recursive: true, force: true });
  });
  const run = async (messages, turn = 1) => {
    let entered = false;
    const result = await handlers.get("agent/pre-step")({ agent, messages, turn, signal: undefined },
      () => { entered = true; });
    return { result, entered };
  };
  const reservation = (revision, round) => [{
    id: "msg", source: { kind: "goal", goalId: GOAL_ID, revision, round },
  }];
  const manual = [{ id: "manual", source: { kind: "user" } }];

  assert.deepEqual((await run(reservation(1, 1))).result, { kind: "reject" });
  assert.equal(goal.phase, "paused");
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), true);
  assert.match(ctx.context.text({ agent }), /PATH_SWITCH_REQUIRED/u);
  assert.match(ctx.context.text({ agent }), /trigger-1/u);

  const user = await run(manual, 2);
  assert.equal(user.entered, true);
  assert.equal(user.result, undefined);

  const held = await run(reservation(2, 2), 2);
  assert.deepEqual(held.result, { kind: "reject" });
  assert.equal(calls.admit.length, 1);

  goal.roundsStarted = 1;
  writeBridge(2, "path-2", 2);
  handlers.get("session/event")(session, { type: "assistant/message", time: Date.now(), data: { turn: 1 } });
  await waitUntil(() => calls.resume.length === 1, "the integrated supervised resume");
  assert.equal(calls.resume.length, 1);
  assert.equal(budget.isGoalHeld(SESSION_ID, GOAL_ID), false);
  assert.equal(ctx.context.text({ agent }), "");

  outcome = {
    status: "ALLOW", code: "ADMITTED", contract_sha256: "a".repeat(64),
    budget: { zones: {},
      path_budget: { tokens: { line: 1000, triggered: false }, wall_clock: { line: 1000, triggered: false } } },
    path_state: { current_path_id: "path-2" },
  };
  const next = await run(reservation(3, 2), 2);
  assert.equal(next.entered, true);
  assert.equal(calls.admit.length, 2);
});
