import { randomUUID } from 'node:crypto'
import { dirname, join, resolve } from 'node:path'
import { homedir } from 'node:os'
import { fileURLToPath } from 'node:url'
import {
  clearAccountCredential,
  readAccountCredential,
  writeAccountCredential,
} from './lib/adventure-account-store.js'
import { readBindings, writeBindings } from './lib/adventure-binding-store.js'
import { AdventureEventDispatcher } from './lib/adventure-event-dispatcher.js'
import { AdventureEventLogStore } from './lib/adventure-event-log.js'
import { formatEventNotifications } from './lib/adventure-events.js'
import {
  AdventureHeartbeat,
  DEFAULT_HEARTBEAT_INTERVAL_MS,
  isHeartbeatFatalError,
} from './lib/adventure-heartbeat.js'
import { AdventureHttpService, bindAdventureService } from './lib/adventure-http-service.js'
import { applyPolicyPatch, defaultPolicy } from './lib/adventure-policy.js'
import { readPolicyLibrary, writePolicyLibrary } from './lib/adventure-policy-store.js'
import {
  ADVENTURE_PROMPT_ORDER,
  ADVENTURE_PROMPT_SECTION,
  buildAccountPrompt,
  buildControlPrompt,
  buildDelegatedPrompt,
} from './lib/adventure-prompt.js'
import { registerAdventureTools } from './lib/adventure-tools.js'
import { AdventureNeighborhoodWatcher } from './lib/adventure-watcher.js'
import { assertAdventureService } from './lib/game-service.js'

export const name = 'yam-adventure'
export const inject = ['tools', 'agents', 'systemPrompt']

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const DATA_DIR_OVERRIDE = process.env.YAM_ADVENTURE_DATA_DIR
const SESSION_FILE_OVERRIDE = process.env.YAM_ADVENTURE_SESSION_FILE
  || (DATA_DIR_OVERRIDE ? join(resolve(DATA_DIR_OVERRIDE), 'saves', 'session.json') : null)
const DEFAULT_SESSION_FILE = SESSION_FILE_OVERRIDE
  ? resolve(SESSION_FILE_OVERRIDE)
  : resolve(PLUGIN_DIR, '..', 'saves', 'session.json')
const FALLBACK_SESSION_FILES = SESSION_FILE_OVERRIDE
  ? []
  : [
      join(homedir(), 'Documents', 'YamAdventure', 'saves', 'session.json'),
      ...(process.env.OneDrive
        ? [join(process.env.OneDrive, 'Documents', 'YamAdventure', 'saves', 'session.json')]
        : []),
    ]
const BINDING_FILE = join(PLUGIN_DIR, 'data', 'binding.json')
const POLICY_FILE = join(PLUGIN_DIR, 'data', 'event-policy.json')
const ACCOUNT_FILE = process.env.YAM_ADVENTURE_ACCOUNT_FILE
  ? resolve(process.env.YAM_ADVENTURE_ACCOUNT_FILE)
  : join(PLUGIN_DIR, 'data', 'account.json')
const EVENT_LOG_DIR = process.env.YAM_ADVENTURE_EVENT_LOG_DIR
  ? resolve(process.env.YAM_ADVENTURE_EVENT_LOG_DIR)
  : join(PLUGIN_DIR, 'data', 'event-log')
const NOTIFICATION_SOURCE = 'yam-adventure'
const LOGIN_GUIDANCE = 'Call adventure_login with the account nickname and password '
  + '(add joinCode only for first-time registration of a new account).'
const DELEGATED_ACCOUNT_GUIDANCE = 'Adventure account tools belong to the top-level conversation of this subagent tree. '
  + 'This delegated agent must not log in, log out, resume or control the account; report back to the main conversation, '
  + 'which owns the account and its controller.'

const log = (...args) => console.error('[yam-adventure]', ...args)

function readBindingsSafe(file) {
  try {
    return readBindings(file)
  } catch (error) {
    log('Could not read the Adventure binding state:', error?.message || error)
    return {}
  }
}

function readPolicyLibrarySafe(file) {
  try {
    return readPolicyLibrary(file)
  } catch (error) {
    log('Could not read the Adventure event policy; using defaults:', error?.message || error)
    return {}
  }
}

function policyKey(binding) {
  return `${encodeURIComponent(binding.worldId)}/${encodeURIComponent(binding.actorId)}`
}

