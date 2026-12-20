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
])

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

/**
 * Build the Adventure companion tools against an AdventureService.
 *
 * @param {object} deps
 * @param {import('./game-service.js').AdventureService} deps.service
 * @param {(agentId: string, state: import('./game-service.js').AdventureState) => void} [deps.bindAgent]
 * @param {(agentId: string, state: import('./game-service.js').AdventureState) => void} [deps.observeState]
 * @returns {object[]}
 */
export function defineAdventureTools({ service, bindAgent, observeState }) {
  const tools = []

  tools.push({
    name: 'adventure_join',
    description: 'Join the running Adventure game as the AI companion. If your companion is not in the game yet, it appears beside the human; otherwise the existing companion is reused. Pass name when joining for the first time to choose the display name; passing a different name later renames the existing companion. The desktop game window must already be open. Returns your position, the human position, distance and direction, and a local map. After joining, changes within 2 tiles of your companion can wake you with an automatic event; this is not a human message.',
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
      const state = await service.getState({ signal: exec?.signal })
      observeIfPossible(agentIdOf(exec), state, observeState)
      return { text: formatState(state) }
    },
  })

  tools.push({
    name: 'adventure_move',
    description: 'Move your companion on the world grid. dx is -1 west, 0, or +1 east; dy is -1 north, 0, or +1 south. steps repeats the same direction and stops early if terrain blocks or the human occupies the next cell. You cannot land on the human tile. Use adventure_get_state if you need to see where the human is.',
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
      const result = await service.move({ dx, dy, steps, signal: exec?.signal })
      observeIfPossible(agentIdOf(exec), result.state, observeState)
      return { text: `${formatMoveResult(result.result, dx, dy)}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_say',
    description: 'Make your companion speak a short line in the game window. The human sees a speech bubble for about 8 seconds. Use this for in-world dialogue; your normal reply is separate. You must have joined the game first.',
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
      const result = await service.say({ text: message, signal: exec?.signal })
      return { text: `The companion spoke in the game window: "${result.text}"` }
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
