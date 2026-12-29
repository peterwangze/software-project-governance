import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const REPO = fileURLToPath(new URL("..", import.meta.url));
const ADMISSION_URL = pathToFileURL(path.join(REPO, "lib", "dsh-native", "goal-admission.js")).href;
const INFRA = path.join(REPO, "skills", "software-project-governance", "infra");
const { registerGoalAdmission } = await import(ADMISSION_URL);

const ORIGINAL = Symbol.for("cordis.original");
const GOAL_ID = "goal-fix733";
const SESSION_ID = "session-fix733";
const OBJECTIVE = "Complete the fix 733 journey";
const delay = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
const sha = (text) => createHash("sha256").update(text).digest("hex");
const targetLockPath = (root, goalId = GOAL_ID) => path.join(
  root, ".governance", "goal-bridge", ".governance-store-locks", `${goalId}.json.lock`,
);

function createWorkspace() {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "spg-fix733-")));
  mkdirSync(path.join(root, ".governance"), { recursive: true });
  writeFileSync(path.join(root, ".governance", "dsh-goal.json"), JSON.stringify({
    schema_version: 1,
    intent_sha256: sha(OBJECTIVE),
    budget: { max_rounds: 10, max_tokens: 1000, max_seconds: 60 },
    contract: {
      release_version: "1.0",
      artifact: "product.txt",
      entrypoint: "/",
      producer: "builder",
      verifier: "independent-qa",
      criteria: { journey: "The user can complete the journey" },
    },
  }));
  return root;
}

function createHarness(root, { goalId = GOAL_ID, objective = OBJECTIVE } = {}) {
  const goal = {
    id: goalId, revision: 1, objective, maxGoalRounds: 10, roundsStarted: 0,
    phase: "active", activation: "armed",
  };
  const calls = { block: [], pause: [], watch: [], adopt: [], logs: [] };
  const handlers = new Map();
  const service = {};
  service.complete = function complete(agent, ref) {};
  const ctx = {
    goals: {
      [ORIGINAL]: service,
      get: () => ({ ...goal }),
      block: (agent, ref, reason) => { calls.block.push({ agent, ref, reason }); },
      pause: (agent, ref) => {
        calls.pause.push({ agent, ref });
        goal.phase = "paused";
        goal.activation = "disarmed";
        goal.revision += 1;
      },
      resume: () => {},
      edit: () => {},
    },
    on: (name, handler) => { handlers.set(name, handler); return () => handlers.delete(name); },
    effect: () => () => {},
    agentPresets: { presetForSession: () => "governance" },
    systemPrompt: {
      context: (registration) => { ctx.context = registration; return () => {}; },
      refreshContext: () => {},
    },
    logger: {
      warn: (message) => { calls.logs.push(message); },
      info: (message) => { calls.logs.push(message); },
    },
  };
  const agent = {
    session: { id: SESSION_ID, header: { cwd: root, origin: "desk" }, snapshotEvents: () => [] },
    inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
  };
  const registration = registerGoalAdmission(ctx);
  async function runPreStep({ signal, turn = 1 } = {}) {
    const handler = handlers.get("agent/pre-step");
    let nextCalled = false;
    const result = await handler({
      agent,
      messages: [{
        id: "message-fix733",
        source: { kind: "goal", goalId, revision: goal.revision, round: goal.roundsStarted + 1 },
      }],
      signal,
      turn,
    }, () => { nextCalled = true; });
    return { result, nextCalled };
  }
  return {
    root, goal, calls, agent, ctx, service, registration, runPreStep,
    dispose: () => { try { registration.dispose?.(); } catch { /* teardown */ } },
  };
}

function pythonCommand() {
  const candidates = process.platform === "win32" ? ["python.exe", "python"] : ["python3", "python"];
  for (const candidate of candidates) {
    const probe = spawnSync(candidate, ["--version"], { stdio: "ignore" });
    if (!probe.error && probe.status === 0) return candidate;
  }
  return null;
}

