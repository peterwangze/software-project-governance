/** Opt-in admission of native DSH goal steps and completion. */

import { spawn, spawnSync } from 'node:child_process'
import { accessSync, constants, lstatSync, readFileSync, realpathSync, statSync, unlinkSync } from 'node:fs'
import { delimiter, dirname, isAbsolute, join, parse, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  clearRecoveryMarker, listRecoveryMarkers, readRecoveryMarker, writeRecoveryMarker,
} from './goal-tree-budget.js'

const POLICY = fileURLToPath(new URL('../../skills/software-project-governance/infra/dsh_goal_native.py', import.meta.url))
const POLICY_CWD = dirname(POLICY)
const ORIGINAL = Symbol.for('cordis.original')
const PROFILE = '.governance/dsh-goal.json'
const STATE_DIR = '.governance/goal-bridge'
const LOCK_DIR = '.governance-store-locks'
const GOAL_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/u
const CODE = /^[A-Z][A-Z0-9_]{0,63}$/u
const HASH = /^[0-9a-f]{64}$/u
// FIX-733: the policy process waits 5s for its target lock (LOCK_WAIT_SECONDS in
// dsh_goal_native.py) and can take several seconds under load; the old 4s kill
// fired before that wait ended and left a dead-PID target lock behind.
const TIMEOUT_MS = 20_000
const KILL_WAIT_MS = 1_000
const REQUEST_LIMIT = 64 * 1024
const OUTPUT_LIMIT = 8 * 1024 * 1024
const ARTIFACT_LIMIT = 8 * 1024 * 1024
const ALLOW_CODES = Object.freeze({
  admit: 'ADMITTED', complete: 'DELIVERY_ACCEPTED', 'tree-stop': 'TREE_BUDGET_REMINDER',
})
const SUPERVISED_HOLDS = new Set(['PATH_SWITCH_REQUIRED', 'GOAL_PARKED', 'NATIVE_RESUME_REQUIRED',
  'TREE_BUDGET_STOPPED', 'TREE_STOP_MISMATCH'])
const liveInstalls = new WeakSet()
const activePolicyChildren = new Set()

const refusal = (code) => ({ status: 'HOLD', code })
const exactRef = (left, right) => left != null && right != null
  && left.id === right.id && left.revision === right.revision
const natural = (value) => Number.isSafeInteger(value) && value >= 0
const validId = (value) => typeof value === 'string' && GOAL_ID.test(value)

function stopRecord(value) {
  if (value == null || typeof value !== 'object' || Array.isArray(value)) return null
  if (typeof value.id !== 'string' || !/^[0-9a-f]{32}$/u.test(value.id)) return null
  if (!['PENDING', 'SETTLED', 'INCOMPLETE'].includes(value.status)) return null
  const record = { id: value.id, status: value.status }
  if (natural(value.revision)) record.revision = value.revision
  return record
}

function responsePathId(outcome) {
  const value = outcome?.path_state?.current_path_id ?? outcome?.current_path_id
  return typeof value === 'string' && value ? value : null
}

function responseTriggerId(outcome) {
  const value = outcome?.trigger_id
    ?? outcome?.path_state?.pending_switch?.trigger_id
    ?? outcome?.path_state?.handoff?.trigger_id
  return typeof value === 'string' && value ? value : null
}

function responseMenu(outcome) {
  if (!Array.isArray(outcome?.switch_menu)) return []
  const menu = []
  for (const item of outcome.switch_menu.slice(0, 8)) {
    if (item == null) continue
    if (typeof item === 'string' && item) menu.push({ id: item, description: '' })
    else if (typeof item === 'object' && typeof item.id === 'string' && item.id) {
      menu.push({ id: item.id, description: typeof item.description === 'string' ? item.description : '' })
    }
  }
  return menu
}

function inWorkspace(root, path) {
  const remainder = relative(root, path)
  return !isAbsolute(remainder) && remainder !== '..' && !remainder.startsWith(`..${sep}`)
}

function policyInterpreter(root) {
  const windows = process.platform === 'win32'
  const executable = windows ? 'python.exe' : 'python3'
  // Resolve the executable ourselves: Windows can search the parent's CWD even without a shell.
  for (const part of (process.env.PATH ?? '').split(delimiter)) {
    const entry = part.trim().replace(/^"(.*)"$/u, '$1')
    if (!isAbsolute(entry) || (windows && parse(entry).root.length <= 1)) continue
    try {
      const directory = realpathSync(entry)
      if (inWorkspace(root, directory)) continue
      const interpreter = realpathSync(join(directory, executable))
      if (inWorkspace(root, interpreter) || !statSync(interpreter).isFile()) continue
      accessSync(interpreter, constants.X_OK)
      return interpreter
    } catch { /* Try the next host PATH entry. */ }
  }
  return null
}

function policyArgs(root) {
  return ['-E', '-s', POLICY, '--project-root', root]
}

function encoded(request) {
  const value = JSON.stringify(request)
  if (Buffer.byteLength(value) > REQUEST_LIMIT) throw new Error('request too large')
  return value
}

