/** Scoped native DSH usage and cancellation; Python owns the durable goal state. */

import { randomBytes } from 'node:crypto'
import {
  chmodSync, lstatSync, mkdirSync, readFileSync, readdirSync, renameSync, unlinkSync, writeFileSync,
} from 'node:fs'
import { dirname, join } from 'node:path'

const MAX_SESSIONS = 64
const MAX_EVENTS = 20_000
const TICK_MS = 500
const TAIL_MS = 8_000
const ARTIFACT_LIMIT = 8 * 1024 * 1024
const ARTIFACT_CACHE_LIMIT = 32
const RECOVERY_RETRY_MS = 1_000
const MAX_RECOVERY_ATTEMPTS = 60
const MAX_ROUND_LIMIT_EXTENSIONS = 6
const RECOVERY_MARKER_SUFFIX = '.adapter-recovery.json'
const RECOVERY_MARKER_LIMIT = 16 * 1024
const MAX_RECOVERY_MARKERS = 64
const GOAL_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/u
const DIMENSIONS = ['tokens', 'wall_clock']
const TREE_STOP_CODES = new Set(['TREE_BUDGET_STOPPED', 'PATH_SWITCH_REQUIRED', 'GOAL_PARKED'])
const PAUSE_CODES = new Set([...TREE_STOP_CODES, 'NATIVE_RESUME_REQUIRED', 'TREE_STOP_MISMATCH'])
const TAIL_STATUSES = ['PENDING', 'SETTLED', 'INCOMPLETE']
const EDIT_REASON = 'resume_after_rounds_exhausted'
const OBSERVED_EVENTS = new Set(['assistant/message', 'assistant/attempt', 'compaction/summary',
  'goal/change', 'subagent/catalog', 'step/end', 'turn/end'])
const isCount = (value) => Number.isSafeInteger(value) && value >= 0
const isAmount = (value) => typeof value === 'number' && Number.isFinite(value) && value >= 0
const isChild = (header, id, parent) => header?.id === id && header.origin === 'subagent'
  && header.parentSession === parent

function stopRecord(value) {
  if (value == null || typeof value !== 'object' || Array.isArray(value)) return null
  if (typeof value.id !== 'string' || !/^[0-9a-f]{32}$/u.test(value.id)) return null
  if (!TAIL_STATUSES.includes(value.status)) return null
  const record = { id: value.id, status: value.status }
  if (isCount(value.revision)) record.revision = value.revision
  return record
}

function menuRecord(value) {
  if (!Array.isArray(value)) return []
  const menu = []
  for (const item of value.slice(0, 8)) {
    if (item == null) continue
    if (typeof item === 'string' && item) {
      menu.push({ id: item, description: '' })
    } else if (typeof item === 'object' && typeof item.id === 'string' && item.id) {
      menu.push({ id: item.id, description: typeof item.description === 'string' ? item.description : '' })
    }
  }
  return menu
}

function triggerIdFrom(outcome) {
  const value = outcome?.trigger_id
    ?? outcome?.path_state?.pending_switch?.trigger_id
    ?? outcome?.path_state?.handoff?.trigger_id
  return typeof value === 'string' && value ? value : null
}

function pathIdFrom(outcome) {
  const value = outcome?.path_state?.current_path_id ?? outcome?.current_path_id
  return typeof value === 'string' && value ? value : null
}

function pathBudget(outcome) {
  return outcome?.budget?.path_budget ?? outcome?.path_budget ?? null
}

function bridgeArtifact(root, goalId, cache) {
  if (typeof root !== 'string' || !GOAL_ID.test(goalId)) {
    return { error: 'GOAL_RECOVERY_FAILED', detail: 'invalid root or goal id' }
  }
  const path = join(root, '.governance', 'goal-bridge', `${goalId}.json`)
  let info
  try {
    info = lstatSync(path, { bigint: true })
  } catch (error) {
    return { error: 'GOAL_RECOVERY_FAILED', detail: error?.code === 'ENOENT' ? 'artifact missing' : 'artifact unreadable' }
  }
  try {
    const size = Number(info.size)
    if (!info.isFile() || info.nlink !== 1n) {
      return { error: 'GOAL_RECOVERY_FAILED', detail: 'artifact is not a plain file' }
    }
    if (size > ARTIFACT_LIMIT) {
      return { error: 'GOAL_ARTIFACT_TOO_LARGE', detail: `${size} bytes` }
    }
    const cached = cache.get(path)
    if (cached && Date.now() < cached.expiresAt && cached.mtimeNs === info.mtimeNs
        && cached.size === size && cached.ino === info.ino) return cached.result
    const artifact = JSON.parse(readFileSync(path, 'utf8'))
    const result = artifact != null && typeof artifact === 'object' && !Array.isArray(artifact)
      ? { artifact } : { error: 'GOAL_RECOVERY_FAILED', detail: 'artifact is not an object' }
    if (cache.size >= ARTIFACT_CACHE_LIMIT) cache.delete(cache.keys().next().value)
    cache.set(path, { mtimeNs: info.mtimeNs, size, ino: info.ino, result,
      expiresAt: Date.now() + TICK_MS })
    return result
  } catch {
    return { error: 'GOAL_RECOVERY_FAILED', detail: 'artifact unreadable' }
  }
}

function fillPause(pause, artifact) {
  if (!artifact || typeof artifact !== 'object') return
  const pathState = artifact.path_state
  if (!pause.path_id_at_pause && typeof pathState?.current_path_id === 'string') {
    pause.path_id_at_pause = pathState.current_path_id
  }
  if (pause.artifact_revision_at_pause === null && isCount(artifact.revision)) {
    pause.artifact_revision_at_pause = artifact.revision
  }
  if (!pause.trigger_id) {
    pause.trigger_id = pathState?.pending_switch?.trigger_id
      ?? pathState?.handoff?.trigger_id ?? null
  }
  if (!pause.tree_stop) {
    const stop = stopRecord(artifact.tree_stop)
    if (stop) pause.tree_stop = stop
  }
}