async function startRuntimeLockHolder(root) {
  const python = pythonCommand();
  assert.ok(python, "Python is required for the DSH policy lock tests");
  const code = [
    "import sys, time",
    "sys.path.insert(0, sys.argv[1])",
    "from pathlib import Path",
    "from loop_event_log import _cross_process_lock",
    "with _cross_process_lock(Path(sys.argv[2])):",
    "    print('LOCKED', flush=True)",
    "    time.sleep(60)",
  ].join("\n");
  const holder = spawn(python, ["-c", code, INFRA, path.join(root, ".governance", "flow-unit-runtime.json")], {
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  holder.stdout.on("data", (chunk) => { stdout += chunk; });
  holder.stderr.on("data", (chunk) => { stderr += chunk; });
  const deadline = Date.now() + 10_000;
  while (!stdout.includes("LOCKED")) {
    if (holder.exitCode !== null || Date.now() > deadline) {
      holder.kill("SIGKILL");
      assert.fail(`runtime lock holder did not lock: ${stderr || stdout}`);
    }
    await delay(5);
  }
  return holder;
}

async function stopProcessAndWait(child, pid) {
  if (child && child.exitCode === null && child.signalCode === null) {
    const exited = new Promise((resolve) => { child.once("exit", resolve); });
    try { child.kill("SIGKILL"); } catch { /* already gone */ }
    await Promise.race([exited, delay(10_000)]);
    if (child.exitCode === null && child.signalCode === null) {
      throw new Error("killed child process did not exit within 10s");
    }
  }
  if (Number.isInteger(pid) && pid > 0) {
    if (pidAlive(pid)) {
      try { process.kill(pid, "SIGKILL"); } catch { /* already gone */ }
    }
    await waitForValue(() => !pidAlive(pid), `process ${pid} to exit`);
  }
}

function pidAlive(pid) {
  try { process.kill(pid, 0); return true; }
  catch (error) { return error?.code !== "ESRCH"; }
}

async function removeWorkspace(root) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      rmSync(root, { recursive: true, force: true });
      return;
    } catch (error) {
      const transient = ["EBUSY", "EMFILE", "ENFILE", "ENOTEMPTY", "EPERM"];
      if (!transient.includes(error?.code) || attempt >= 12) throw error;
      await delay(Math.min(300, 25 * (attempt + 1)));
    }
  }
}

async function waitForValue(read, what, timeoutMs = 10_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = read();
    if (value) return value;
    await delay(5);
  }
  assert.fail(`timed out waiting for ${what}`);
}

test("live target lock contention returns LOCK_CONTENTION instead of the old POLICY_TIMEOUT", async (t) => {
  const root = createWorkspace();
  const harness = createHarness(root);
  t.after(async () => { harness.dispose(); await removeWorkspace(root); });
  const lockPath = targetLockPath(root);
  mkdirSync(path.dirname(lockPath), { recursive: true });
  writeFileSync(lockPath, String(process.pid));
  const started = Date.now();
  const { result, nextCalled } = await harness.runPreStep();
  const elapsed = Date.now() - started;
  assert.equal(nextCalled, false);
  assert.deepEqual(result, { kind: "reject" });
  const message = harness.calls.block.at(-1)?.reason?.message ?? "";
  assert.match(message, /LOCK_CONTENTION/u);
  assert.doesNotMatch(message, /POLICY_TIMEOUT/u);
  assert.ok(elapsed >= 4500, `expected the bounded policy wait to run, elapsed=${elapsed}ms`);
  assert.ok(elapsed < 15_000, `expected a bounded hold, elapsed=${elapsed}ms`);
  assert.equal(readFileSync(lockPath, "utf8").trim(), String(process.pid),
    "a live holder's lock must never be removed");
});

test("completion policy waits through live contention instead of timing out the subprocess", async (t) => {
  const root = createWorkspace();
  const harness = createHarness(root);
  t.after(async () => { harness.dispose(); await removeWorkspace(root); });
  const admitted = await harness.runPreStep();
  assert.equal(admitted.nextCalled, true);
  const lockPath = targetLockPath(root);
  writeFileSync(lockPath, String(process.pid));
  const started = Date.now();
  assert.throws(
    () => harness.service.complete(harness.agent, { id: GOAL_ID, revision: harness.goal.revision }),
    /LOCK_CONTENTION/u,
  );
  const elapsed = Date.now() - started;
  assert.ok(elapsed >= 4500, `expected the bounded policy wait to run, elapsed=${elapsed}ms`);
  assert.ok(elapsed < 15_000, `expected a bounded hold, elapsed=${elapsed}ms`);
  assert.equal(readFileSync(lockPath, "utf8").trim(), String(process.pid));
});

test("a dead-PID residual target lock is taken over and admission leaves no lock", async (t) => {
  const root = createWorkspace();
  const harness = createHarness(root);
  t.after(async () => { harness.dispose(); await removeWorkspace(root); });
  const dead = spawnSync(process.execPath, ["-e", ""], { stdio: "ignore" });
  assert.ok(dead.pid > 0);
  const lockPath = targetLockPath(root);
  mkdirSync(path.dirname(lockPath), { recursive: true });
  writeFileSync(lockPath, String(dead.pid));
  const { result, nextCalled } = await harness.runPreStep();
  assert.equal(nextCalled, true);
  assert.equal(result, undefined);
  assert.deepEqual(harness.calls.block, []);
  assert.equal(existsSync(lockPath), false);
});