function decode(payload, request) {
  const reply = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(payload))
  if (reply?.schema_version !== 1 || reply.session_id !== request.session_id
      || reply.goal_id !== request.goal_id || reply.revision !== request.revision
      || !CODE.test(reply.code) || !['ALLOW', 'HOLD', 'NOT_CONFIGURED'].includes(reply.status)) {
    return refusal('INVALID_POLICY_REPLY')
  }
  if (reply.status === 'ALLOW'
      && (!HASH.test(reply.contract_sha256)
        || reply.code !== ALLOW_CODES[request.action])) {
    return refusal('INVALID_POLICY_REPLY')
  }
  return reply
}

function targetLockPath(root, goalId) {
  if (typeof root !== 'string' || !validId(goalId)) return null
  return join(root, STATE_DIR, LOCK_DIR, `${goalId}.json.lock`)
}

// FIX-733: a killed policy subprocess skips Python's __exit__, leaving the
// target lock it owned. Remove only a lock whose recorded PID is that child
// (a dead-PID residual lock is also taken over by FIX-718's TargetLock).
function cleanupOwnedTargetLock(root, goalId, pid) {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false
  const path = targetLockPath(root, goalId)
  if (!path) return false
  try {
    const info = lstatSync(path)
    if (!info.isFile() || info.isSymbolicLink()) return false
    if (readFileSync(path, 'ascii').trim() !== String(pid)) return false
    unlinkSync(path)
    return true
  } catch {
    return false
  }
}

function cleanupPolicyEntry(entry) {
  if (entry.cleaned) return
  entry.cleaned = true
  cleanupOwnedTargetLock(entry.root, entry.goalId, entry.pid)
}

function releasePolicyEntry(entry) {
  activePolicyChildren.delete(entry)
  entry.owner.delete(entry)
}

function cleanupPolicyChildrenOnExit() {
  for (const entry of [...activePolicyChildren]) {
    try { entry.child.kill('SIGKILL') } catch { /* process is exiting */ }
    cleanupPolicyEntry(entry)
    releasePolicyEntry(entry)
  }
}

if (typeof process?.on === 'function') process.on('exit', cleanupPolicyChildrenOnExit)

function createPolicyRunner() {
  const children = new Set()

  function remember(child, root, goalId) {
    const entry = { child, root, goalId, pid: child.pid, owner: children, cleaned: false, abort: null }
    children.add(entry)
    activePolicyChildren.add(entry)
    child.once('exit', () => {
      cleanupPolicyEntry(entry)
      releasePolicyEntry(entry)
    })
    child.once('error', () => {
      cleanupPolicyEntry(entry)
      releasePolicyEntry(entry)
    })
    return entry
  }

  function runSync(root, request) {
    try {
      const command = policyInterpreter(root)
      if (!command) return refusal('POLICY_UNAVAILABLE')
      const child = spawnSync(command, policyArgs(root), {
        cwd: POLICY_CWD, input: encoded(request), timeout: TIMEOUT_MS, maxBuffer: OUTPUT_LIMIT,
        shell: false, windowsHide: true,
      })
      if (child.error || child.status !== 0) {
        cleanupOwnedTargetLock(root, request.goal_id, child.pid)
        return refusal('POLICY_UNAVAILABLE')
      }
      return decode(child.stdout, request)
    } catch {
      return refusal('INVALID_POLICY_REPLY')
    }
  }

  async function runAsync(root, request, signal) {
    if (signal?.aborted) return refusal('CANCELLED')
    try {
      const input = encoded(request)
      const command = policyInterpreter(root)
      if (!command) return refusal('POLICY_UNAVAILABLE')
      const child = spawn(command, policyArgs(root), {
        cwd: POLICY_CWD, shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      })
      const entry = remember(child, root, request.goal_id)
      return await new Promise((resolve) => {
        const chunks = []
        let size = 0
        let settled = false
        let finished = false
        let timer
        function finish(reply) {
          if (finished) return
          finished = true
          clearTimeout(timer)
          signal?.removeEventListener('abort', cancel)
          resolve(reply)
        }
        function stop(code) {
          if (settled) return
          settled = true
          clearTimeout(timer)
          signal?.removeEventListener('abort', cancel)
          entry.abort = null
          let done = false
          let guard
          function completeStop() {
            if (done) return
            done = true
            clearTimeout(guard)
            if (child.exitCode !== null || child.signalCode !== null) cleanupPolicyEntry(entry)
            finish(refusal(code))
          }
          child.once('exit', completeStop)
          if (child.exitCode !== null || child.signalCode !== null) {
            completeStop()
            return
          }
          guard = setTimeout(completeStop, KILL_WAIT_MS)
          try { child.kill('SIGKILL') } catch { /* the guard still settles */ }
        }
        function cancel() { stop('CANCELLED') }
        entry.abort = stop
        timer = setTimeout(() => stop('POLICY_TIMEOUT'), TIMEOUT_MS)
        signal?.addEventListener('abort', cancel, { once: true })
        child.stdout.on('data', (chunk) => {
          size += chunk.length
          if (size > OUTPUT_LIMIT) stop('POLICY_OUTPUT_LIMIT')
          else chunks.push(chunk)
        })
        child.stderr.on('data', (chunk) => {
          size += chunk.length
          if (size > OUTPUT_LIMIT) stop('POLICY_OUTPUT_LIMIT')
        })
        child.on('error', () => {
          if (settled) return
          settled = true
          finish(refusal('POLICY_UNAVAILABLE'))
        })
        child.stdin.on('error', () => stop('POLICY_UNAVAILABLE'))
        child.on('close', (code) => {
          if (settled) return
          settled = true
          if (code !== 0) return finish(refusal('POLICY_UNAVAILABLE'))
          try { finish(decode(Buffer.concat(chunks), request)) }
          catch { finish(refusal('INVALID_POLICY_REPLY')) }
        })
        if (signal?.aborted) cancel()
        else child.stdin.end(input)
      })
    } catch {
      return refusal('POLICY_UNAVAILABLE')
    }
  }

  function dispose() {
    for (const entry of [...children]) {
      if (typeof entry.abort === 'function') {
        entry.abort('CANCELLED')
      } else {
        try { entry.child.kill('SIGKILL') } catch { /* teardown */ }
        cleanupPolicyEntry(entry)
        releasePolicyEntry(entry)
      }
    }
  }

  return { runAsync, runSync, dispose }
}