function recoveryReleased(artifact, goalId, pause) {
  if (!artifact || artifact.goal_id !== goalId || artifact.state !== 'RUNNING') return false
  const pathState = artifact.path_state
  if (pathState?.switch_pending === true || pathState?.parked === true) return false
  const pausedRevision = pause.artifact_revision_at_pause
  if (!isCount(pausedRevision)) return false
  if (!isCount(artifact.revision) || artifact.revision <= pausedRevision) return false
  return isCount(pathState?.last_recovery_revision)
    && pathState.last_recovery_revision > pausedRevision
}

function roundsExhausted(error) {
  if (error?.code !== 'GOAL_INVALID_TRANSITION') return false
  const message = typeof error.message === 'string' ? error.message : ''
  return /exhausted[^\n]*goal rounds|increase maxGoalRounds/iu.test(message)
}

function pauseReason(outcome) {
  if (PAUSE_CODES.has(outcome?.code)) return outcome.code
  if (outcome?.path_state?.parked === true) return 'GOAL_PARKED'
  if (outcome?.path_state?.switch_pending === true) return 'PATH_SWITCH_REQUIRED'
  return 'TREE_BUDGET_STOPPED'
}

function outcomePause(outcome) {
  const revision = outcome?.artifact_revision
  return {
    pause_reason: pauseReason(outcome),
    path_id_at_pause: pathIdFrom(outcome),
    artifact_revision_at_pause: isCount(revision) ? revision : null,
    paused_at: new Date().toISOString(),
    tree_stop: stopRecord(outcome?.tree_stop),
    trigger_id: triggerIdFrom(outcome),
    switch_menu: menuRecord(outcome?.switch_menu),
  }
}

function pauseRecord(pause) {
  if (pause == null || typeof pause !== 'object' || Array.isArray(pause)) return null
  if (!PAUSE_CODES.has(pause.pause_reason)) return null
  return {
    pause_reason: pause.pause_reason,
    path_id_at_pause: typeof pause.path_id_at_pause === 'string' && pause.path_id_at_pause
      ? pause.path_id_at_pause : null,
    artifact_revision_at_pause: isCount(pause.artifact_revision_at_pause)
      ? pause.artifact_revision_at_pause : null,
    paused_at: typeof pause.paused_at === 'string' && pause.paused_at
      ? pause.paused_at : new Date().toISOString(),
    tree_stop: stopRecord(pause.tree_stop),
    trigger_id: typeof pause.trigger_id === 'string' && pause.trigger_id ? pause.trigger_id : null,
    switch_menu: menuRecord(pause.switch_menu),
  }
}

function mergePause(record, previous) {
  if (!previous) return record
  if (!record.path_id_at_pause) record.path_id_at_pause = previous.path_id_at_pause ?? null
  if (record.artifact_revision_at_pause === null) {
    record.artifact_revision_at_pause = previous.artifact_revision_at_pause ?? null
  }
  if (!record.trigger_id) record.trigger_id = previous.trigger_id ?? null
  if (!record.switch_menu.length) record.switch_menu = previous.switch_menu ?? []
  if (!record.tree_stop) record.tree_stop = previous.tree_stop ?? null
  return record
}

// Control characters and DEL are rejected so a marker cannot inject prompt lines
// into the system-prompt notice that quotes its fields (N1).
const isMarkerSafe = (value) => typeof value === 'string' && !/[\u0000-\u001f\u007f]/u.test(value)
const isMarkerSession = (value) => isMarkerSafe(value) && value.length > 0 && value.length <= 256
const isMarkerText = (value, max = 1024) => isMarkerSafe(value) && value.length > 0
  && value.length <= max

function markerPauseRecord(pause) {
  if (pause == null || typeof pause !== 'object' || Array.isArray(pause)) return null
  const keys = ['pause_reason', 'path_id_at_pause', 'artifact_revision_at_pause',
    'paused_at', 'tree_stop', 'trigger_id', 'switch_menu']
  if (Object.keys(pause).length !== keys.length || !keys.every((key) => Object.hasOwn(pause, key))) {
    return null
  }
  if (!PAUSE_CODES.has(pause.pause_reason)) return null
  if (!(pause.path_id_at_pause === null || isMarkerText(pause.path_id_at_pause))) return null
  // N3: a marker without the paused bridge revision can never satisfy
  // recoveryReleased(), so it is invalid rather than a valid-but-stuck pause.
  if (!isCount(pause.artifact_revision_at_pause)) return null
  if (!isMarkerText(pause.paused_at, 64)) return null
  if (!(pause.trigger_id === null || isMarkerText(pause.trigger_id))) return null
  let treeStop = null
  if (pause.tree_stop !== null) {
    treeStop = stopRecord(pause.tree_stop)
    if (!treeStop) return null
  }
  if (!Array.isArray(pause.switch_menu) || pause.switch_menu.length > 8) return null
  const menu = []
  for (const item of pause.switch_menu) {
    if (item != null && typeof item === 'object' && !Array.isArray(item)
        && isMarkerText(item.id, 256)
        && isMarkerSafe(item.description) && item.description.length <= 512) {
      menu.push({ id: item.id, description: item.description })
    } else {
      return null
    }
  }
  return {
    pause_reason: pause.pause_reason,
    path_id_at_pause: pause.path_id_at_pause,
    artifact_revision_at_pause: pause.artifact_revision_at_pause,
    paused_at: pause.paused_at,
    tree_stop: treeStop,
    trigger_id: pause.trigger_id,
    switch_menu: menu,
  }
}

export function recoveryMarkerPath(root, goalId) {
  if (typeof root !== 'string' || !GOAL_ID.test(goalId)) return null
  return join(root, '.governance', 'goal-bridge', `${goalId}${RECOVERY_MARKER_SUFFIX}`)
}

