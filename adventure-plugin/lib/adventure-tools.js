import { describePolicy, EVENT_TYPES, MAX_COOLDOWN_MS } from './adventure-policy.js'
import { formatMoveResult, formatState } from './adventure-format.js'

const DEFAULT_AI_NAME = 'DeepSeek'
const MAX_NAME_LENGTH = 24
const MAX_ACTOR_ID_LENGTH = 128
const MAX_SPEECH_LENGTH = 160
const MAX_MOVE_STEPS = 30

const TEXT_OUTPUT_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['text'],
  properties: {
    text: { type: 'string' },
  },
}

const TEXT_OUTPUT = {
  schema: TEXT_OUTPUT_SCHEMA,
  render: (_args, value) => [{
    type: 'text',
    text: value && typeof value.text === 'string' ? value.text : JSON.stringify(value),
  }],
}

export const ADVENTURE_TOOL_NAMES = Object.freeze([
  'adventure_join',
  'adventure_get_state',
  'adventure_move',
  'adventure_say',
  'adventure_event_policy',
])

function ruleSchema() {
  return {
    type: 'object',
    properties: {
      level: { type: 'integer', minimum: 0, maximum: 3, description: '0=silent, 1=low, 2=normal, 3=high.' },
      action: {
        type: 'string',
        enum: ['default', 'notify', 'ignore', 'say', 'follow'],
        description: '"default" uses the level threshold; "notify" always wakes you; "ignore" suppresses the event; "say" speaks fixed text; "follow" chases the actor involved in the event (or the nearest other actor for terrain). Fixed actions run without waking you.',
      },
      text: { type: 'string', minLength: 1, maxLength: 160, description: 'Fixed speech for action "say".' },
      cooldownMs: { type: 'integer', minimum: 0, maximum: MAX_COOLDOWN_MS, description: 'Suppress repeated handling of this event type for this many milliseconds.' },
    },
    additionalProperties: false,
  }
}

const EVENT_POLICY_SCHEMA = {
  type: 'object',
  properties: Object.fromEntries(EVENT_TYPES.map((type) => [type, ruleSchema()])),
  additionalProperties: false,
}

function argObject(args) {
  return args && typeof args === 'object' && !Array.isArray(args) ? args : {}
}

function optionalNameArg(args, key = 'name') {
  const value = argObject(args)[key]
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'string') throw new Error(`${key} must be a string.`)
  const trimmed = value.trim()
  if (trimmed === '') return undefined
  if ([...trimmed].length > MAX_NAME_LENGTH) {
    throw new Error(`${key} must be at most ${MAX_NAME_LENGTH} characters.`)
  }
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new Error(`${key} must not contain control characters.`)
  }
  return trimmed
}

function optionalActorIdArg(args, key) {
  const value = argObject(args)[key]
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'string') throw new Error(`${key} must be a string.`)
  const trimmed = value.trim()
  if (trimmed === '') return undefined
  if ([...trimmed].length > MAX_ACTOR_ID_LENGTH) {
    throw new Error(`${key} must be at most ${MAX_ACTOR_ID_LENGTH} characters.`)
  }
  return trimmed
}