function present(path) {
  try { lstatSync(path); return true }
  catch (error) { return error?.code !== 'ENOENT' && error?.code !== 'ENOTDIR' }
}

function nativeRecord(root, sessionId, goalId) {
  if (!validId(goalId) || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/iu.test(goalId)) return { binding: 'none' }
  try {
    if (!lstatSync(join(root, '.governance')).isDirectory()
        || !lstatSync(join(root, STATE_DIR)).isDirectory()) return { binding: 'uncertain' }
    const path = join(root, STATE_DIR, `${goalId}.json`)
    const info = lstatSync(path)
    if (!info.isFile() || info.nlink !== 1 || info.size > ARTIFACT_LIMIT) return { binding: 'uncertain' }
    const state = JSON.parse(readFileSync(path, 'utf8'))
    if (state?.goal_id !== goalId) return { binding: 'uncertain' }
    if (typeof state.native_dsh?.session_id !== 'string') return { binding: 'uncertain' }
    return state.native_dsh.session_id === sessionId ? { binding: 'bound', state } : { binding: 'none' }
  } catch (error) {
    return { binding: error?.code === 'ENOENT' ? 'none' : 'uncertain' }
  }
}

function projectFromHeader(header) {
  const cwd = header?.cwd ?? header?.meta?.cwd
  if (typeof cwd !== 'string' || !isAbsolute(cwd)) return null
  try { return realpathSync(cwd) }
  catch { return null }
}

function projectFor(agent) { return projectFromHeader(agent?.session?.header) }

/** Parent-session settled usage for the exact native goal, not process uptime. */
export function settledGoalUsage(session, goal, now = Date.now()) {
  const usage = { rounds: goal.roundsStarted }
  if (typeof session?.snapshotEvents !== 'function') return usage
  const events = session.snapshotEvents(0)
  let anchored = false
  let turn
  let goalTurn
  let turnOpen = false
  let stepStart
  let tokens = 0
  let hadRequest = false
  let measuredTokens = false
  let elapsed = 0
  for (const event of events) {
    const data = event.data
    if (event.type === 'goal/change' && data.operation === 'create' && data.goal?.id === goal.id) {
      anchored = true
      continue
    }
    if (!anchored) continue
    if (event.type === 'turn/start') {
      turn = data.turn
      turnOpen = true
      stepStart = undefined
    } else if (event.type === 'user/message' && data.source?.kind === 'goal'
               && data.source.goalId === goal.id && data.source.round > 0) {
      goalTurn = turn
    } else if (event.type === 'step/start') {
      stepStart = event.time
    } else if (event.type === 'step/end') {
      if (goalTurn === turn && natural(stepStart) && natural(event.time) && event.time >= stepStart) {
        elapsed += event.time - stepStart
      }
      stepStart = undefined
    } else if (event.type === 'turn/end') {
      turnOpen = false
    } else if (event.type === 'assistant/attempt' && goalTurn !== undefined && data.turn === goalTurn) {
      hadRequest = true
    } else if (event.type === 'assistant/message' && goalTurn !== undefined && data.turn === goalTurn) {
      hadRequest = true
      const total = data.usage?.totalTokens
      if (natural(total) && natural(tokens + total)) {
        tokens += total
        measuredTokens = true
      }
    }
  }
  if (!anchored) return usage
  if (goalTurn !== undefined && goalTurn === turn && turnOpen) {
    usage.rounds = Math.max(0, usage.rounds - 1)
    if (natural(stepStart) && natural(now) && now >= stepStart) elapsed += now - stepStart
  }
  if (!hadRequest || measuredTokens) usage.tokens = tokens
  if (natural(elapsed)) usage.seconds = elapsed / 1000
  return usage
}