export function readRecoveryMarker(root, goalId) {
  const path = recoveryMarkerPath(root, goalId)
  if (!path) return { status: 'invalid' }
  let info
  try {
    info = lstatSync(path, { bigint: true })
  } catch (error) {
    return { status: error?.code === 'ENOENT' ? 'missing' : 'invalid' }
  }
  try {
    if (!info.isFile() || info.nlink !== 1n || info.size > BigInt(RECOVERY_MARKER_LIMIT)) {
      return { status: 'invalid' }
    }
    const raw = JSON.parse(readFileSync(path, 'utf8'))
    if (raw == null || typeof raw !== 'object' || Array.isArray(raw)) return { status: 'invalid' }
    const keys = ['schema_version', 'goal_id', 'session_id', 'pause']
    if (Object.keys(raw).length !== keys.length || !keys.every((key) => Object.hasOwn(raw, key))) {
      return { status: 'invalid' }
    }
    if (raw.schema_version !== 1 || raw.goal_id !== goalId || !isMarkerSession(raw.session_id)) {
      return { status: 'invalid' }
    }
    const pause = markerPauseRecord(raw.pause)
    if (!pause) return { status: 'invalid' }
    return { status: 'valid', marker: { goalId, sessionId: raw.session_id, pause } }
  } catch {
    return { status: 'invalid' }
  }
}

export function writeRecoveryMarker(root, goalId, sessionId, pause) {
  const path = recoveryMarkerPath(root, goalId)
  if (!path || !isMarkerSession(sessionId)) return false
  const record = markerPauseRecord(pause)
  if (!record) return false
  const payload = `${JSON.stringify({
    schema_version: 1, goal_id: goalId, session_id: sessionId, pause: record,
  })}\n`
  if (Buffer.byteLength(payload) > RECOVERY_MARKER_LIMIT) return false
  const temp = `${path}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`
  try {
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 })
    writeFileSync(temp, payload, { encoding: 'utf8', mode: 0o600 })
    try { chmodSync(temp, 0o600) } catch { /* the mode is best-effort on Windows */ }
    renameSync(temp, path)
    try { chmodSync(path, 0o600) } catch { /* the mode is best-effort on Windows */ }
    return true
  } catch {
    try { unlinkSync(temp) } catch { /* no temp file to remove */ }
    return false
  }
}

export function clearRecoveryMarker(root, goalId, sessionId = null) {
  const path = recoveryMarkerPath(root, goalId)
  if (!path) return false
  try {
    const info = lstatSync(path)
    if (!info.isFile() || info.isSymbolicLink() || info.nlink !== 1) return false
    if (sessionId != null) {
      const read = readRecoveryMarker(root, goalId)
      if (read.status === 'valid' && read.marker.sessionId !== sessionId) return false
    }
    unlinkSync(path)
    return true
  } catch (error) {
    return error?.code === 'ENOENT'
  }
}

export function listRecoveryMarkers(root) {
  if (typeof root !== 'string') return []
  let entries
  try {
    entries = readdirSync(join(root, '.governance', 'goal-bridge'), { withFileTypes: true })
  } catch {
    return []
  }
  const rows = []
  for (const entry of entries.slice().sort((left, right) => left.name.localeCompare(right.name))) {
    if (rows.length >= MAX_RECOVERY_MARKERS) break
    if (!entry.name.endsWith(RECOVERY_MARKER_SUFFIX)) continue
    const goalId = entry.name.slice(0, -RECOVERY_MARKER_SUFFIX.length)
    if (!GOAL_ID.test(goalId)) continue
    const read = readRecoveryMarker(root, goalId)
    if (read.status !== 'missing') rows.push({ goalId, ...read })
  }
  return rows
}

function noticeText(state, cache) {
  const goalId = state.request.goal_id
  const artifactState = bridgeArtifact(state.root, goalId, cache).artifact?.state
  if (artifactState === 'BLOCKED') {
    return `Governance: goal ${goalId} is BLOCKED; only \`ruling --authorized-by <user>\` can restore it. `
      + 'The session is not blocked.'
  }
  const lines = []
  const pause = state.pause
  if (state.restoredPause && pause) {
    lines.push(`Governance: goal ${goalId} pause was restored from the adapter recovery marker after host restart.`)
  }
  if (pause) {
    if (pause.pause_reason === 'GOAL_PARKED') {
      lines.push(`Governance: goal ${goalId} is parked (GOAL_PARKED); the goal recovers only with new user `
        + 'information or new evidence. Do not register another path until then. The session is not blocked.')
    } else if (pause.pause_reason === 'NATIVE_RESUME_REQUIRED'
        || pause.pause_reason === 'TREE_STOP_MISMATCH') {
      lines.push(`Governance: goal ${goalId} is paused (${pause.pause_reason}); this is a transient tail/state `
        + 'mismatch, not a new-path trigger. Do not register another path for this state; the goal resumes '
        + 'automatically once the bridge and the host goal agree. The session is not blocked.')
    } else {
      const menu = pause.switch_menu.length
        ? pause.switch_menu.map((item) => (item.description ? `${item.id}:${item.description}` : item.id)).join(', ')
        : 'unavailable'
      lines.push(`Governance: goal ${goalId} is paused (${pause.pause_reason}); the session is not blocked. `
        + 'Register the new path in this same session with `goal-bridge --action path-switch`. '
        + `path_id_at_pause=${pause.path_id_at_pause ?? 'unknown'} `
        + `trigger_id=${pause.trigger_id ?? 'unknown'} `
        + `artifact_revision=${pause.artifact_revision_at_pause ?? 'unknown'} `
        + `switch_menu=${menu}`)
    }
  }
  if (state.recoveryFailure) {
    if (state.recoveryFailure.startsWith('TREE_BUDGET_STOP_FAILED')) {
      lines.push(`Governance: goal ${goalId} was BLOCKED after the tree budget stop could not pause and cancel `
        + `the in-flight round (${state.recoveryFailure}); only \`ruling --authorized-by <user>\` can restore it. `
        + 'The session is not blocked.')
    } else {
      lines.push(`Governance: goal ${goalId} recovery is not complete (${state.recoveryFailure}); `
        + 'the goal remains paused and the session is not blocked. Inspect the bridge artifact and register `path-switch` when ready.')
    }
  }
  return lines.join('\n')
}