test("dispose kills a held policy child and removes only its own target lock", async (t) => {
  const root = createWorkspace();
  const harness = createHarness(root);
  const holder = await startRuntimeLockHolder(root);
  const ownLock = targetLockPath(root);
  const otherLock = targetLockPath(root, "goal-other");
  mkdirSync(path.dirname(otherLock), { recursive: true });
  writeFileSync(otherLock, String(process.pid));
  let policyPid = null;
  t.after(async () => {
    harness.dispose();
    await stopProcessAndWait(holder, null);
    await stopProcessAndWait(null, policyPid);
    await removeWorkspace(root);
  });
  void harness.runPreStep().catch(() => {});
  policyPid = Number(await waitForValue(() => {
    try {
      const value = readFileSync(ownLock, "utf8").trim();
      return /^\d+$/u.test(value) ? value : null;
    } catch { return null; }
  }, "the policy child target lock"));
  harness.dispose();
  await waitForValue(() => !existsSync(ownLock), "own target lock cleanup");
  await waitForValue(() => !pidAlive(policyPid), "the in-flight policy child to exit");
  assert.equal(existsSync(ownLock), false);
  assert.equal(readFileSync(otherLock, "utf8").trim(), String(process.pid));
});

test("process exit removes the in-flight policy child's own target lock", async (t) => {
  const root = createWorkspace();
  const holder = await startRuntimeLockHolder(root);
  const ownLock = targetLockPath(root);
  const otherLock = targetLockPath(root, "goal-other");
  mkdirSync(path.dirname(otherLock), { recursive: true });
  writeFileSync(otherLock, String(process.pid));
  let policyPid = null;
  t.after(async () => {
    await stopProcessAndWait(holder, null);
    await stopProcessAndWait(null, policyPid);
    await removeWorkspace(root);
  });
  const childScript = `
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerGoalAdmission } from ${JSON.stringify(ADMISSION_URL)};
const root = process.env.FIX733_ROOT;
const goalId = process.env.FIX733_GOAL;
const objective = process.env.FIX733_OBJECTIVE;
const lockPath = process.env.FIX733_LOCK;
const ORIGINAL = Symbol.for("cordis.original");
const goal = { id: goalId, revision: 1, objective, maxGoalRounds: 10, roundsStarted: 0,
  phase: "active", activation: "armed" };
const handlers = new Map();
const service = {};
service.complete = function complete(agent, ref) {};
const ctx = {
  goals: {
    [ORIGINAL]: service,
    get: () => ({ ...goal }),
    block: () => {}, pause: () => { goal.phase = "paused"; goal.activation = "disarmed"; goal.revision += 1; },
    resume: () => {}, edit: () => {},
  },
  on: (name, handler) => { handlers.set(name, handler); return () => {}; },
  effect: () => () => {},
  agentPresets: { presetForSession: () => "governance" },
  systemPrompt: { context: () => () => {}, refreshContext: () => {} },
  logger: { warn: () => {}, info: () => {} },
};
const agent = {
  session: { id: process.env.FIX733_SESSION, header: { cwd: root, origin: "desk" }, snapshotEvents: () => [] },
  inbox: { nextStep: [], nextTurn: [], prepend: () => {} },
};
const registration = registerGoalAdmission(ctx);
void handlers.get("agent/pre-step")({
  agent,
  messages: [{ id: "m", source: { kind: "goal", goalId, revision: goal.revision, round: 1 } }],
  turn: 1,
}, () => {});
const deadline = Date.now() + 10000;
while (Date.now() < deadline) {
  try {
    const value = readFileSync(lockPath, "utf8").trim();
    if (/^\\d+$/u.test(value)) {
      console.log("LOCKED " + value);
      process.exit(0);
    }
  } catch {}
  await new Promise((resolve) => { setTimeout(resolve, 5); });
}
console.log("MISSED");
process.exit(2);
`;
  const child = spawn(process.execPath, ["--input-type=module", "-e", childScript], {
    env: {
      ...process.env,
      FIX733_ROOT: root,
      FIX733_GOAL: GOAL_ID,
      FIX733_OBJECTIVE: OBJECTIVE,
      FIX733_LOCK: ownLock,
      FIX733_SESSION: SESSION_ID,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => { stdout += chunk; });
  child.stderr.on("data", (chunk) => { stderr += chunk; });
  const code = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`exit-test child timed out; stdout=${stdout} stderr=${stderr}`));
    }, 15_000);
    child.on("close", (status) => { clearTimeout(timer); resolve(status); });
  });
  assert.equal(code, 0, stdout + stderr);
  const match = /LOCKED (\d+)/u.exec(stdout);
  assert.ok(match, stdout + stderr);
  policyPid = Number(match[1]);
  assert.equal(existsSync(ownLock), false, "process exit must clean the owned target lock");
  await waitForValue(() => !pidAlive(policyPid), "the stranded policy child to exit");
  assert.equal(readFileSync(otherLock, "utf8").trim(), String(process.pid));
});