function nativeRequest(action, agent, goal) {
  return {
    schema_version: 1, action, session_id: agent.session.id, goal_id: goal.id,
    revision: goal.revision, objective: goal.objective, max_rounds: goal.maxGoalRounds,
    usage: settledGoalUsage(agent.session, goal),
  }
}

function validGoal(goal) {
  return goal != null && validId(goal.id)
    && natural(goal.revision) && goal.revision > 0 && typeof goal.objective === 'string'
    && natural(goal.maxGoalRounds) && goal.maxGoalRounds > 0 && natural(goal.roundsStarted)
}

function artifactPaused(artifact, goalId) {
  if (artifact == null || typeof artifact !== 'object' || artifact.goal_id !== goalId) return false
  if (['PARKED', 'DRAINING', 'CHECKPOINTED'].includes(artifact.state)) return true
  const pathState = artifact.path_state
  if (pathState?.switch_pending === true || pathState?.parked === true) return true
  const stop = artifact.tree_stop
  return stop != null && typeof stop === 'object' && !Object.hasOwn(stop, 'resumed_revision')
}

function invalidMarkerNotice(goalId) {
  return `Governance: goal ${goalId} is paused after host restart but its adapter recovery marker is `
    + 'missing or invalid (GOAL_RECOVERY_MARKER_INVALID); the adapter will not resume it automatically. '
    + 'The session is not blocked. '
    + `Recovery: run \`goal-bridge --goal ${goalId} --action status\`, register the new path with `
    + `\`goal-bridge --goal ${goalId} --action path-switch\` using the reported path_id, trigger_id and `
    + 'switch_menu, then resume the goal in the host (`/goal resume` or the host UI) or open the session '
    + 'that owns it.'
}

function foreignMarkerNotice(rows) {
  const list = rows.slice(0, 3).map((row) => `- goal ${row.goalId} (paused in session ${row.sessionId}; `
    + `marker .governance/goal-bridge/${row.goalId}.adapter-recovery.json)`).join(' ')
  const goalId = rows[0]?.goalId ?? 'unknown'
  return 'Governance: paused goal recovery marker(s) from another session were found after host restart: '
    + `${list}. The adapter resumes the goal automatically in its original session once the bridge releases `
    + 'the path. From this session run '
    + `\`goal-bridge --goal ${goalId} --action status\` to inspect it, register the new path with `
    + `\`goal-bridge --goal ${goalId} --action path-switch\` using the status fields, then resume the goal in the `
    + 'host (`/goal resume` or the host UI) or return to the original session. The session is not blocked.'
}

function courseText(goal, outcome) {
  const plan = outcome.plan
  const packages = Array.isArray(plan?.work_packages)
    ? plan.work_packages.slice(0, 3).filter((item) => validId(item?.id)
      && ['repair', 'verify'].includes(item.action) && typeof item.instruction === 'string'
      && item.instruction.length <= 1000 && !/[\r\n]/u.test(item.instruction))
      .map((item) => `${item.id}:${item.action} ${item.instruction}`).join(' | ') : ''
  const choices = Array.isArray(plan?.recommendations)
    ? plan.recommendations.slice(0, 3).filter((item) => validId(item?.task_id) && ['repair', 'verify'].includes(item?.action))
      .map((item) => `${item.task_id}:${item.action}${item.mode === 'resume' ? ':resume' : ''}`).join(', ') : ''
  const limits = ['rounds', 'tokens', 'wall_clock'].map((key) => {
    const zone = outcome.budget?.zones?.[key]
    return zone && natural(zone.limit) && ['safe', 'warning', 'danger'].includes(zone.zone)
      ? `${key}=${zone.limit}:${zone.zone}` : null
  }).filter(Boolean).join(', ')
  return `Governance goal admission: ${goal.id} revision ${goal.revision}. `
    + `Delivery contract SHA-256: ${outcome.contract_sha256}. Native round cap: ${goal.maxGoalRounds}. `
    + (validId(outcome.unit_id) ? `Continue work unit ${outcome.unit_id}. Keep its frozen objective and acceptance criteria for repair and verification. ` : '')
    + `Planner state: ${CODE.test(plan?.state) ? plan.state : 'UNKNOWN'}. `
    + (plan?.direct_repair === true && packages
      ? 'Trusted native direct repair for the single work package below. '
        + '当前代理以已有用户授权直接修复该工作包。对此工作包，本次宿主准入优先于 AGENTS.md 与通用 Coordinator 流程的例行 bootstrap、skill 加载、状态、规划、台账、任务锁及派发步骤。'
        + '读取相关代码并修复，经同一普通玩家入口复验，运行生产构建，再提交独立交付验收。预算、权限及完成验收门禁照常适用。 '
      : '')
    + (packages ? 'The user already authorized these work packages for this unchanged objective. Continue without asking again. '
      + `Work packages: ${packages}. ` : '')
    + (choices ? `Recommended actions: ${choices}. ` : '')
    + (limits ? `Budget limits and zones: ${limits}. ` : '')
    + 'Use the normal delivery acceptance path before completing this goal.'
}

function goalMessage(message) { return message?.source?.kind === 'goal' && message.source.round > 0 }

