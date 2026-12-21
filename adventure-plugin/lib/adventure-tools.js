import { describePolicy, EVENT_TYPES, MAX_COOLDOWN_MS } from './adventure-policy.js'
import { formatMoveResult, formatState } from './adventure-format.js'

const DEFAULT_COMPANION_NAME = 'DeepSeek'
const MAX_NAME_LENGTH = 24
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
        description: '"default" uses the level threshold; "notify" always wakes you; "say" speaks fixed text; "follow" chases the human. Fixed actions run without waking you.',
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

function optionalNameArg(args) {
  const value = argObject(args).name
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'string') throw new Error('name must be a string.')
  const trimmed = value.trim()
  if (trimmed === '') return undefined
  if ([...trimmed].length > MAX_NAME_LENGTH) {
    throw new Error(`name must be at most ${MAX_NAME_LENGTH} characters.`)
  }
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new Error('name must not contain control characters.')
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

function bindIfPossible(agentId, state, bindAgent) {
  if (agentId && typeof bindAgent === 'function') bindAgent(agentId, state)
}

function observeIfPossible(agentId, state, observeState) {
  if (agentId && typeof observeState === 'function') observeState(agentId, state)
}

function boundWorldFor(agentId, getBoundWorldId) {
  if (!agentId || typeof getBoundWorldId !== 'function') return undefined
  const worldId = getBoundWorldId(agentId)
  return typeof worldId === 'string' && worldId.trim() !== '' ? worldId : null
}

function worldMismatchMessage(state, expectedWorldId) {
  const runningName = state?.worldName || state?.seed || 'the running world'
  const runningId = state?.worldId || 'unknown'
  return `Your companion is bound to world ${expectedWorldId}, but the running world is ${runningName} (${runningId}). Call adventure_join to bind the currently running world.`
}

function requireBinding(expectedWorldId) {
  if (expectedWorldId === null) {
    throw new Error('Your companion is not bound to a world. Call adventure_join before controlling or speaking.')
  }
}

function requireSameWorld(state, expectedWorldId) {
  if (typeof expectedWorldId !== 'string' || expectedWorldId === '') return
  if (!state || state.worldId !== expectedWorldId) {
    throw new Error(worldMismatchMessage(state, expectedWorldId))
  }
}

function worldOption(expectedWorldId) {
  return typeof expectedWorldId === 'string' && expectedWorldId !== ''
    ? { expectedWorldId }
    : {}
}

/**
 * Build the Adventure companion tools against an AdventureService.
 *
 * @param {object} deps
 * @param {import('./game-service.js').AdventureService} deps.service
 * @param {(agentId: string, state: import('./game-service.js').AdventureState) => void} [deps.bindAgent]
 * @param {(agentId: string, state: import('./game-service.js').AdventureState) => void} [deps.observeState]
 * @param {(agentId: string) => string | null} [deps.getBoundWorldId]
 * @param {{ getPolicy: () => object | Promise<object>, updatePolicy: (patch: object) => object | Promise<object>, isController?: (agentId: string) => boolean | Promise<boolean> }} [deps.eventPolicy]
 * @returns {object[]}
 */
