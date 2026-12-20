import { randomUUID } from 'node:crypto'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readBinding, writeBinding } from './lib/adventure-binding-store.js'
import { AdventureEventDispatcher } from './lib/adventure-event-dispatcher.js'
import { formatEventNotifications } from './lib/adventure-events.js'
import { AdventureHttpService } from './lib/adventure-http-service.js'
import { applyPolicyPatch, defaultPolicy } from './lib/adventure-policy.js'
import { readPolicy, writePolicy } from './lib/adventure-policy-store.js'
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
const DEFAULT_SESSION_FILE = resolve(PLUGIN_DIR, '..', 'saves', 'session.json')
const BINDING_FILE = join(PLUGIN_DIR, 'data', 'binding.json')
const POLICY_FILE = join(PLUGIN_DIR, 'data', 'event-policy.json')
const NOTIFICATION_SOURCE = 'yam-adventure'

const log = (...args) => console.error('[yam-adventure]', ...args)

function readBindingSafe() {
  try {
    return readBinding(BINDING_FILE)
  } catch (error) {
    log('Could not read the Adventure binding state:', error?.message || error)
    return null
  }
}

function clearPendingNotifications(agent) {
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
  }))
  let binding = readBindingSafe()
  let policy = defaultPolicy()
  try {
    const stored = readPolicy(POLICY_FILE)
    if (stored) policy = stored
  } catch (error) {
    log('Could not read the Adventure event policy; using defaults:', error?.message || error)
  }
  let disposed = false

  const dispatcher = new AdventureEventDispatcher({
    service,
    getPolicy: () => policy,
    notify: (agentId, notifications, state) => notifyAgent(agentId, notifications, state),
    log: (...args) => log(...args),
  })

  const watcher = new AdventureNeighborhoodWatcher({
    service,
    onEvent: (agentId, event, state, signal) => dispatcher.handle(agentId, event, state, signal),
    log: (...args) => log(...args),
  })

  function notifyAgent(agentId, notifications, state) {
    if (disposed || !binding || binding.agentId !== agentId) return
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

  function bindAgent(agentId, state) {
    if (disposed || typeof agentId !== 'string' || agentId.trim() === '') return
    if (binding && binding.agentId !== agentId) {
      clearPendingNotifications(ctx.agents.get(binding.agentId))
    }
    binding = { agentId }
    try {
      writeBinding(BINDING_FILE, binding)
    } catch (error) {
      log('Could not save the Adventure binding state:', error?.message || error)
    }
    const agent = ctx.agents.get(agentId)
    if (agent) clearPendingNotifications(agent)
    try {
      ctx.agents.withoutInitiator(() => watcher.setAgent(agentId, state))
    } catch (error) {
      log('Could not start the Adventure watcher:', error?.message || error)
    }
  }

  function observeState(agentId, state) {
    if (disposed || !binding || binding.agentId !== agentId) return
    const agent = ctx.agents.get(agentId)
    if (agent) clearPendingNotifications(agent)
    try {
      watcher.observe(agentId, state)
    } catch (error) {
      log('Could not refresh the Adventure watcher state:', error?.message || error)
    }
  }

  function resumeIfLive() {
    if (disposed || !binding) return
    const agent = ctx.agents.get(binding.agentId)
    if (!agent) return
    clearPendingNotifications(agent)
    try {
      ctx.agents.withoutInitiator(() => watcher.setAgent(binding.agentId))
    } catch (error) {
      log('Could not resume the Adventure watcher:', error?.message || error)
    }
  }

  const eventPolicy = {
    getPolicy: () => policy,
    updatePolicy(patch) {
      if (disposed) throw new Error('The Adventure plugin is not active.')
      const next = applyPolicyPatch(policy, patch)
      policy = writePolicy(POLICY_FILE, next)
      return policy
    },
    isController: (agentId) => Boolean(binding && binding.agentId === agentId),
  }

  const promptDisposer = ctx.systemPrompt.section({
    name: ADVENTURE_PROMPT_SECTION,
    order: ADVENTURE_PROMPT_ORDER,
    interpolate: false,
    text: (assembleContext) => {
      if (!binding || assembleContext?.agent?.id !== binding.agentId) return ''
      return buildControlPrompt(policy)
    },
  })

  registerAdventureTools(ctx, {
    service,
    bindAgent,
    observeState,
    eventPolicy,
  })

  ctx.on('agent/created', ({ agent }) => {
    if (disposed || !binding || !agent || agent.id !== binding.agentId) return
    clearPendingNotifications(agent)
    try {
      ctx.agents.withoutInitiator(() => watcher.setAgent(agent.id))
    } catch (error) {
      log('Could not resume the Adventure watcher:', error?.message || error)
    }
  })

  ctx.on('agent/disposed', ({ agent }) => {
    if (!binding || !agent || agent.id !== binding.agentId) return
    watcher.stop()
  })

  ctx.effect(() => () => {
    disposed = true
    watcher.stop()
    try {
      promptDisposer?.()
    } catch (error) {
      log('Could not dispose the Adventure prompt section:', error?.message || error)
    }
  })

  resumeIfLive()
}