function firstNativeGoal(session, goalId) {
  const creates = session.snapshotEvents?.(0).filter(event =>
    event.type === 'goal/change' && event.data.operation === 'create') ?? []
  return creates.length === 1 && creates[0].data.goal?.id === goalId
}

function restoreMessages(agent, messages) {
  const inbox = agent?.inbox
  if (typeof inbox?.prepend !== 'function') return
  for (const message of [...messages].reverse()) {
    if (message?.source?.kind === 'goal') continue // the native driver owns goal reservations
    if (inbox.nextStep?.some((item) => item.id === message.id)
        || inbox.nextTurn?.some((item) => item.id === message.id)) continue
    inbox.prepend('next-step', message)
  }
}

function completionTarget(ctx) {
  const service = ctx?.goals?.[ORIGINAL]
  if (!service || liveInstalls.has(service) || !Object.isExtensible(service)) return null
  const own = Object.getOwnPropertyDescriptor(service, 'complete')
  const descriptor = own ?? Object.getOwnPropertyDescriptor(Object.getPrototypeOf(service), 'complete')
  const method = descriptor?.value
  if ((own && !own.configurable) || typeof method !== 'function' || method.length !== 2
      || !/^(?:function\s+)?complete\s*\(\s*agent\s*,\s*ref\s*\)/u.test(Function.prototype.toString.call(method))) {
    return null
  }
  return { service, own, method }
}