function integerArg(args, key, min, max) {
  const value = argObject(args)[key]
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${key} must be an integer.`)
  }
  if (value < min || value > max) {
    throw new Error(`${key} must be between ${min} and ${max}.`)
  }
  return value
}

function moveArgs(args) {
  const dx = integerArg(args, 'dx', -1, 1)
  const dy = integerArg(args, 'dy', -1, 1)
  if (dx === 0 && dy === 0) throw new Error('dx and dy cannot both be zero.')
  const rawSteps = argObject(args).steps
  const steps = rawSteps === undefined || rawSteps === null
    ? 1
    : integerArg(args, 'steps', 1, MAX_MOVE_STEPS)
  return { dx, dy, steps }
}

function speechArg(args) {
  const value = argObject(args).message
  if (typeof value !== 'string') throw new Error('message must be a string.')
  const trimmed = value.trim()
  if (trimmed === '') throw new Error('message must not be empty.')
  if ([...trimmed].length > MAX_SPEECH_LENGTH) {
    throw new Error(`message must be at most ${MAX_SPEECH_LENGTH} characters.`)
  }
  return trimmed
}

function agentIdOf(exec) {
  const id = exec?.agent?.id
  return typeof id === 'string' && id.trim() !== '' ? id : undefined
}

function requireAgent(exec) {
  const agentId = agentIdOf(exec)
  if (!agentId) throw new Error('This tool requires a live agent context.')
  return agentId
}

function requireBinding(agentId, getBinding) {
  if (typeof getBinding !== 'function') {
    throw new Error('Adventure actor binding is not available in this plugin.')
  }
  const binding = getBinding(agentId)
  if (!binding || typeof binding.worldId !== 'string' || typeof binding.actorId !== 'string') {
    throw new Error('You are not bound to an actor in the running world. Call adventure_join first.')
  }
  return binding
}

function observeIfPossible(agentId, state, observeState) {
  if (agentId && typeof observeState === 'function') observeState(agentId, state)
}

/**
 * Build the Adventure actor tools against a shared AdventureService.
 *
 * @param {object} deps
 * @param {object} deps.service shared world/controller service
 * @param {(agentId: string) => object} deps.getServiceFor actor-bound service
 * @param {(agentId: string) => ({worldId: string, actorId: string} | null)} deps.getBinding
 * @param {(agentId: string, input: {name?: string, nearActorId?: string, signal?: AbortSignal}) => Promise<{created: boolean, state: object}>} deps.joinAgent
 * @param {(agentId: string, state: object) => void} [deps.observeState]
 * @param {{ getPolicy: (agentId: string) => object | Promise<object>, updatePolicy: (agentId: string, patch: object) => object | Promise<object>, isController?: (agentId: string) => boolean | Promise<boolean> }} [deps.eventPolicy]
 * @returns {object[]}
 */
export function defineAdventureTools({
  service,
  getServiceFor,
  getBinding,
  joinAgent,
  observeState,
  eventPolicy,
}) {
  void service
  const tools = []

  tools.push({
    name: 'adventure_join',
    description: 'Create or reclaim YOUR OWN AI actor in the currently running Adventure world. If this agent already has an actor in that world, it is reused; joining a different world creates a different AI actor. Optional name is used when creating a new actor. Optional nearActorId chooses which existing actor to spawn beside. Multiple human and AI actors can share the world. Returns your position and a local map that lists all other actors. After joining, changes within 2 tiles of your actor can wake you with an automatic event; this is not a human message.',
    parameters: {
      type: 'object',
      properties: {
        name: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_NAME_LENGTH,
          description: 'Display name for your actor when creating it; at most 24 characters. An existing actor keeps its name unless joined with a new name.',
        },
        nearActorId: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_ACTOR_ID_LENGTH,
          description: 'Optional actorId to spawn near when creating a new actor. Defaults to the first actor in the world.',
        },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      if (typeof joinAgent !== 'function') {
        throw new Error('Adventure join is not available in this plugin.')
      }
      const agentId = requireAgent(exec)
      const name = optionalNameArg(args)
      const nearActorId = optionalActorIdArg(args, 'nearActorId')
      const result = await joinAgent(agentId, {
        ...(name === undefined ? {} : { name }),
        ...(nearActorId === undefined ? {} : { nearActorId }),
        signal: exec?.signal,
      })
      if (!result.state || typeof result.state.worldId !== 'string' || result.state.worldId === '') {
        throw new Error('The game did not provide a worldId.')
      }
      const actorName = result.state.self?.name || result.actor?.name || name || DEFAULT_AI_NAME
      const firstLine = result.created
        ? `Joined the game as ${actorName}.`
        : `Already in the game as ${actorName}.`
      return { text: `${firstLine}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_get_state',
    description: 'Read your actor and all other actors in the current Adventure world: positions, distances, and a local map. Call adventure_join first if you are not bound. The map marks A for you, H for another human, C for another AI, . for walkable ground and # for blocked ground. Reading can generate and save missing nearby chunks.',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(_args, exec) {
      const agentId = requireAgent(exec)
      requireBinding(agentId, getBinding)
      const bound = getServiceFor(agentId)
      const state = await bound.getState({ signal: exec?.signal })
      observeIfPossible(agentId, state, observeState)
      return { text: formatState(state) }
    },
  })

  tools.push({
    name: 'adventure_move',
    description: 'Move your controlled AI actor on the world grid. dx is -1 west, 0, or +1 east; dy is -1 north, 0, or +1 south. steps repeats the same direction and stops early if terrain or any other actor occupies the next cell. You cannot land on another actor. You must be bound with adventure_join; movement is rejected if the running world is not your bound world. Use adventure_get_state if you need to see where other actors are.',
    parameters: {
      type: 'object',
      properties: {
        dx: { type: 'integer', minimum: -1, maximum: 1, description: 'East/west movement: -1 = west, 0 = none, +1 = east.' },
        dy: { type: 'integer', minimum: -1, maximum: 1, description: 'North/south movement: -1 = north, 0 = none, +1 = south.' },
        steps: { type: 'integer', minimum: 1, maximum: MAX_MOVE_STEPS, description: 'Number of cells to try, default 1. Stops early if blocked.' },
      },
      required: ['dx', 'dy'],
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const { dx, dy, steps } = moveArgs(args)
      const agentId = requireAgent(exec)
      requireBinding(agentId, getBinding)
      const bound = getServiceFor(agentId)
      const result = await bound.move({
        dx,
        dy,
        steps,
        signal: exec?.signal,
      })
      observeIfPossible(agentId, result.state, observeState)
      return { text: `${formatMoveResult(result.result, dx, dy)}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_say',
    description: 'Make your controlled AI actor speak a short line in the game window. All other actors can see the speech bubble for about 8 seconds. Use this for in-world dialogue; your normal reply is separate. You must be bound with adventure_join; speech is rejected if the running world is not your bound world.',
    parameters: {
      type: 'object',
      properties: {
        message: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_SPEECH_LENGTH,
          description: 'What your actor says, at most 160 characters.',
        },
      },
      required: ['message'],
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const message = speechArg(args)
      const agentId = requireAgent(exec)
      requireBinding(agentId, getBinding)
      const bound = getServiceFor(agentId)
      const result = await bound.say({
        text: message,
        signal: exec?.signal,
      })
      return { text: `Your actor spoke in the game window: "${result.text}"` }
    },
  })

  tools.push({
    name: 'adventure_event_policy',
    description: 'Read or change this agent\'s actor-specific Adventure event policy. Event types are actor_entered, actor_left, actor_moved, and terrain_changed. Levels are 0=silent, 1=low, 2=normal, 3=high. wakeAt is the threshold for rules without a fixed action. A rule can set level and one action: default (use wakeAt), notify (always wake you), ignore, say (speak fixed text), or follow (chase the actor involved in the event, or the nearest other actor for terrain). Fixed actions run inside the plugin without waking you. Call with no arguments to read. Rule fields are partial updates: omitted fields keep their current values; action "default" removes a fixed handler. Use action "follow" for standing follow requests and set cooldownMs for say rules to avoid spam. Requires being bound to the running world (use adventure_join first).',
    parameters: {
      type: 'object',
      properties: {
        wakeAt: { type: 'integer', minimum: 0, maximum: 3, description: 'Notify rules without an explicit action when their level is at least this value. Default 2.' },
        rules: EVENT_POLICY_SCHEMA,
        reset: { type: 'boolean', description: 'Start from the built-in policy before applying the other fields.' },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      if (!eventPolicy
        || typeof eventPolicy.getPolicy !== 'function'
        || typeof eventPolicy.updatePolicy !== 'function') {
        throw new Error('Event policy is not available in this game adapter.')
      }
      const agentId = requireAgent(exec)
      requireBinding(agentId, getBinding)
      if (typeof eventPolicy.isController === 'function'
        && !(await eventPolicy.isController(agentId))) {
        throw new Error('Your actor is not in the running world. Call adventure_join to bind the current world.')
      }
      const input = argObject(args)
      for (const key of Object.keys(input)) {
        if (!['wakeAt', 'rules', 'reset'].includes(key)) throw new Error(`unknown parameter "${key}".`)
      }
      if (input.reset !== undefined && typeof input.reset !== 'boolean') {
        throw new Error('reset must be a boolean.')
      }
      const hasUpdate = input.reset === true || input.wakeAt !== undefined || input.rules !== undefined
      if (!hasUpdate) {
        const policy = await eventPolicy.getPolicy(agentId)
        return { text: `Adventure event policy:\n\n${describePolicy(policy)}` }
      }
      if (input.rules !== undefined) {
        const rules = input.rules
        if (!rules || typeof rules !== 'object' || Array.isArray(rules)) {
          throw new Error('rules must be an object.')
        }
      }
      const patch = {}
      if (input.wakeAt !== undefined) patch.wakeAt = input.wakeAt
      if (input.rules !== undefined) patch.rules = input.rules
      if (input.reset === true) patch.reset = true
      const policy = await eventPolicy.updatePolicy(agentId, patch)
      return { text: `Updated the Adventure event policy.\n\n${describePolicy(policy)}` }
    },
  })

  return tools
}

/**
 * Register the Adventure AI tools with a DSH tools service.
 * @param {{ tools: { register(definition: object): unknown } }} ctx
 * @param {Parameters<typeof defineAdventureTools>[0]} deps
 */
export function registerAdventureTools(ctx, deps) {
  return defineAdventureTools(deps).map((definition) => ctx.tools.register(definition))
}