function reminderDimensions(answer) {
  const budget = pathBudget(answer)
  const dimensions = new Set()
  for (const dimension of DIMENSIONS) {
    if (budget?.[dimension]?.triggered === true) dimensions.add(dimension)
  }
  if (Array.isArray(answer?.advisory_dimensions)) {
    for (const dimension of answer.advisory_dimensions) {
      if (DIMENSIONS.includes(dimension)) dimensions.add(dimension)
    }
  }
  return dimensions
}

function readLive(session) {
  const start = session.inheritedEventCount
  if (!isCount(start) || !isCount(session.seq) || session.seq < start) return null
  const end = Math.min(session.seq, start + MAX_EVENTS)
  return { events: session.snapshotEvents(start, end), truncated: end < session.seq }
}

function countUsage(events, goalId, now) {
  let anchored = goalId == null
  let turn, goalTurn, stepStart, openTurn = false
  let tokens = 0, missing = 0
  const spans = [], children = []
  for (const { type, time, data } of events) {
    if (type === 'goal/change' && data.operation === 'create' && data.goal?.id === goalId) anchored = true
    if (!anchored) continue
    if (type === 'turn/start') {
      turn = data.turn
      openTurn = true
      stepStart = undefined
    } else if (type === 'user/message' && data.source?.kind === 'goal'
               && data.source.goalId === goalId && data.source.round > 0) {
      goalTurn = turn
    }
    const selected = goalId == null || (goalTurn !== undefined && goalTurn === turn)
    if (type === 'step/start') stepStart = time
    if (type === 'step/end') {
      if (selected && isCount(stepStart) && isCount(time) && time >= stepStart) spans.push([stepStart, time])
      stepStart = undefined
    }
    if (type === 'turn/end') openTurn = false
    if (!selected) continue
    if (type === 'subagent/catalog' && typeof data.childId === 'string' && data.childId) children.push(data)
    if (!['assistant/message', 'assistant/attempt', 'compaction/summary'].includes(type)) continue
    const total = data.usage?.totalTokens
    if (isCount(total) && isCount(tokens + total)) tokens += total
    else missing++
  }
  const selectedTurn = openTurn && (goalId == null || (goalTurn !== undefined && goalTurn === turn))
  const open = selectedTurn && isCount(stepStart)
  if (open && now >= stepStart) spans.push([stepStart, now])
  return { tokens, missing, spans, children, selectedTurn, open, anchored }
}

function wallSeconds(spans) {
  spans.sort((left, right) => left[0] - right[0])
  let used = 0, lastEnd = 0
  for (const [start, end] of spans) {
    used += Math.max(0, end - Math.max(start, lastEnd))
    lastEnd = Math.max(lastEnd, end)
  }
  return used / 1000
}

async function flushCut(ctx, session, seq) {
  let handle
  const signal = AbortSignal.timeout(1500)
  try {
    const flushed = await Promise.race([ctx.sessions.flush(session), new Promise((resolve) => {
      signal.addEventListener('abort', () => resolve(false), { once: true })
    })])
    if (!flushed) return false
    handle = await ctx.sessionPersistence.open(session.id, 'read', { signal })
    const { events } = await handle.read(seq, 1, { signal })
    return events[0]?.seq === seq && handle.header.id === session.id
  } catch {
    return false
  } finally {
    try { await handle?.close() } catch { /* The cut, if verified, remains durable. */ }
  }
}

async function readCold(ctx, id, signal) {
  const handle = await ctx.sessionPersistence.open(id, 'read', { signal })
  try {
    const { events } = await handle.read(handle.inheritedEventCount, MAX_EVENTS + 1, { signal })
    return { header: handle.header, events: events.slice(0, MAX_EVENTS), truncated: events.length > MAX_EVENTS }
  } finally { await handle.close() }
}

function lookupCold(ctx, state, id) {
  const previous = state.cold.get(id)
  if (previous && Date.now() < previous.refreshAfter) return
  const slot = { refreshAfter: Infinity, record: null }
  state.cold.set(id, slot)
  const signal = AbortSignal.timeout(3_000)
  void readCold(ctx, id, signal).then(record => { slot.record = record }, () => {
    slot.refreshAfter = Date.now() + 1000
  })
}

async function coldOwner(ctx, agent) {
  let child = agent.session.header
  const seen = new Set([child.id])
  const signal = AbortSignal.timeout(3000)
  while (child.origin === 'subagent' && typeof child.parentSession === 'string' && seen.size < MAX_SESSIONS) {
    const parent = child.parentSession
    if (seen.has(parent)) return null
    seen.add(parent)
    const live = ctx.sessions.get(parent)
    const record = live ? { ...readLive(live), header: live.header } : await readCold(ctx, parent, signal)
    if (record?.header?.id !== parent || record.truncated || !record.events) return null
    const childId = child.id
    if (!record.events.some(event => event.type === 'subagent/catalog' && event.data.childId === childId)) return null
    if (record.header.origin !== 'subagent') {
      let turnGoal, ownerGoal
      for (const { type, data } of record.events) {
        if (type === 'turn/start' || type === 'turn/end') turnGoal = undefined
        if (type === 'user/message' && data.source?.kind === 'goal' && data.source.round > 0) {
          turnGoal = data.source.goalId
        }
        if (type === 'subagent/catalog' && data.childId === childId && turnGoal) ownerGoal = turnGoal
      }
      return ownerGoal ? { header: record.header, sessionId: parent, goalId: ownerGoal } : null
    }
    child = record.header
  }
  return null
}