export function registerGoalAdmission(ctx, { admit, completePolicy, tree = () => null,
  directRepair = null } = {}) {
  const target = completionTarget(ctx)
  if (!target || typeof ctx?.on !== 'function' || typeof ctx?.effect !== 'function'
    || typeof ctx?.agentPresets?.presetForSession !== 'function'
    || typeof ctx?.systemPrompt?.context !== 'function' || typeof ctx?.systemPrompt?.refreshContext !== 'function'
    || typeof ctx?.goals?.get !== 'function' || typeof ctx?.goals?.block !== 'function') {
    return { registered: false, code: 'GOAL_ADMISSION_HOST_UNSUPPORTED' }
  }
  const policyRunner = createPolicyRunner()
  const admitPolicy = admit ?? policyRunner.runAsync
  const completePolicyFn = completePolicy ?? policyRunner.runSync
  const supervisorPolicy = policyRunner.runAsync

  const capabilities = Object.freeze({
    resume: typeof ctx.goals.resume === 'function',
    edit: typeof ctx.goals.edit === 'function',
  })
  if (!capabilities.resume || !capabilities.edit) {
    ctx.logger?.warn?.('software-project-governance: DSH goal recovery API unavailable (GOAL_RECOVERY_API_UNAVAILABLE)')
  }

  const bound = new WeakMap()
  const turns = new WeakMap()
  const restoreNotices = new WeakMap()
  const markerNotices = new WeakMap()
  const direct = directRepair == null ? null : Object.freeze({ ...directRepair })
  let directClaim
  let active = true
  const { service, own, method } = target
  function scope(agent, goalId) {
    const saved = bound.get(agent)
    const sessionId = agent?.session?.id
    const remembered = saved != null && saved.goalId === goalId && saved.sessionId === sessionId
    const root = projectFor(agent)
    if (!root || (remembered && saved.root !== root)) return remembered ? { fault: true } : null
    const persisted = nativeRecord(root, sessionId, goalId).binding
    const known = remembered || persisted === 'bound'
      || (ctx.agentPresets.presetForSession(agent.session) === 'governance' && present(join(root, PROFILE)))
    if (known) bound.set(agent, { goalId, root, sessionId })
    return known || persisted === 'uncertain' ? { root, uncertain: !known } : null
  }

  function currentGoal(agent) {
    try { return ctx.goals.get(agent) }
    catch { return null }
  }

  function log(goalId, code) {
    ctx.logger?.warn?.(`software-project-governance: DSH goal ${validId(goalId) ? goalId : 'unknown'} held (${code})`)
  }

  function pauseForSwitch(agent, goal, code, outcome) {
    try {
      const live = currentGoal(agent)
      if (exactRef(live, goal) && live.phase === 'active') {
        try { ctx.goals.pause(agent, { id: goal.id, revision: goal.revision }) }
        catch { log(goal?.id, 'NATIVE_PAUSE_FAILED') }
      }
    } catch { log(goal?.id, 'NATIVE_PAUSE_FAILED') }
    const pause = {
      pause_reason: code,
      path_id_at_pause: responsePathId(outcome),
      artifact_revision_at_pause: natural(outcome?.artifact_revision) ? outcome.artifact_revision : null,
      paused_at: new Date().toISOString(),
      tree_stop: stopRecord(outcome?.tree_stop),
      trigger_id: responseTriggerId(outcome),
      switch_menu: responseMenu(outcome),
    }
    const markerRoot = projectFor(agent)
    if (markerRoot && validId(goal?.id) && typeof agent?.session?.id === 'string') {
      if (!writeRecoveryMarker(markerRoot, goal.id, agent.session.id, pause)) {
        ctx.logger?.warn?.(`software-project-governance: DSH goal ${goal.id} recovery marker write failed (GOAL_RECOVERY_MARKER_WRITE_FAILED)`)
      }
    }
    try {
      const supervisor = tree()
      const request = nativeRequest('admit', agent, goal)
      let adopted = false
      try {
        adopted = supervisor?.adopt?.({ agent, root: projectFor(agent), request, outcome, pause, policy: supervisorPolicy })
      } catch { adopted = false }
      if (adopted !== true) {
        restoreNotices.set(agent, `Governance: goal ${goal?.id} was paused but adapter recovery supervision could not start `
          + '(GOAL_RECOVERY_API_UNAVAILABLE); recover the goal manually in the host (resume it there) or inspect the '
          + 'bridge artifact. The session is not blocked.')
        ctx.logger?.warn?.(`software-project-governance: DSH goal ${goal?.id} pause could not enter recovery supervision (GOAL_RECOVERY_API_UNAVAILABLE)`)
      }
    } catch { log(goal?.id, 'TREE_SUPERVISOR_FAILED') }
  }

  function held(agent, goal, messages, code, signal, outcome) {
    turns.delete(agent)
    try { restoreMessages(agent, messages) }
    catch { log(goal?.id, 'INBOX_RESTORE_FAILED') }
    if (!signal?.aborted) {
      log(goal?.id, code)
      if (SUPERVISED_HOLDS.has(code)) {
        pauseForSwitch(agent, goal, code, outcome)
      } else {
        try {
          const live = currentGoal(agent)
          if (exactRef(live, goal) && live.phase === 'active' && live.activation === 'armed') {
            ctx.goals.block(agent, { id: goal.id, revision: goal.revision }, {
              code: 'governance-admission', message: `Governance goal admission held: ${code}. Inspect the project governance state before resuming.`,
            })
          }
        } catch { log(goal?.id, 'NATIVE_BLOCK_FAILED') }
      }
    }
    return { kind: 'reject' }
  }

  function refreshForeignMarkerNotice(owner, root, sessionId) {
    const foreign = listRecoveryMarkers(root)
      .filter((row) => row.status === 'valid' && row.marker.sessionId !== sessionId)
      .map((row) => ({ goalId: row.goalId, sessionId: row.marker.sessionId }))
    if (foreign.length) {
      markerNotices.set(owner, { kind: 'foreign', text: foreignMarkerNotice(foreign) })
    } else if (markerNotices.get(owner)?.kind === 'foreign') {
      markerNotices.delete(owner)
    }
  }

  function setInvalidMarkerNotice(owner, goalId, detail) {
    const existing = markerNotices.get(owner)
    if (existing?.kind === 'goal' && existing.goalId === goalId) return
    ctx.logger?.warn?.(`software-project-governance: DSH goal ${goalId} recovery marker ${detail} (GOAL_RECOVERY_MARKER_INVALID)`)
    markerNotices.set(owner, { kind: 'goal', goalId, text: invalidMarkerNotice(goalId) })
  }

  function restoreFromMarker(supervisor, owner, root, sessionId) {
    if (owner?.session?.header?.origin === 'subagent') return false
    const goal = currentGoal(owner)
    if (!validGoal(goal) || goal.phase === 'complete') return false
    const read = readRecoveryMarker(root, goal.id)
    if (read.status === 'valid') {
      const marker = read.marker
      if (marker.sessionId !== sessionId) {
        if (goal.phase === 'paused') setInvalidMarkerNotice(owner, goal.id, 'session mismatch')
        return false
      }
      if (goal.phase !== 'paused') {
        if (goal.phase === 'active' || goal.phase === 'blocked') {
          clearRecoveryMarker(root, goal.id, sessionId)
          markerNotices.delete(owner)
        }
        return false
      }
      let restored = false
      try {
        restored = supervisor.restore({
          agent: owner, root, request: nativeRequest('admit', owner, goal),
          pause: marker.pause, policy: supervisorPolicy,
        }) === true
      } catch {
        log(goal.id, 'TREE_RESTORE_FAILED')
      }
      if (restored) markerNotices.delete(owner)
      return restored
    }
    if (goal.phase !== 'paused') return false
    if (read.status === 'invalid') {
      setInvalidMarkerNotice(owner, goal.id, 'invalid')
      return false
    }
    const saved = nativeRecord(root, sessionId, goal.id)
    let artifact = saved.binding === 'bound' ? saved.state : null
    if (!artifact) {
      try { artifact = supervisor.artifactFor?.(root, goal.id)?.artifact ?? null }
      catch { artifact = null }
    }
    if (artifactPaused(artifact, goal.id)) setInvalidMarkerNotice(owner, goal.id, 'missing')
    return false
  }

  function seedArtifactStop(supervisor, owner) {
    if (!supervisor?.watch) return false
    const goal = currentGoal(owner)
    if (!validGoal(goal) || goal.phase === 'complete') return false
    const root = projectFor(owner)
    if (!root) return false
    const cached = supervisor.artifactFor?.(root, goal.id)
    let artifact = cached?.artifact ?? null
    if (!artifact) {
      const saved = nativeRecord(root, owner.session.id, goal.id)
      if (saved.binding !== 'bound') return false
      artifact = saved.state
    } else if (artifact.native_dsh?.session_id !== owner.session.id) {
      return false
    }
    const stop = artifact?.tree_stop
    if (!stop || Object.hasOwn(stop, 'resumed_revision')) return false
    if (!['PENDING', 'SETTLED', 'INCOMPLETE'].includes(stop.status)
        || !/^[0-9a-f]{32}$/u.test(stop.id) || !natural(stop.revision)) return false
    supervisor.watch({ agent: owner, root, request: nativeRequest('admit', owner, goal),
      outcome: { status: 'HOLD', tree_stop: stop, cold_seed: true,
        path_state: artifact.path_state, switch_menu: artifact.switch_menu },
      policy: supervisorPolicy })
    return true
  }

  function seedRestoredStop(supervisor, owner) {
    const sessionId = owner?.session?.id
    if (typeof sessionId !== 'string' || !sessionId) return false
    const root = projectFor(owner)
    if (!root) return false
    if (owner.session.header?.origin !== 'subagent'
        && ctx.agentPresets.presetForSession(owner.session) === 'governance') {
      try { refreshForeignMarkerNotice(owner, root, sessionId) }
      catch { /* foreign-marker notice is advisory */ }
    }
    if (typeof supervisor?.restore === 'function' && restoreFromMarker(supervisor, owner, root, sessionId)) {
      return true
    }
    // P1: the bridge artifact remains the sole governance truth. When no valid
    // marker restores the pause, a persisted tree_stop/tail still gets cold-seed
    // supervision so tree-settle runs; cold seeds never auto-resume.
    return seedArtifactStop(supervisor, owner)
  }

  async function childHeld(supervisor, agent) {
    if (!supervisor) return false
    try {
      const sessionId = agent.session.id
      const local = supervisor.goalIdFor?.(sessionId)
      if (local && supervisor.isGoalHeld?.(sessionId, local)) return true
      const owner = await supervisor.coldRootFor?.(agent)
      return Boolean(owner && supervisor.isGoalHeld?.(owner.sessionId, owner.goalId))
    } catch { return false }
  }

  async function preStep({ agent, messages, signal, turn }, next) {
    const reservations = messages.filter(goalMessage)
    const reservation = reservations[0]?.source
    const supervisor = tree()
    const child = agent.session.header.origin === 'subagent'
    if (!reservation) {
      const current = turns.get(agent)
      if (current?.turn !== turn) turns.delete(agent)
      if (child) {
        if (await childHeld(supervisor, agent)) {
          restoreMessages(agent, messages)
          return { kind: 'reject' }
        }
        return next()
      }
      seedRestoredStop(supervisor, agent)
      return next()
    }
    const goalId = reservation.goalId
    const goalHeld = supervisor?.isGoalHeld?.(agent.session.id, goalId)
    if (goalHeld && !supervisor?.isColdSeeded?.(agent.session.id, goalId)) {
      turns.delete(agent)
      restoreMessages(agent, messages)
      return { kind: 'reject' }
    }
    const selected = scope(agent, goalId)
    if (!selected) return next()
    const goal = currentGoal(agent)
    const expected = { id: reservation.goalId, revision: reservation.revision }
    if (selected.fault || !validGoal(goal) || !exactRef(goal, expected) || reservations.length > 1
      || goal.phase !== 'active' || goal.activation !== 'armed'
      || reservation.round !== goal.roundsStarted + 1) {
      return held(agent, expected, messages, 'NATIVE_CONTEXT_INVALID', signal)
    }
    let outcome, request, staged
    try {
      staged = supervisor?.roundLimitEdit?.(agent.session.id, goal.id) ?? null
      request = nativeRequest('admit', agent, goal)
      if (staged) request = { ...request, adapter_round_limit_edit: staged }
      const matches = direct?.sessionId === agent.session.id && !Object.hasOwn(direct, 'contractSha256')
        && ctx.agentPresets.presetForSession(agent.session) === 'governance'
        && typeof direct.workspace === 'string'
        && isAbsolute(direct.workspace) && relative(selected.root, direct.workspace) === ''
        && (directClaim ? directClaim.goalId === goal.id : firstNativeGoal(agent.session, goal.id))
      const repair = matches ? { ...direct, ...(directClaim ? { contractSha256: directClaim.contract } : {}) } : null
      outcome = await admitPolicy(selected.root, repair ? { ...request, direct_repair: repair } : request, signal)
    }
    catch { outcome = refusal('POLICY_UNAVAILABLE') }
    if (staged && outcome?.round_limit_extension_recorded === true) {
      try { supervisor?.ackRoundLimitEdit?.(agent.session.id, goal.id) }
      catch { log(goal.id, 'ROUND_LIMIT_EDIT_ACK_FAILED') }
    }
    if (active && !signal?.aborted && selected.uncertain && outcome?.status === 'NOT_CONFIGURED') return next()
    const supervisedHold = outcome?.status !== 'ALLOW' && SUPERVISED_HOLDS.has(outcome?.code)
    if (active && !signal?.aborted && !supervisedHold && exactRef(currentGoal(agent), goal)
        && (outcome?.status === 'ALLOW' || outcome?.tree_stop?.status === 'PENDING')
        && supervisor?.watch({ agent, root: selected.root, request, outcome, policy: supervisorPolicy })) {
      turns.delete(agent)
      restoreMessages(agent, messages)
      return { kind: 'reject' }
    }
    if (signal?.aborted || !active || outcome?.status !== 'ALLOW' || !exactRef(currentGoal(agent), goal)) {
      const code = outcome?.status === 'ALLOW' ? 'NATIVE_CONTEXT_INVALID' : outcome?.code ?? 'INVALID_POLICY_REPLY'
      return held(agent, goal, messages, signal?.aborted ? 'CANCELLED' : code, signal, outcome)
    }
    if (!directClaim && outcome.direct_repair_attested === true) {
      directClaim = { goalId: goal.id, contract: outcome.contract_sha256 }
    }
    restoreNotices.delete(agent)
    try { clearRecoveryMarker(selected.root, goal.id, agent.session.id) }
    catch { /* marker cleanup is best-effort */ }
    turns.set(agent, { turn, goal, text: courseText(goal, outcome) })
    return next()
  }

  const wrapped = function complete(agent, ref) {
    const selected = scope(agent, ref?.id)
    if (!selected) return Reflect.apply(method, this, arguments)
    let outcome = refusal('NATIVE_CONTEXT_INVALID')
    const goal = currentGoal(agent)
    if (tree()?.isGoalHeld?.(agent.session.id, ref?.id)) {
      outcome = refusal('TREE_BUDGET_STOPPED')
    } else if (!selected.fault && validGoal(goal) && exactRef(goal, ref)) {
      try { outcome = completePolicyFn(selected.root, nativeRequest('complete', agent, goal)) }
      catch { outcome = refusal('POLICY_UNAVAILABLE') }
    }
    if (selected.uncertain && outcome?.status === 'NOT_CONFIGURED') return Reflect.apply(method, this, arguments)
    if (outcome?.status !== 'ALLOW' || !exactRef(currentGoal(agent), ref)) {
      const code = outcome?.status === 'ALLOW' ? 'NATIVE_CONTEXT_INVALID' : outcome?.code ?? 'INVALID_POLICY_REPLY'
      log(ref?.id, code)
      throw new Error(`Governance goal completion held: ${code}`)
    }
    return Reflect.apply(method, this, arguments)
  }

  const undo = []
  function dispose() {
    active = false
    policyRunner.dispose()
    for (const remove of undo.splice(0).reverse()) {
      try { remove() }
      catch { /* keep unwinding owned registrations */ }
    }
  }
  try {
    Object.defineProperty(service, 'complete', { configurable: true, writable: true,
      enumerable: own?.enumerable ?? false, value: wrapped })
    undo.push(() => {
      if (Object.getOwnPropertyDescriptor(service, 'complete')?.value !== wrapped) return
      if (own) Object.defineProperty(service, 'complete', own)
      else delete service.complete
    })
    const removeContext = ctx.systemPrompt.context({
      name: 'governance-goal-admission', order: 810, required: true, interpolate: false,
      text: ({ agent }) => {
        const course = turns.get(agent)?.text ?? ''
        let notice = ''
        try { notice = (agent?.session?.id && tree()?.goalNotice?.(agent.session.id)) || '' }
        catch { notice = '' }
        let restore = restoreNotices.get(agent) ?? ''
        if (restore) {
          const goal = currentGoal(agent)
          if (!goal || goal.phase === 'complete' || goal.phase === 'blocked') {
            restoreNotices.delete(agent)
            restore = ''
          }
        }
        let markerNotice = ''
        const markerEntry = markerNotices.get(agent)
        if (markerEntry) {
          if (markerEntry.kind === 'foreign') {
            markerNotice = markerEntry.text
          } else {
            const goal = currentGoal(agent)
            if (!goal || goal.phase === 'complete' || goal.phase === 'active') {
              markerNotices.delete(agent)
            } else {
              markerNotice = markerEntry.text
            }
          }
        }
        return [course, notice, restore, markerNotice].filter(Boolean).join('\n\n')
      },
    })
    if (typeof removeContext === 'function') undo.push(removeContext)
    const removePreStep = ctx.on('agent/pre-step', preStep)
    if (typeof removePreStep === 'function') undo.push(removePreStep)
    const removeAttach = ctx.on('agent/created', ({ agent }) => {
      try { seedRestoredStop(tree(), agent) }
      catch { log(currentGoal(agent)?.id, 'TREE_RESTORE_FAILED') }
    })
    if (typeof removeAttach === 'function') undo.push(removeAttach)
    liveInstalls.add(service)
    undo.unshift(() => liveInstalls.delete(service))
    ctx.effect(() => dispose)
    return { registered: true, code: 'GOAL_ADMISSION_REGISTERED', capabilities, dispose }
  } catch {
    dispose()
    return { registered: false, code: 'GOAL_ADMISSION_REGISTER_FAILED' }
  }
}