export function defineAdventureTools({
  service,
  bindAgent,
  observeState,
  getBoundWorldId,
  eventPolicy,
}) {
  const tools = []

  tools.push({
    name: 'adventure_join',
    description: 'Join the currently running Adventure world as the AI companion and bind this agent to that world. If your companion is not in the game yet, it appears beside the human; otherwise the existing companion is reused. Pass name when joining for the first time to choose the display name; passing a different name later renames the existing companion. Call this again when a different world is running to switch your binding; other control tools are rejected for another world. The desktop game window must already be open. Returns your position, the human position, distance and direction, a local map, and the world name and worldId. After joining, changes within 2 tiles of your companion can wake you with an automatic event; this is not a human message.',
    parameters: {
      type: 'object',
      properties: {
        name: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_NAME_LENGTH,
          description: 'Display name for your companion. When omitted, a new companion is named "DeepSeek" and an existing companion keeps its name. Passing a different name later renames it. At most 24 characters.',
        },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const name = optionalNameArg(args)
      const result = await service.join({
        ...(name === undefined ? {} : { name }),
        signal: exec?.signal,
      })
      if (!result.state || typeof result.state.worldId !== 'string' || result.state.worldId.trim() === '') {
        throw new Error('The game did not provide a worldId. Update the game server before joining a companion.')
      }
      const companionName = result.state.companion?.name || name || DEFAULT_COMPANION_NAME
      const firstLine = result.created
        ? `Joined the game as ${companionName}.`
        : `Already in the game as ${companionName}.`
      bindIfPossible(agentIdOf(exec), result.state, bindAgent)
      return { text: `${firstLine}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_get_state',
    description: 'Read the current Adventure game state from your companion: both positions, distance and direction, and a local map. Call adventure_join first if you have not joined. The map marks A for you, H for the human, . for walkable ground and # for blocked ground. Reading can generate and save missing nearby chunks.',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(_args, exec) {
      const agentId = agentIdOf(exec)
      const expectedWorldId = boundWorldFor(agentId, getBoundWorldId)
      const state = await service.getState({
        signal: exec?.signal,
        ...worldOption(expectedWorldId),
      })
      requireSameWorld(state, expectedWorldId)
      observeIfPossible(agentId, state, observeState)
      return { text: formatState(state) }
    },
  })

  tools.push({
    name: 'adventure_move',
    description: 'Move your companion on the world grid. dx is -1 west, 0, or +1 east; dy is -1 north, 0, or +1 south. steps repeats the same direction and stops early if terrain blocks or the human occupies the next cell. You cannot land on the human tile. Call adventure_join first; movement is rejected if the running world is not the world you are bound to. Use adventure_get_state if you need to see where the human is.',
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
      const agentId = agentIdOf(exec)
      const expectedWorldId = boundWorldFor(agentId, getBoundWorldId)
      requireBinding(expectedWorldId)
      const result = await service.move({
        dx,
        dy,
        steps,
        signal: exec?.signal,
        ...worldOption(expectedWorldId),
      })
      requireSameWorld(result.state, expectedWorldId)
      observeIfPossible(agentId, result.state, observeState)
      return { text: `${formatMoveResult(result.result, dx, dy)}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_say',
    description: 'Make your companion speak a short line in the game window. The human sees a speech bubble for about 8 seconds. Use this for in-world dialogue; your normal reply is separate. You must call adventure_join first; speech is rejected if the running world is not the world you are bound to.',
    parameters: {
      type: 'object',
      properties: {
        message: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_SPEECH_LENGTH,
          description: 'What the companion says, at most 160 characters.',
        },
      },
      required: ['message'],
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const message = speechArg(args)
      const agentId = agentIdOf(exec)
      const expectedWorldId = boundWorldFor(agentId, getBoundWorldId)
      requireBinding(expectedWorldId)
      const result = await service.say({
        text: message,
        signal: exec?.signal,
        ...worldOption(expectedWorldId),
      })
      return { text: `The companion spoke in the game window: "${result.text}"` }
    },
  })

  tools.push({
    name: 'adventure_event_policy',
    description: 'Read or change the companion-wide Adventure event policy. Event types are human_entered, human_left, human_moved, and terrain_changed. Levels are 0=silent, 1=low, 2=normal, 3=high. wakeAt is the threshold for rules without a fixed action. A rule can set level and one action: default (use wakeAt), notify (always wake you), ignore, say (speak fixed text), or follow (move toward the human until adjacent). Fixed actions run inside the plugin without waking you. Call with no arguments to read. Rule fields are partial updates: omitted fields keep their current values; action "default" removes a fixed handler. Use action "follow" for standing follow requests and set cooldownMs for say rules to avoid spam. Requires being the bound controller agent (use adventure_join first).',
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
      const agentId = agentIdOf(exec)
      if (!agentId) throw new Error('This tool requires a live agent context.')
      if (typeof eventPolicy.isController === 'function'
        && !(await eventPolicy.isController(agentId))) {
        throw new Error('Only the agent currently bound to the running world\'s companion can read or change its event policy. Call adventure_join first.')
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
        const policy = await eventPolicy.getPolicy()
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
      const policy = await eventPolicy.updatePolicy(patch)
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
