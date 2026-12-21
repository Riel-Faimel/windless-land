import { randomUUID } from 'node:crypto'
import { dirname, join, resolve } from 'node:path'
import { homedir } from 'node:os'
import { fileURLToPath } from 'node:url'
import { readBindings, writeBindings } from './lib/adventure-binding-store.js'
import { AdventureEventDispatcher } from './lib/adventure-event-dispatcher.js'
import { AdventureEventLogStore } from './lib/adventure-event-log.js'
import { formatEventNotifications } from './lib/adventure-events.js'
import { AdventureHttpService, bindAdventureService } from './lib/adventure-http-service.js'
import { applyPolicyPatch, defaultPolicy } from './lib/adventure-policy.js'
import { readPolicyLibrary, writePolicyLibrary } from './lib/adventure-policy-store.js'
import {
  ADVENTURE_PROMPT_ORDER,
  ADVENTURE_PROMPT_SECTION,
  buildControlPrompt,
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
const EVENT_LOG_DIR = process.env.YAM_ADVENTURE_EVENT_LOG_DIR
  ? resolve(process.env.YAM_ADVENTURE_EVENT_LOG_DIR)
  : join(PLUGIN_DIR, 'data', 'event-log')
const NOTIFICATION_SOURCE = 'yam-adventure'

const log = (...args) => console.error('[yam-adventure]', ...args)

function readBindingsSafe() {
  try {
    return readBindings(BINDING_FILE)
  } catch (error) {
    log('Could not read the Adventure binding state:', error?.message || error)
    return {}
  }
}

function readPolicyLibrarySafe() {
  try {
    return readPolicyLibrary(POLICY_FILE)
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

export function apply(ctx) {
  const service = assertAdventureService(new AdventureHttpService({
    sessionFile: DEFAULT_SESSION_FILE,
    fallbackSessionFiles: FALLBACK_SESSION_FILES,
  }))
  let bindings = readBindingsSafe()
  let policyLibrary = readPolicyLibrarySafe()
  const eventLog = new AdventureEventLogStore({
    directory: EVENT_LOG_DIR,
    log: (...args) => log(...args),
  })
  const runtimes = new Map()
  let disposed = false

  function bindingFor(agentId) {
    const binding = bindings[agentId]
    return binding ? { ...binding } : null
  }

  function stopRuntime(agentId) {
    const runtime = runtimes.get(agentId)
    if (runtime?.watcher) runtime.watcher.stop()
    runtimes.delete(agentId)
  }

  function runtimeFor(agentId) {
    const binding = bindings[agentId]
    if (!binding) return null
    const existing = runtimes.get(agentId)
    if (existing
      && existing.binding.worldId === binding.worldId
      && existing.binding.actorId === binding.actorId) {
      return existing
    }
    if (existing) stopRuntime(agentId)

    const boundService = bindAdventureService(service, binding)
    const policy = policyLibrary[policyKey(binding)] || defaultPolicy()
    try {
      eventLog.setRetention(binding, policy.retentionMaxEvents)
    } catch (error) {
      log('Could not apply the Adventure event-log retention:', error?.message || error)
    }
    const runtime = { agentId, binding: { ...binding }, policy, boundService, watcher: null, dispatcher: null }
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
    log(
      `The running world changed to ${state?.worldName || state?.seed || 'an unknown world'} `
      + `(${state?.worldId || 'no worldId'}); the bound agent ${agentId} must adventure_join to switch.`,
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
      ctx.agents.withoutInitiator(() => runtime.watcher.setAgent(
        agentId,
        runtime.binding.actorId,
        initialState,
        runtime.binding.worldId,
      ))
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
      writeBindings(BINDING_FILE, bindings)
    } catch (error) {
      log('Could not save the Adventure binding state:', error?.message || error)
    }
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
      throw new Error('You are not bound to an Adventure actor. Call adventure_join first.')
    }
    return runtime.boundService
  }

  async function joinAgent(agentId, { name, nearActorId, signal } = {}) {
    if (typeof agentId !== 'string' || agentId.trim() === '') {
      throw new Error('Adventure join requires a live agent context.')
    }
    const info = await service.worldInfo({ signal })
    const worldId = info?.worldId
    if (typeof worldId !== 'string' || worldId === '') {
      throw new Error('The game did not provide a worldId.')
    }
    const previous = bindings[agentId]
    let actor = null
    let created = false
    if (previous && previous.worldId === worldId) {
      try {
        const claim = await service.claimActor({
          actorId: previous.actorId,
          kind: 'ai',
          ...(name === undefined ? {} : { name }),
          rename: name !== undefined,
          force: true,
          expectedWorldId: worldId,
          ...(signal ? { signal } : {}),
        })
        actor = claim.actor
      } catch (error) {
        if (error?.code !== 'ACTOR_NOT_FOUND' && error?.code !== 'ACTOR_KIND_MISMATCH') {
          throw error
        }
      }
    }
    if (!actor) {
      const claim = await service.joinNew({
        kind: 'ai',
        ...(name === undefined ? {} : { name }),
        ...(nearActorId === undefined ? {} : { spawnNearActorId: nearActorId }),
        ...(signal ? { signal } : {}),
      })
      actor = claim.actor
      created = true
    }
    const state = await service.getState({
      actorId: actor.actorId,
      expectedWorldId: worldId,
      ...(signal ? { signal } : {}),
    })
    bindAgent(agentId, { worldId, actorId: actor.actorId }, state)
    return { created, actor, state }
  }

  function ensureWatcherForAgent(agentId, initialState = null) {
    const runtime = runtimeFor(agentId)
    if (!runtime) return
    const agent = ctx.agents.get(agentId)
    if (!agent) return
    startWatcher(agentId, initialState)
  }

  const eventPolicy = {
    getPolicy(agentId) {
      const runtime = runtimeFor(agentId)
      if (!runtime) throw new Error('You are not bound to an Adventure actor. Call adventure_join first.')
      return runtime.policy
    },
    updatePolicy(agentId, patch) {
      if (disposed) throw new Error('The Adventure plugin is not active.')
      const runtime = runtimeFor(agentId)
      if (!runtime) throw new Error('You are not bound to an Adventure actor. Call adventure_join first.')
      const next = applyPolicyPatch(runtime.policy, patch)
      const key = policyKey(runtime.binding)
      const written = writePolicyLibrary(POLICY_FILE, { ...policyLibrary, [key]: next })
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
      const agentId = assembleContext?.agent?.id
      if (typeof agentId !== 'string') return ''
      const runtime = runtimeFor(agentId)
      if (!runtime) return ''
      return buildControlPrompt(runtime.policy, runtime.binding)
    },
  })

  registerAdventureTools(ctx, {
    service,
    getServiceFor: serviceFor,
    getBinding: bindingFor,
    joinAgent,
    observeState,
    eventPolicy,
    eventLog,
  })

  ctx.on('agent/created', ({ agent }) => {
    if (disposed || !agent) return
    if (bindings[agent.id]) ensureWatcherForAgent(agent.id)
  })

  ctx.on('agent/disposed', ({ agent }) => {
    if (!agent) return
    const runtime = runtimes.get(agent.id)
    if (runtime?.watcher) runtime.watcher.stop()
  })

  ctx.effect(() => () => {
    disposed = true
    for (const runtime of runtimes.values()) {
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

  // Resume watchers for agents that are already live in this DSH process.
  for (const agentId of Object.keys(bindings)) {
    if (ctx.agents.get(agentId)) ensureWatcherForAgent(agentId)
  }
}