function observeTree(ctx, state) {
  const now = Date.now()
  const rootSession = state.agent.session
  const rootId = rootSession.id
  const queue = [{ id: rootId }], members = new Set(), liveSessions = new Set(), visited = new Set()
  const interruptible = new Set(), spans = []
  const observation = { sessions: 0, open_steps: 0, missing_sessions: 0, missing_usage: 0, flush_failures: 0 }
  let tokens = 0, rootTurn = false, busy = false
  while (queue.length && visited.size < MAX_SESSIONS) {
    const { id, parent, external } = queue.shift()
    if (visited.has(id)) continue
    visited.add(id)
    if (external) {
      interruptible.add(id)
      observation.missing_sessions++
      continue
    }
    const session = id === rootId ? rootSession : ctx.sessions.get(id)
    if (session) state.cold.delete(id)
    else lookupCold(ctx, state, id)
    const record = session ? readLive(session) : state.cold.get(id)?.record
    if (id !== rootId && !isChild(session?.header ?? record?.header, id, parent)) {
      observation.missing_sessions++
      continue
    }
    members.add(id)
    if (id !== rootId) interruptible.add(id)
    if (!record) {
      observation.missing_sessions++
      continue
    }
    observation.sessions++
    if (session) liveSessions.add(session)
    const row = countUsage(record.events, id === rootId ? state.request.goal_id : null, now)
    if (id === rootId) rootTurn = row.selectedTurn
    if (record.truncated || !row.anchored) observation.missing_sessions++
    if (isCount(tokens + row.tokens)) tokens += row.tokens
    else observation.missing_usage++
    observation.missing_usage += row.missing
    observation.open_steps += Number(row.open)
    busy ||= row.selectedTurn || (id !== rootId && ctx.agents.get(id)?.status === 'running')
    spans.push(...row.spans)
    for (const child of row.children) {
      if (queue.length + visited.size >= MAX_SESSIONS) observation.missing_sessions++
      else queue.push({ id: child.childId, parent: id, external: child.mode === 'external' })
    }
  }
  observation.sessions = Math.max(1, observation.sessions)
  let goal
  try { goal = ctx.goals.get(state.agent) } catch { goal = undefined }
  const rounds = goal?.id === state.request.goal_id
    ? Math.max(0, goal.roundsStarted - Number(rootTurn)) : state.request.usage.rounds
  return { usage: { rounds, tokens, seconds: wallSeconds(spans) }, observation,
    members, liveSessions, interruptible, rootTurn, busy }
}