/** Remove queued automatic Adventure events while keeping other inbox messages. */
export function clearPendingNotifications(agent) {
  if (!agent || !agent.inbox || !Array.isArray(agent.inbox.nextTurn)) return
  for (const message of [...agent.inbox.nextTurn]) {
    if (!message || message.source?.kind !== NOTIFICATION_SOURCE) continue
    try {
      agent.inbox.remove(message.id)
    } catch (error) {
      log('Could not clear a queued Adventure event:', error?.message || error)
    }
  }
}

/**
 * @param {object} ctx DSH plugin context
 * @param {object} [options] test/host overrides; DSH passes its Config object here
 */
export function apply(ctx, options = {}) {
  const sessionFile = options.sessionFile ?? DEFAULT_SESSION_FILE
  const fallbackSessionFiles = options.fallbackSessionFiles ?? FALLBACK_SESSION_FILES
  const bindingFile = options.bindingFile ?? BINDING_FILE
  const policyFile = options.policyFile ?? POLICY_FILE
  const accountFile = options.accountFile ?? ACCOUNT_FILE
  const eventLogDir = options.eventLogDir ?? EVENT_LOG_DIR
  const heartbeatIntervalMs = Number.isFinite(options.heartbeatIntervalMs)
    && options.heartbeatIntervalMs > 0
    ? options.heartbeatIntervalMs
    : DEFAULT_HEARTBEAT_INTERVAL_MS

  const service = assertAdventureService(new AdventureHttpService({
    sessionFile,
    fallbackSessionFiles,
  }))
  let bindings = readBindingsSafe(bindingFile)
  let policyLibrary = readPolicyLibrarySafe(policyFile)
  let credential = null
  let credentialError = null
  const eventLog = new AdventureEventLogStore({
    directory: eventLogDir,
    log: (...args) => log(...args),
  })
  const runtimes = new Map()
  const notices = new Map()
  const autoResumeInFlight = new Map()
  const autoResumeFailures = new Map()
  const autoResumeBlocked = new Set()
  let accountQueue = Promise.resolve()
  let disposed = false

  function subagentsService() {
    try {
      if (typeof ctx.get === 'function') {
        const candidate = ctx.get('subagents')
        if (candidate && typeof candidate.rootOf === 'function') return candidate
      }
    } catch (error) {
      log('Could not inspect the optional subagents service:', error?.message || error)
    }
    try {
      const candidate = ctx.subagents
      if (candidate && typeof candidate.rootOf === 'function') return candidate
    } catch (error) {
      log('Could not inspect the optional ctx.subagents service:', error?.message || error)
    }
    return null
  }

  /**
   * Only a subagent-tree root (a top-level conversation) may own the saved
   * account. With no subagents service every live agent is treated as
   * ordinary/root. A UNAUTHORIZED rootOf result means the caller is a
   * delegated child and is therefore explicitly not a root.
   */
  function isRootAgent(agent) {
    if (!agent || typeof agent !== 'object') return false
    const subagents = subagentsService()
    if (!subagents) return true
    try {
      return subagents.rootOf(agent) === agent
    } catch (error) {
      if (error?.code !== 'UNAUTHORIZED') {
        log('Could not resolve the subagent root for', agent.id, ':', error?.message || error)
      }
      return false
    }
  }

  function assertTopLevelAgent(agentId) {
    const agent = ctx.agents.get(agentId)
    if (!agent) throw new Error('This Adventure action requires a live agent context.')
    if (!isRootAgent(agent)) throw new Error(DELEGATED_ACCOUNT_GUIDANCE)
    return agent
  }

  function refreshCredential() {
    try {
      credential = readAccountCredential(accountFile)
      credentialError = null
    } catch (error) {
      credential = null
      credentialError = `The saved Adventure account credential could not be read: ${error.message}. ${LOGIN_GUIDANCE}`
      log('Could not read the Adventure account credential:', error?.message || error)
    }
    return credential
  }
  refreshCredential()

  function credentialSummary() {
    if (!credential) return null
    return {
      accountName: credential.accountName,
      actorId: credential.actorId,
      actorName: credential.actorName,
      worldId: credential.worldId,
      worldName: credential.worldName,
    }
  }

  function setNotice(agentId, message) {
    if (typeof agentId !== 'string' || agentId === '') return
    if (message) notices.set(agentId, message)
    else notices.delete(agentId)
  }

  function clearCredential() {
    credential = null
    credentialError = null
    try {
      clearAccountCredential(accountFile)
      return null
    } catch (error) {
      const message = `Could not remove the saved Adventure account credential: ${error.message}`
      log(message)
      return message
    }
  }

  function persistCredential(result, { accountName = '' } = {}) {
    const previous = credential
    const next = {
      version: 1,
      resumeToken: result.resumeToken,
      resumeRevision: result.resumeRevision,
      worldId: result.worldId,
      worldName: result.worldName || '',
      accountName: accountName || previous?.accountName || result.actor?.name || '',
      actorId: result.actor.actorId,
      actorName: result.actor.name || '',
      kind: result.actor.kind || 'ai',
      savedAt: new Date().toISOString(),
    }
    try {
      credential = writeAccountCredential(accountFile, next)
      credentialError = null
    } catch (error) {
      // Keep working in this process, but surface that a restart cannot resume.
      credential = next
      credentialError = `Could not save the Adventure account resume credential: ${error.message}`
      log('Could not save the Adventure account credential:', error?.message || error)
    }
    return credential
  }

  function presenceSafeInterval() {
    const graceSeconds = service.lastSessionInfo?.presenceGraceSeconds
    if (Number.isFinite(graceSeconds) && graceSeconds > 0) {
      return Math.min(heartbeatIntervalMs, Math.max(250, Math.floor(graceSeconds * 1000 / 3)))
    }
    return heartbeatIntervalMs
  }

  function bindingFor(agentId) {
    const binding = bindings[agentId]
    return binding ? { ...binding } : null
  }

  function stopRuntime(agentId) {
    const runtime = runtimes.get(agentId)
    if (!runtime) return
    try {
      runtime.heartbeat?.stop()
    } catch (error) {
      log('Could not stop the Adventure heartbeat:', error?.message || error)
    }
    try {
      runtime.watcher?.stop()
    } catch (error) {
      log('Could not stop the Adventure watcher:', error?.message || error)
    }
    runtimes.delete(agentId)
  }

  function runtimeFor(agentId) {
    const binding = bindings[agentId]
    if (!binding) return null
    if (!service.getControllerGrant(agentId, binding.actorId)) return null
    const existing = runtimes.get(agentId)
    if (existing
      && existing.binding.worldId === binding.worldId
      && existing.binding.actorId === binding.actorId) {
      return existing
    }
    if (existing) stopRuntime(agentId)

    const boundService = bindAdventureService(service, binding, { controllerOwner: agentId })
    const policy = policyLibrary[policyKey(binding)] || defaultPolicy()
    try {
      eventLog.setRetention(binding, policy.retentionMaxEvents)
    } catch (error) {
      log('Could not apply the Adventure event-log retention:', error?.message || error)
    }
    const runtime = {
      agentId,
      binding: { ...binding },
      policy,
      boundService,
      watcher: null,
      dispatcher: null,
      heartbeat: null,
    }
    runtime.dispatcher = new AdventureEventDispatcher({
      service: boundService,
      eventLog,
      getPolicy: () => runtime.policy,
      notify: (notifyAgentId, notifications, state) => notifyAgent(notifyAgentId, notifications, state),
      log: (...args) => log(...args),
    })
    runtime.watcher = new AdventureNeighborhoodWatcher({
      service: boundService,
      onEvent: (eventAgentId, event, state, signal) => runtime.dispatcher.handle(eventAgentId, event, state, signal),
      onWorldMismatch: (eventAgentId, expectedWorldId, state) => {
        handleWorldMismatch(eventAgentId, expectedWorldId, state)
      },
      log: (...args) => log(...args),
    })
    runtime.heartbeat = new AdventureHeartbeat({
      intervalMs: heartbeatIntervalMs,
      getIntervalMs: () => presenceSafeInterval(),
      heartbeat: (signal) => pulseAgent(agentId, signal),
      onFatal: (error) => {
        if (!disposed) log(`Adventure account heartbeat stopped for ${agentId}:`, error?.message || error)
      },
      log: (...args) => log(...args),
    })
    runtimes.set(agentId, runtime)
    return runtime
  }

  function clearPendingFor(agentId) {
    const agent = ctx.agents.get(agentId)
    if (agent) clearPendingNotifications(agent)
  }

  function handleWorldMismatch(agentId, expectedWorldId, state) {
    if (disposed) return
    const binding = bindings[agentId]
    if (!binding || binding.worldId !== expectedWorldId) return
    clearPendingFor(agentId)
    stopRuntime(agentId)
    const runningWorld = `${state?.worldName || state?.seed || 'an unknown world'} (${state?.worldId || 'no worldId'})`
    setNotice(agentId, `The running world changed to ${runningWorld}, but this conversation's Adventure account belongs to world ${expectedWorldId}. Use adventure_login to sign in or register in the current world. No character was created automatically.`)
    log(
      `The running world changed to ${runningWorld}; the bound agent ${agentId} must adventure_login to sign in again.`,
    )
  }

  function notifyAgent(agentId, notifications, state) {
    if (disposed) return
    const binding = bindings[agentId]
    if (!binding) return
    if (state?.worldId !== binding.worldId) return
    if (!state?.self || state.self.actorId !== binding.actorId) return
    const agent = ctx.agents.get(agentId)
    if (!agent || typeof agent.followup !== 'function') return
    let text
    try {
      text = formatEventNotifications(notifications, state)
    } catch (error) {
      log('Could not format the Adventure event:', error?.message || error)
      return
    }
    if (!text) return
    try {
      clearPendingNotifications(agent)
      agent.followup({
        id: randomUUID(),
        role: 'user',
        content: [{ type: 'text', text }],
        source: { kind: NOTIFICATION_SOURCE },
      })
    } catch (error) {
      log('Failed to wake the agent for an Adventure event:', error?.message || error)
    }
  }

  function startWatcher(agentId, initialState = null) {
    const runtime = runtimeFor(agentId)
    if (!runtime) return
    const agent = ctx.agents.get(agentId)
    if (!agent) return
    clearPendingNotifications(agent)
    try {
      ctx.agents.withoutInitiator(() => {
        runtime.watcher.setAgent(
          agentId,
          runtime.binding.actorId,
          initialState,
          runtime.binding.worldId,
        )
        runtime.heartbeat.start()
      })
    } catch (error) {
      log('Could not start the Adventure watcher:', error?.message || error)
    }
  }

  function bindAgent(agentId, binding, initialState = null) {
    if (disposed) return
    if (typeof agentId !== 'string' || agentId.trim() === '') return
    if (!binding
      || typeof binding.worldId !== 'string' || binding.worldId.trim() === ''
      || typeof binding.actorId !== 'string' || binding.actorId.trim() === '') {
      throw new Error('Adventure binding requires a worldId and actorId.')
    }
    const previous = bindings[agentId]
    const next = { worldId: binding.worldId.trim(), actorId: binding.actorId.trim() }
    if (previous) {
      clearPendingFor(agentId)
      stopRuntime(agentId)
    }
    bindings[agentId] = next
    try {
      writeBindings(bindingFile, bindings)
    } catch (error) {
      log('Could not save the Adventure binding state:', error?.message || error)
    }
    setNotice(agentId, null)
    runtimeFor(agentId)
    clearPendingFor(agentId)
    startWatcher(agentId, initialState)
  }

  function observeState(agentId, state) {
    if (disposed) return
    const runtime = runtimeFor(agentId)
    if (!runtime || !state || state.worldId !== runtime.binding.worldId) return
    if (!state.self || state.self.actorId !== runtime.binding.actorId) return
    clearPendingFor(agentId)
    try {
      runtime.watcher.observe(agentId, state)
    } catch (error) {
      log('Could not refresh the Adventure watcher state:', error?.message || error)
    }
  }

  function serviceFor(agentId) {
    const runtime = runtimeFor(agentId)
    if (!runtime) {
      throw new Error(`No active Adventure account controller is available in this conversation. ${LOGIN_GUIDANCE}`)
    }
    return runtime.boundService
  }

  // ------------------------------------------------------------- account presence

  function otherLiveControllerHolders(agentId, worldId, actorId) {
    return service.controllerOwnersFor(worldId, actorId)
      .filter((owner) => owner && owner !== agentId && ctx.agents.get(owner))
  }

  function retireOtherControllers(worldId, actorId, ownerAgentId) {
    const candidateIds = new Set([...runtimes.keys(), ...Object.keys(bindings)])
    for (const otherId of candidateIds) {
      if (otherId === ownerAgentId) continue
      const binding = runtimes.get(otherId)?.binding || bindings[otherId]
      if (!binding || binding.worldId !== worldId || binding.actorId !== actorId) continue
      stopRuntime(otherId)
      // A heartbeat for the previous holder may have observed the new
      // controller as unauthorized just before this deliberate local handoff.
      // That stale beat must not keep the old conversation blocked forever.
      autoResumeBlocked.delete(otherId)
      if (ctx.agents.get(otherId)) {
        clearPendingFor(otherId)
        setNotice(
          otherId,
          'Another DSH conversation took over control of this Adventure account. This conversation no longer holds the controller and will not steal it back automatically; call adventure_login explicitly to take control again, or adventure_logout to sign out.',
        )
      }
    }
  }

  /**
   * Automatic resume is deliberately narrow. It may take over a controller
   * only when this conversation is new (no matching binding), or when no other
   * live conversation in this plugin holds the account actor. It is attempted
   * once per agent/credential/server epoch, never in response to a same-server
   * controller-takeover failure, so two conversations cannot fight in a loop.
   */
  function autoResumeAccount(agentId, { signal } = {}) {
    if (autoResumeBlocked.has(agentId)) return Promise.resolve(null)
    const existing = autoResumeInFlight.get(agentId)
    if (existing) return existing
    const promise = runAccountOperation(() => doAutoResumeAccount(agentId, { signal }))
      .finally(() => {
        if (autoResumeInFlight.get(agentId) === promise) autoResumeInFlight.delete(agentId)
      })
    autoResumeInFlight.set(agentId, promise)
    return promise
  }

  async function doAutoResumeAccount(agentId, { signal } = {}) {
    if (disposed) return null
    if (autoResumeBlocked.has(agentId)) return null
    const currentAgent = ctx.agents.get(agentId)
    if (!currentAgent || !isRootAgent(currentAgent)) return null
    refreshCredential()
    const saved = credential
    if (!saved) return null
    const session = await service.sessionInfo()
    const failureKey = [
      agentId, saved.resumeToken, saved.worldId, session.worldId,
      session.startedAt ?? '', session.worldName,
    ].join('\u0000')
    if (autoResumeFailures.has(failureKey)) return null

    if (saved.worldId !== session.worldId) {
      const message = `The saved Adventure account credential belongs to world "${saved.worldName || saved.worldId}" (${saved.worldId}), but the running world is "${session.worldName || session.worldId}" (${session.worldId}). ${LOGIN_GUIDANCE} No character was created automatically.`
      autoResumeFailures.set(failureKey, message)
      setNotice(agentId, message)
      return null
    }

    const binding = bindings[agentId]
    const sameBinding = Boolean(binding)
      && binding.worldId === saved.worldId
      && binding.actorId === saved.actorId
    const holders = otherLiveControllerHolders(agentId, saved.worldId, saved.actorId)
    if (sameBinding && holders.length > 0) {
      setNotice(
        agentId,
        `Another DSH conversation currently controls this Adventure account character (${holders.join(', ')}). This conversation will not steal the controller automatically; call adventure_login explicitly to take over, or adventure_logout to sign out.`,
      )
      return null
    }

    const existingRuntime = runtimeFor(agentId)
    if (existingRuntime) {
      try {
        if (await service.controllerIsCurrent({
          owner: agentId,
          actorId: saved.actorId,
          expectedWorldId: saved.worldId,
        })) {
          return existingRuntime
        }
      } catch (error) {
        throw error
      }
    }

    let result
    try {
      result = await service.resumeAccount({
        resumeToken: saved.resumeToken,
        owner: agentId,
        signal,
        expectedWorldId: saved.worldId,
      })
    } catch (error) {
      if (error?.code === 'INVALID_RESUME_TOKEN') {
        clearCredential()
        const message = `The saved Adventure account resume credential was rejected (INVALID_RESUME_TOKEN). ${LOGIN_GUIDANCE} No character was created automatically.`
        autoResumeFailures.set(failureKey, message)
        setNotice(agentId, message)
        return null
      }
      if (error?.code === 'WORLD_MISMATCH') {
        autoResumeFailures.set(failureKey, error.message)
        setNotice(agentId, error.message)
        return null
      }
      throw error
    }

    const stillLive = ctx.agents.get(agentId)
    if (disposed || !stillLive || !isRootAgent(stillLive)) {
      // The conversation went away while the resume request was in flight.
      service.forgetControllerGrant(agentId)
      return null
    }
    persistCredential(result, { accountName: saved.accountName })
    retireOtherControllers(result.worldId, result.actor.actorId, agentId)
    let state = null
    let stateError = null
    try {
      state = await service.getState({
        actorId: result.actor.actorId,
        controllerOwner: agentId,
        expectedWorldId: result.worldId,
        signal,
      })
    } catch (error) {
      stateError = error
    }
    bindAgent(agentId, { worldId: result.worldId, actorId: result.actor.actorId }, state)
    setNotice(agentId, null)
    for (const key of [...autoResumeFailures.keys()]) {
      if (key.startsWith(`${agentId}\u0000`)) autoResumeFailures.delete(key)
    }
    if (stateError) {
      log('Adventure account resumed, but refreshing state failed:', stateError?.message || stateError)
    }
    return runtimeFor(agentId) || { binding: { worldId: result.worldId, actorId: result.actor.actorId } }
  }

  async function prepareAgent(agentId, { signal } = {}) {
    if (disposed) throw new Error('The Adventure plugin is not active.')
    assertTopLevelAgent(agentId)
    const runtime = runtimeFor(agentId)
    if (runtime) {
      const current = await service.controllerIsCurrent({
        owner: agentId,
        actorId: runtime.binding.actorId,
        expectedWorldId: runtime.binding.worldId,
      })
      if (current) return runtime.binding
      const resumed = await autoResumeAccount(agentId, { signal })
      if (resumed) {
        return runtimeFor(agentId)?.binding || resumed.binding
      }
      stopRuntime(agentId)
      throw new Error(notices.get(agentId) || credentialError
        || `Your Adventure account controller is no longer valid. ${LOGIN_GUIDANCE}`)
    }
    if (credential) {
      const resumed = await autoResumeAccount(agentId, { signal })
      if (resumed) {
        return runtimeFor(agentId)?.binding || resumed.binding
      }
    }
    throw new Error(notices.get(agentId) || credentialError
      || `You are not signed in to an Adventure account in this conversation. ${LOGIN_GUIDANCE}`)
  }

  async function serverRestartedForAgent(agentId) {
    const grant = service.getControllerGrant(agentId)
    if (!grant) return false
    try {
      return await service.controllerServerChanged({ owner: agentId, actorId: grant.actorId })
    } catch (error) {
      return false
    }
  }

  async function pulseAgent(agentId, signal) {
    const runtime = runtimes.get(agentId)
    if (!runtime) return
    try {
      await runtime.boundService.heartbeat({ signal })
      return
    } catch (error) {
      // A newer conversation may retire this runtime and take over the
      // controller while this beat is in flight. That is a deliberate local
      // handoff, not a same-server auth failure of the current holder, and it
      // must not permanently block this conversation from resuming later.
      if (runtimes.get(agentId) !== runtime) return
      if (!isHeartbeatFatalError(error)) throw error
      if (await serverRestartedForAgent(agentId)) {
        if (runtimes.get(agentId) !== runtime) return
        const resumed = await autoResumeAccount(agentId, { signal })
        if (resumed) return
      }
      if (runtimes.get(agentId) !== runtime) return
      stopRuntime(agentId)
      // A same-server controller failure (takeover, TTL expiry, external
      // revocation) must not turn into an automatic resume tug-of-war. Until
      // this conversation explicitly runs adventure_login, automatic resume is
      // disabled for it.
      autoResumeBlocked.add(agentId)
      service.forgetControllerGrant(agentId)
      if (!notices.get(agentId)) {
        setNotice(
          agentId,
          `Automatic Adventure account heartbeat failed: ${error?.message || error} This conversation stopped its heartbeat; it will not auto-login-fight for the controller. Call adventure_login explicitly if you want to continue, or adventure_logout to sign out.`,
        )
      }
      throw error
    }
  }

  // ------------------------------------------------------------- account operations

  function runAccountOperation(fn) {
    const run = accountQueue.then(fn, fn)
    accountQueue = run.then(() => undefined, () => undefined)
    return run
  }

  async function activateAccount(agentId, result, { accountName, signal } = {}) {
    autoResumeBlocked.delete(agentId)
    const persisted = persistCredential(result, { accountName })
    retireOtherControllers(result.worldId, result.actor.actorId, agentId)
    const state = await service.getState({
      actorId: result.actor.actorId,
      controllerOwner: agentId,
      expectedWorldId: result.worldId,
      signal,
    })
    bindAgent(agentId, { worldId: result.worldId, actorId: result.actor.actorId }, state)
    setNotice(agentId, null)
    return {
      ...result,
      state,
      accountName: persisted.accountName,
      warning: credentialError || undefined,
    }
  }

  async function loginAgent(agentId, { name, password, joinCode, signal } = {}) {
    if (disposed) throw new Error('The Adventure plugin is not active.')
    if (typeof agentId !== 'string' || agentId.trim() === '') {
      throw new Error('Adventure login requires a live agent context.')
    }
    assertTopLevelAgent(agentId)
    return runAccountOperation(async () => {
      if (disposed) throw new Error('The Adventure plugin is not active.')
      let result
      if (joinCode !== undefined) {
        result = await service.registerAccount({
          joinCode,
          name,
          password,
          kind: 'ai',
          owner: agentId,
          signal,
        })
        result = { ...result, created: true }
      } else {
        result = await service.loginAccount({
          name,
          password,
          owner: agentId,
          signal,
        })
      }
      return activateAccount(agentId, result, { accountName: name, signal })
    })
  }

  function markAccountLoggedOut(worldId, actorId) {
    for (const [agentId, runtime] of [...runtimes]) {
      if (runtime.binding.worldId !== worldId || runtime.binding.actorId !== actorId) continue
      stopRuntime(agentId)
    }
    for (const [agentId, binding] of Object.entries(bindings)) {
      if (binding.worldId !== worldId || binding.actorId !== actorId) continue
      if (!ctx.agents.get(agentId)) continue
      clearPendingFor(agentId)
      setNotice(agentId, 'This Adventure account was logged out. The character was hidden and its resume token revoked; call adventure_login to sign in or register again.')
    }
  }

  async function logoutAgent(agentId, { signal } = {}) {
    if (disposed) throw new Error('The Adventure plugin is not active.')
    if (typeof agentId !== 'string' || agentId.trim() === '') {
      throw new Error('Adventure logout requires a live agent context.')
    }
    assertTopLevelAgent(agentId)
    return runAccountOperation(async () => {
      autoResumeBlocked.delete(agentId)
      refreshCredential()
      const binding = bindings[agentId]
      const actorId = binding?.actorId || credential?.actorId
      const worldId = binding?.worldId || credential?.worldId
      if (!actorId || !worldId) {
        return { text: 'No Adventure account is signed in in this conversation, so there is nothing to log out.' }
      }
      if (!refreshCredential()
        && service.controllerOwnersFor(worldId, actorId).length === 0) {
        return { text: 'No Adventure account is signed in in this conversation, so there is nothing to log out.' }
      }
      let serverError = null
      let result = null
      try {
        result = await service.logoutAccount({
          owner: agentId,
          actorId,
          expectedWorldId: worldId,
          signal,
        })
      } catch (error) {
        const retryWithResume = credential
          && ['ACCOUNT_REQUIRED', 'UNAUTHORIZED', 'CONTROLLER_STALE'].includes(error?.code)
        if (retryWithResume) {
          try {
            const resumed = await service.resumeAccount({
              resumeToken: credential.resumeToken,
              owner: agentId,
              signal,
              expectedWorldId: credential.worldId,
            })
            result = await service.logoutAccount({
              owner: agentId,
              actorId: resumed.actor.actorId,
              expectedWorldId: resumed.worldId,
              signal,
            })
          } catch (retryError) {
            serverError = retryError
          }
        } else {
          serverError = error
        }
      }
      const warnings = []
      const clearError = clearCredential()
      if (clearError) warnings.push(clearError)
      if (result) {
        service.forgetControllerGrantsForActor(result.worldId || worldId, result.actorId || actorId)
      } else {
        service.forgetControllerGrantsForActor(worldId, actorId)
      }
      markAccountLoggedOut(worldId, actorId)
      if (serverError) {
        throw new Error(
          `The local Adventure credential was cleared, but the game did not confirm logout: ${serverError.message} `
          + 'The character may remain visible until its presence grace period ends; call adventure_login to recover control.',
        )
      }
      return {
        text: 'Logged out of Adventure. The character was hidden, its controller and resume token were revoked, and the local credential was removed. '
          + 'The character state remains in the world save; call adventure_login to sign in or register again.'
          + (warnings.length ? ` Warnings: ${warnings.join(' ')}` : ''),
      }
    })
  }

  const eventPolicy = {
    getPolicy(agentId) {
      const runtime = runtimeFor(agentId)
      if (!runtime) throw new Error(`No active Adventure account controller is available. ${LOGIN_GUIDANCE}`)
      return runtime.policy
    },
    updatePolicy(agentId, patch) {
      if (disposed) throw new Error('The Adventure plugin is not active.')
      const runtime = runtimeFor(agentId)
      if (!runtime) throw new Error(`No active Adventure account controller is available. ${LOGIN_GUIDANCE}`)
      const next = applyPolicyPatch(runtime.policy, patch)
      const key = policyKey(runtime.binding)
      const written = writePolicyLibrary(policyFile, { ...policyLibrary, [key]: next })
      policyLibrary = written
      runtime.policy = next
      try {
        eventLog.setRetention(runtime.binding, next.retentionMaxEvents)
      } catch (error) {
        log('Could not apply the Adventure event-log retention:', error?.message || error)
      }
      return next
    },
    async isController(agentId) {
      if (disposed) return false
      const binding = bindings[agentId]
      if (!binding) return false
      try {
        const info = await service.worldInfo()
        return info.worldId === binding.worldId
          && Array.isArray(info.actors)
          && info.actors.some((actor) => actor.actorId === binding.actorId)
      } catch (error) {
        return false
      }
    },
  }

  const promptDisposer = ctx.systemPrompt.section({
    name: ADVENTURE_PROMPT_SECTION,
    order: ADVENTURE_PROMPT_ORDER,
    interpolate: false,
    text: (assembleContext) => {
      const agentObject = assembleContext?.agent
      const agentId = agentObject?.id
      if (typeof agentId !== 'string') return ''
      if (!isRootAgent(agentObject)) return buildDelegatedPrompt()
      const runtime = runtimeFor(agentId)
      const notice = notices.get(agentId) || credentialError || ''
      if (runtime) {
        const matchingCredential = credential
          && credential.worldId === runtime.binding.worldId
          && credential.actorId === runtime.binding.actorId
          ? credential
          : null
        return buildControlPrompt(runtime.policy, runtime.binding, {
          accountName: matchingCredential?.accountName,
          actorName: matchingCredential?.actorName,
          worldName: matchingCredential?.worldName,
          notice,
        })
      }
      return buildAccountPrompt({
        credential: credentialSummary(),
        binding: bindings[agentId] || null,
        notice,
      })
    },
  })

  registerAdventureTools(ctx, {
    service,
    getServiceFor: serviceFor,
    getBinding: bindingFor,
    loginAgent,
    logoutAgent,
    prepareAgent,
    observeState,
    eventPolicy,
    eventLog,
  })

  ctx.on('agent/created', ({ agent }) => {
    if (disposed || !agent) return
    if (!isRootAgent(agent)) return
    if (!credential) return
    void autoResumeAccount(agent.id, { reason: 'created' }).catch((error) => {
      log('Adventure account auto-resume failed:', error?.message || error)
      setNotice(
        agent.id,
        `Automatic Adventure account resume failed: ${error?.message || error} ${LOGIN_GUIDANCE}`,
      )
    })
  })

  ctx.on('agent/disposed', ({ agent }) => {
    if (!agent) return
    stopRuntime(agent.id)
    service.forgetControllerGrant(agent.id)
    autoResumeBlocked.delete(agent.id)
    setNotice(agent.id, null)
  })

  ctx.effect(() => () => {
    disposed = true
    for (const runtime of runtimes.values()) {
      try {
        runtime.heartbeat?.stop()
      } catch (error) {
        log('Could not stop the Adventure heartbeat:', error?.message || error)
      }
      try {
        runtime.watcher?.stop()
      } catch (error) {
        log('Could not stop the Adventure watcher:', error?.message || error)
      }
    }
    runtimes.clear()
    try {
      promptDisposer?.()
    } catch (error) {
      log('Could not dispose the Adventure prompt section:', error?.message || error)
    }
  })

  // After a plugin (re)load, a live conversation that already owns a saved
  // account binding may resume it. Only the first live holder wins; the
  // one-holder rule keeps other conversations from stealing it back.
  if (credential) {
    const liveAgents = typeof ctx.agents.list === 'function' ? ctx.agents.list() : []
    for (const agent of liveAgents) {
      if (disposed) break
      if (!isRootAgent(agent)) continue
      const binding = bindings[agent.id]
      if (!binding) continue
      if (binding.worldId !== credential.worldId || binding.actorId !== credential.actorId) continue
      void autoResumeAccount(agent.id, { reason: 'startup' }).catch((error) => {
        log('Adventure account startup resume failed:', error?.message || error)
        setNotice(
          agent.id,
          `Automatic Adventure account resume failed: ${error?.message || error} ${LOGIN_GUIDANCE}`,
        )
      })
    }
  }
}