export function createGoalTreeBudget(ctx) {
  if (typeof ctx?.sessions?.get !== 'function' || typeof ctx.sessions.flush !== 'function'
      || typeof ctx?.sessionPersistence?.open !== 'function' || typeof ctx?.agents?.get !== 'function'
      || typeof ctx?.subagents?.interrupt !== 'function' || typeof ctx?.goals?.pause !== 'function') return null

  const roots = new Map(), owners = new Map(), edits = new Map(), artifactCache = new Map(), disposers = []
  let disposed = false

  function release(state) {
    roots.delete(state.agent.session.id)
    for (const member of state.members) if (owners.get(member) === state) owners.delete(member)
  }

  function stateFor(agent, root, request, policy) {
    const id = agent.session.id
    let state = roots.get(id)
    if (state && (state.agent !== agent || state.request.goal_id !== request.goal_id)) {
      release(state)
      state = undefined
    }
    if (!state) {
      state = {
        agent, root, request, policy, members: new Set([id]), cold: new Map(),
        pathId: null, lastPathId: null, reminded: new Set(), tokenLimit: Infinity, wallLimit: Infinity,
        pause: null, stop: null, recovering: false, recovered: false, nextRecovery: 0,
        recoveryFailure: null, recoveryAttempts: 0, roundLimitExtensions: 0,
        capped: false, attemptsExhausted: false, capabilityWarned: false,
        recoveredStopId: null, blocked: false, coldHold: false, restoredPause: false,
      }
      roots.set(id, state)
      owners.set(id, state)
    }
    return state
  }

  function resetRecovery(state, resetExtensions) {
    state.recoveryAttempts = 0
    state.capped = false
    state.attemptsExhausted = false
    state.recoveryFailure = null
    state.nextRecovery = 0
    state.capabilityWarned = false
    if (resetExtensions) state.roundLimitExtensions = 0
  }

  function sample(state) {
    const reading = observeTree(ctx, state)
    for (const member of reading.members) {
      state.members.add(member)
      owners.set(member, state)
    }
    return reading
  }

  function log(state, code) {
    ctx.logger?.info?.(`software-project-governance: DSH goal ${state.request.goal_id} (${code})`)
  }

  function warn(state, code) {
    ctx.logger?.warn?.(`software-project-governance: DSH goal ${state.request.goal_id} (${code})`)
  }

  function fail(state, code, detail) {
    const message = detail ? `${code} (${detail})` : code
    if (state.recoveryFailure === message) return
    state.recoveryFailure = message
    warn(state, message)
  }

  function writeMarker(state) {
    if (!state.pause) return
    if (!writeRecoveryMarker(state.root, state.request.goal_id,
      state.agent?.session?.id, state.pause)) {
      warn(state, 'GOAL_RECOVERY_MARKER_WRITE_FAILED')
    }
  }

  function clearMarker(state) {
    try {
      clearRecoveryMarker(state.root, state.request.goal_id, state.agent?.session?.id)
    } catch { /* marker cleanup is best-effort */ }
  }

  function fillPauseFromArtifact(state, pause) {
    const read = bridgeArtifact(state.root, state.request.goal_id, artifactCache)
    if (read.artifact) fillPause(pause, read.artifact)
    else if (read.error) fail(state, read.error, read.detail)
    return read
  }

  function signalStop(state, reading) {
    const stop = state.stop
    let goal
    try { goal = ctx.goals.get(state.agent) } catch { goal = undefined }
    if (goal?.id === state.request.goal_id && goal.phase === 'active') {
      try {
        ctx.goals.pause(state.agent, { id: goal.id, revision: goal.revision })
      } catch {
        stop.pauseFailed = true
        stop.errors.add(state.agent.session.id)
      }
    }
    if (reading.rootTurn && state.agent.status === 'running') {
      try { state.agent.cancel({ kind: 'user' }, { keepInbox: true }) }
      catch { stop.errors.add(state.agent.session.id) }
    }
    for (const id of reading.interruptible) {
      if (stop.signalled.has(id)) continue
      try { ctx.subagents.interrupt(id, { kind: 'ancestor', agent: state.agent }) }
      catch { stop.errors.add(id) }
      stop.signalled.add(id)
    }
  }

  function safetyFallback(state, reading) {
    const stop = state.stop
    if (!stop?.pauseFailed || stop.blockedFallback) return
    if (!(reading.rootTurn && state.agent.status === 'running')) return
    stop.blockedFallback = true
    try {
      const goal = ctx.goals.get(state.agent)
      if (goal?.id === state.request.goal_id && goal.phase === 'active') {
        ctx.goals.block(state.agent, { id: goal.id, revision: goal.revision }, {
          code: 'governance-tree-budget',
          message: 'Governance tree budget stop could not pause and cancel the running goal round (TREE_BUDGET_STOP_FAILED).',
        })
      }
    } catch { stop.errors.add(state.agent.session.id) }
    fail(state, 'TREE_BUDGET_STOP_FAILED')
  }

  async function submit(state, action, reading) {
    const { stop, request } = state
    return state.policy(state.root, { ...request, action, revision: stop.revision, usage: reading.usage,
      tree: { id: stop.id, observation: reading.observation } })
  }

  async function advance(state, reading) {
    const stop = state.stop
    if (!stop || stop.pending || stop.done) return
    stop.pending = true
    try {
      if (!stop.durable) {
        const answer = await submit(state, 'tree-stop', reading)
        if (disposed || state.stop !== stop) return
        if (answer?.code === 'TREE_BUDGET_REMINDER') {
          const reminded = reminderDimensions(answer)
          const dimensions = reminded.size ? reminded
            : (Array.isArray(stop.dimensions) && stop.dimensions.length ? stop.dimensions : DIMENSIONS)
          for (const dimension of dimensions) state.reminded.add(dimension)
          state.stop = undefined
          log(state, 'TREE_BUDGET_REMINDER')
          return
        }
        if (!TREE_STOP_CODES.has(answer?.code) || answer.tree_stop?.id !== stop.id) {
          if (answer?.code === 'STALE_REVISION' && state.request.revision > stop.revision) stop.revision = state.request.revision
          if (stop.fault !== answer?.code) {
            stop.fault = answer?.code
            log(state, 'TREE_STOP_POLICY_FAILED')
          }
          return
        }
        state.pause = outcomePause(answer)
        state.restoredPause = false
        resetRecovery(state, false)
        fillPauseFromArtifact(state, state.pause)
        state.lastPathId = state.pause.path_id_at_pause
        writeMarker(state)
        stop.durable = true
        stop.deadline = Date.now() + TAIL_MS
        log(state, 'TREE_BUDGET_STOPPED')
      }
      reading = sample(state)
      signalStop(state, reading)
      reading = sample(state)
      if ((reading.busy || reading.observation.missing_sessions) && Date.now() < stop.deadline) return
      safetyFallback(state, reading)
      const cuts = new Map([...reading.liveSessions].map((session) => [session, session.seq - 1]))
      const flushed = await Promise.all([...cuts].map(([session, seq]) => flushCut(ctx, session, seq)))
      if (disposed || state.stop !== stop) return
      reading = sample(state)
      signalStop(state, reading)
      const changing = [...reading.liveSessions].filter((session) => cuts.get(session) !== session.seq - 1)
      if ((reading.busy || changing.length) && Date.now() < stop.deadline) return
      safetyFallback(state, reading)
      reading.observation.flush_failures = stop.errors.size
        + changing.length + flushed.filter((success) => !success).length
      if (reading.busy && reading.observation.open_steps === 0) reading.observation.open_steps = 1
      const answer = await submit(state, 'tree-settle', reading)
      if (disposed || state.stop !== stop) return
      if (answer?.code === 'TREE_TAIL_RECORDED' && answer.tree_stop?.id === stop.id) {
        stop.done = true
        if (state.pause?.tree_stop?.id === answer.tree_stop.id) {
          state.pause.tree_stop = stopRecord(answer.tree_stop) ?? state.pause.tree_stop
        }
        log(state, 'TREE_TAIL_RECORDED')
      }
    } finally {
      stop.pending = false
    }
  }

  function stageEdit(sessionId, goalId, value) {
    let goals = edits.get(sessionId)
    if (!goals) {
      goals = new Map()
      edits.set(sessionId, goals)
    }
    const rows = goals.get(goalId) ?? []
    rows.push(value)
    goals.set(goalId, rows)
  }

  function roundLimitEdit(sessionId, goalId) {
    const rows = edits.get(sessionId)?.get(goalId)
    return rows?.length ? { ...rows[0] } : null
  }

  function ackRoundLimitEdit(sessionId, goalId) {
    const goals = edits.get(sessionId)
    const rows = goals?.get(goalId)
    if (!rows?.length) return
    rows.shift()
    if (!rows.length) goals.delete(goalId)
    if (!goals.size) edits.delete(sessionId)
  }

  function succeed(state, code = 'GOAL_RESUMED') {
    clearMarker(state)
    state.recoveredStopId = state.pause?.tree_stop?.id ?? null
    state.pause = null
    state.stop = undefined
    state.recoveryFailure = null
    state.recovered = true
    state.recoveryAttempts = 0
    state.nextRecovery = 0
    state.capped = false
    state.attemptsExhausted = false
    state.tokenLimit = Infinity
    state.wallLimit = Infinity
    state.blocked = false
    state.coldHold = false
    state.restoredPause = false
    log(state, code)
  }

  async function recover(state) {
    const pause = state.pause
    if (!pause || state.recovering || state.recovered || Date.now() < (state.nextRecovery ?? 0)) return
    if (pause.tree_stop && pause.tree_stop.status === 'PENDING') return
    state.recovering = true
    try {
      const goalId = state.request.goal_id
      const read = bridgeArtifact(state.root, goalId, artifactCache)
      if (read.error) {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, read.error, read.detail)
        return
      }
      const artifact = read.artifact
      if (!artifact || artifact.goal_id !== goalId || typeof artifact.state !== 'string'
          || !isCount(artifact.revision)) {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_RECOVERY_FAILED', 'artifact fields invalid')
        return
      }
      const currentPath = artifact.path_state?.current_path_id
      if (typeof currentPath === 'string' && currentPath !== state.lastPathId) {
        state.lastPathId = currentPath
        if (currentPath !== pause.path_id_at_pause) {
          state.recoveryAttempts = 0
          state.roundLimitExtensions = 0
          state.capped = false
          state.attemptsExhausted = false
          state.recoveryFailure = null
          state.nextRecovery = 0
        }
      }
      if (artifact.state === 'BLOCKED') {
        if (!state.blocked) {
          state.blocked = true
          log(state, 'GOAL_BLOCKED')
        }
        return
      }
      state.blocked = false
      if (state.capped || state.attemptsExhausted) return
      if (state.recoveryAttempts >= MAX_RECOVERY_ATTEMPTS) {
        state.attemptsExhausted = true
        fail(state, 'GOAL_RECOVERY_FAILED', `attempts=${MAX_RECOVERY_ATTEMPTS}`)
        return
      }
      if (!recoveryReleased(artifact, goalId, pause)) return
      state.recoveryAttempts += 1
      const goals = ctx.goals
      if (typeof goals.resume !== 'function' || typeof goals.edit !== 'function') {
        if (!state.capabilityWarned) {
          state.capabilityWarned = true
          state.nextRecovery = Infinity
          fail(state, 'GOAL_RECOVERY_API_UNAVAILABLE')
        }
        return
      }
      let goal
      try { goal = goals.get(state.agent) } catch { goal = undefined }
      if (!goal || goal.id !== goalId || !isCount(goal.revision)
          || !Number.isSafeInteger(goal.roundsStarted)) {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_RECOVERY_FAILED', 'goal fields invalid')
        return
      }
      if (goal.phase === 'active') {
        succeed(state, 'GOAL_ALREADY_ACTIVE')
        return
      }
      if (goal.phase !== 'paused') {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        return
      }
      try {
        goals.resume(state.agent, { id: goal.id, revision: goal.revision })
        succeed(state)
        return
      } catch (error) {
        if (!roundsExhausted(error)) {
          state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
          fail(state, 'GOAL_RESUME_FAILED')
          return
        }
      }
      if (state.roundLimitExtensions >= MAX_ROUND_LIMIT_EXTENSIONS) {
        state.capped = true
        fail(state, 'GOAL_ROUND_LIMIT_EXTENSION_CAP', `edits=${state.roundLimitExtensions}`)
        return
      }
      let current
      try { current = goals.get(state.agent) } catch { current = undefined }
      if (!current || current.id !== goalId || !isCount(current.revision)
          || !isCount(current.maxGoalRounds) || !Number.isSafeInteger(current.roundsStarted)) {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_RECOVERY_FAILED', 'revision re-read failed')
        return
      }
      const oldMax = current.maxGoalRounds
      const newMax = oldMax + Math.max(1, Math.ceil(oldMax / 2))
      try {
        goals.edit(state.agent, { id: current.id, revision: current.revision }, { maxGoalRounds: newMax })
      } catch {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_EDIT_FAILED')
        return
      }
      state.roundLimitExtensions += 1
      stageEdit(state.agent.session.id, current.id, {
        old_max_rounds: oldMax, new_max_rounds: newMax,
        rounds_started: current.roundsStarted, reason: EDIT_REASON,
      })
      log(state, 'GOAL_ROUND_LIMIT_EXTENDED')
      let fresh
      try { fresh = goals.get(state.agent) } catch { fresh = undefined }
      if (!fresh || fresh.id !== current.id || !isCount(fresh.revision)) {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_RECOVERY_FAILED', 'revision re-read failed')
        return
      }
      try {
        goals.resume(state.agent, { id: fresh.id, revision: fresh.revision })
      } catch {
        state.nextRecovery = Date.now() + RECOVERY_RETRY_MS
        fail(state, 'GOAL_RESUME_FAILED')
        return
      }
      succeed(state)
    } finally {
      state.recovering = false
    }
  }

  function tick(state) {
    let goal
    try { goal = ctx.goals.get(state.agent) } catch { return }
    if (ctx.agents.get(state.agent.session.id) !== state.agent || !goal
        || goal.id !== state.request.goal_id || goal.phase === 'complete') {
      if (goal?.phase === 'complete') clearMarker(state)
      release(state)
      return
    }
    if (state.pause) {
      if (state.stop && !state.stop.done) {
        void advance(state, sample(state)).catch(() => log(state, 'TREE_BUDGET_SUPERVISOR_FAILED'))
      }
      void recover(state).catch(() => warn(state, 'GOAL_RECOVERY_FAILED'))
      return
    }
    if (state.stop) {
      if (!state.stop.done) {
        void advance(state, sample(state)).catch(() => log(state, 'TREE_BUDGET_SUPERVISOR_FAILED'))
      }
      return
    }
    const reading = sample(state)
    const crossed = []
    if (!state.reminded.has('tokens') && isAmount(state.tokenLimit)
        && reading.usage.tokens >= state.tokenLimit) crossed.push('tokens')
    if (!state.reminded.has('wall_clock') && isAmount(state.wallLimit)
        && reading.usage.seconds >= state.wallLimit) crossed.push('wall_clock')
    if (!crossed.length) return
    state.stop = { id: randomBytes(16).toString('hex'), revision: state.request.revision,
      deadline: Infinity, signalled: new Set(), errors: new Set(), dimensions: crossed }
    void advance(state, reading).catch(() => log(state, 'TREE_BUDGET_SUPERVISOR_FAILED'))
  }

  function safeTick(state) {
    try { tick(state) } catch { log(state, 'TREE_BUDGET_SUPERVISOR_FAILED') }
  }

  function watch({ agent, root, request, outcome, policy }) {
    const state = stateFor(agent, root, request, policy)
    state.root = root ?? state.root
    state.policy = policy ?? state.policy
    if (outcome.status === 'ALLOW') {
      const budget = pathBudget(outcome)
      const pathId = pathIdFrom(outcome)
      const pathChanged = pathId !== state.pathId
      if (pathChanged) {
        state.pathId = pathId
        state.reminded = new Set()
        state.tokenLimit = Infinity
        state.wallLimit = Infinity
      }
      for (const dimension of DIMENSIONS) {
        const current = budget?.[dimension]
        if (current?.triggered === true) state.reminded.add(dimension)
        else if (current?.triggered === false && isAmount(current.line)) state.reminded.delete(dimension)
      }
      const zones = outcome.budget?.zones
      if (isAmount(budget?.tokens?.line)) state.tokenLimit = budget.tokens.line
      else if (isAmount(zones?.tokens?.limit)) state.tokenLimit = zones.tokens.limit
      if (isAmount(budget?.wall_clock?.line)) state.wallLimit = budget.wall_clock.line
      else if (isAmount(zones?.wall_clock?.limit)) state.wallLimit = zones.wall_clock.limit
      state.pause = null
      state.stop = undefined
      state.recoveryFailure = null
      state.recovered = false
      state.recoveryAttempts = 0
      state.capped = false
      state.attemptsExhausted = false
      state.capabilityWarned = false
      state.nextRecovery = 0
      state.recoveredStopId = null
      state.blocked = false
      state.coldHold = false
      state.restoredPause = false
      clearMarker(state)
      if (pathChanged) state.roundLimitExtensions = 0
      state.request = request
    } else if (outcome.tree_stop) {
      if (outcome.cold_seed && outcome.tree_stop.id === state.recoveredStopId) return false
      if (!outcome.cold_seed) state.coldHold = false
      if (!state.stop) {
        const { id: stopId, revision, status } = outcome.tree_stop
        state.stop = { id: stopId, revision, durable: true, deadline: Date.now() + TAIL_MS,
          signalled: new Set(), errors: new Set(), done: status !== 'PENDING' }
      }
      if (!state.pause) {
        state.pause = outcomePause(outcome)
        state.restoredPause = false
        resetRecovery(state, false)
        if (!outcome.cold_seed) {
          fillPauseFromArtifact(state, state.pause)
          writeMarker(state)
        } else {
          state.coldHold = true
        }
        state.lastPathId = state.pause.path_id_at_pause
      }
    }
    safeTick(state)
    return Boolean(state.stop || state.pause)
  }

  function adopt({ agent, root, request, outcome, pause, policy }) {
    if (disposed || !agent?.session?.id || !request?.goal_id) return false
    const record = pauseRecord(pause)
    if (!record) return false
    const state = stateFor(agent, root, request, policy)
    const previousStop = state.stop
    const previousPause = state.pause
    state.root = root ?? state.root
    state.policy = policy ?? state.policy
    state.request = request
    resetRecovery(state, true)
    state.pause = mergePause(record, previousPause)
    state.recovered = false
    state.recoveredStopId = null
    state.blocked = false
    state.coldHold = false
    state.restoredPause = false
    fillPauseFromArtifact(state, state.pause)
    state.lastPathId = state.pause.path_id_at_pause
    state.stop = undefined
    if (state.pause.tree_stop?.status === 'PENDING') {
      state.stop = {
        id: state.pause.tree_stop.id,
        revision: isCount(state.pause.tree_stop.revision) ? state.pause.tree_stop.revision : request.revision,
        durable: true, deadline: Date.now() + TAIL_MS,
        signalled: new Set(), errors: new Set(),
      }
    } else if (previousStop && !previousStop.done) {
      state.stop = previousStop
      state.pause.tree_stop = {
        id: previousStop.id, status: 'PENDING',
        ...(isCount(previousStop.revision) ? { revision: previousStop.revision } : {}),
      }
    }
    writeMarker(state)
    safeTick(state)
    return true
  }

  function restore({ agent, root, request, pause, policy }) {
    if (disposed || !agent?.session?.id || !request?.goal_id) return false
    const record = markerPauseRecord(pause)
    if (!record) return false
    const previous = roots.get(agent.session.id)
    if (previous && previous.agent === agent
        && previous.request.goal_id === request.goal_id
        && (previous.recovered || previous.pause || previous.stop)) {
      safeTick(previous)
      return true
    }
    const state = stateFor(agent, root, request, policy)
    state.root = root ?? state.root
    state.policy = policy ?? state.policy
    state.request = request
    if (state.pause || state.stop) {
      safeTick(state)
      return true
    }
    resetRecovery(state, true)
    state.pause = record
    state.recovered = false
    state.recoveredStopId = null
    state.blocked = false
    state.coldHold = false
    state.restoredPause = true
    state.lastPathId = record.path_id_at_pause
    state.stop = undefined
    if (record.tree_stop?.status === 'PENDING') {
      state.stop = {
        id: record.tree_stop.id,
        revision: isCount(record.tree_stop.revision) ? record.tree_stop.revision : request.revision,
        durable: true, deadline: Date.now() + TAIL_MS,
        signalled: new Set(), errors: new Set(), done: false,
      }
    }
    safeTick(state)
    return true
  }

  function goalIdFor(sessionId) {
    return owners.get(sessionId)?.request.goal_id ?? null
  }

  function isGoalHeld(sessionId, goalId) {
    const state = owners.get(sessionId)
    return Boolean(state && state.request.goal_id === goalId && (state.stop || state.pause))
  }

  function isColdSeeded(sessionId, goalId) {
    const state = owners.get(sessionId)
    return Boolean(state && state.request.goal_id === goalId && state.coldHold)
  }

  function artifactFor(root, goalId) {
    return bridgeArtifact(root, goalId, artifactCache)
  }

  function goalNotice(sessionId) {
    const state = owners.get(sessionId)
    return state ? noticeText(state, artifactCache) : ''
  }

  async function coldRootFor(agent) {
    try { return await coldOwner(ctx, agent) }
    catch { return null }
  }

  function onEvent(session, event) {
    const state = owners.get(session.id)
    if (state && OBSERVED_EVENTS.has(event.type)) safeTick(state)
  }

  const interval = setInterval(() => roots.forEach(safeTick), TICK_MS)
  interval.unref?.()
  function dispose() {
    disposed = true
    clearInterval(interval)
    for (const remove of disposers) if (typeof remove === 'function') remove()
    roots.clear()
    owners.clear()
    edits.clear()
    artifactCache.clear()
  }
  try {
    disposers.push(ctx.on('session/event', onEvent))
    return { watch, adopt, restore, isGoalHeld, isColdSeeded, artifactFor, goalIdFor, goalNotice,
      coldRootFor, roundLimitEdit, ackRoundLimitEdit, dispose }
  } catch {
    dispose()
    return null
  }
}
