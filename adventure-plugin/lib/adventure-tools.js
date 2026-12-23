import {
  describePolicy,
  EVENT_TYPES,
  LEVEL_NAMES,
  MAX_ATTENTION_RULES,
  MAX_COOLDOWN_MS,
  MAX_SCRIPT_ACTIONS,
  MAX_RETENTION_MAX_EVENTS,
  MIN_RETENTION_MAX_EVENTS,
  TERRAIN_CHANGE_MODES,
} from './adventure-policy.js'
import { formatEventLogRecord } from './adventure-event-log.js'
import {
  describeBody,
  formatInteractResult,
  formatInventory,
  formatMoveResult,
  formatRestResult,
  formatSleepResult,
  formatState,
  formatUseItemResult,
  INVENTORY_SLOTS,
  MAP_CELL_PRIORITY,
  MAP_LEGEND,
} from './adventure-format.js'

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
  'adventure_login',
  'adventure_logout',
  'adventure_get_state',
  'adventure_move',
  'adventure_say',
  'adventure_interact',
  'adventure_use_item',
  'adventure_rest',
  'adventure_sleep',
  'adventure_inventory',
  'adventure_events',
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

function attentionWhenSchema() {
  return {
    type: 'object',
    properties: {
      types: {
        type: 'array',
        minItems: 1,
        maxItems: EVENT_TYPES.length,
        items: { type: 'string', enum: [...EVENT_TYPES] },
        description: 'Match these event types.',
      },
      actorIds: {
        type: 'array',
        minItems: 1,
        maxItems: 32,
        items: { type: 'string' },
        description: 'Match these actorIds (actor events only).',
      },
      actorKinds: {
        type: 'array',
        minItems: 1,
        maxItems: 16,
        items: { type: 'string' },
        description: 'Match the event actor kind (for example human or ai).',
      },
      terrainChange: {
        type: 'string',
        enum: [...TERRAIN_CHANGE_MODES],
        description: '"appearance" matches terrain changes where no cell changed walkability; "walkability" requires at least one cell to change walkability.',
      },
    },
    additionalProperties: false,
  }
}

function scriptActionSchema() {
  return {
    oneOf: [
      {
        type: 'string',
        enum: ['ignore', 'follow', 'interact'],
        description: 'Declarative script action without arguments.',
      },
      {
        type: 'object',
        properties: {
          type: { type: 'string', enum: ['ignore', 'say', 'follow', 'interact'] },
          text: { type: 'string', minLength: 1, maxLength: 160, description: 'Required when type is "say".' },
        },
        required: ['type'],
        additionalProperties: false,
      },
    ],
  }
}

function attentionRuleSchema() {
  return {
    type: 'object',
    properties: {
      id: { type: 'string', minLength: 1, maxLength: 64, description: 'Optional readable rule id.' },
      when: attentionWhenSchema(),
      level: {
        type: 'integer',
        minimum: 0,
        maximum: 4,
        description: '0=silent, 1=low, 2=normal, 3=high, 4=special (always notified, marked [special] and prioritized first).',
      },
      script: {
        type: 'array',
        maxItems: MAX_SCRIPT_ACTIONS,
        items: scriptActionSchema(),
        description: 'Up to 4 declarative actions run in order only when this rule matches and level < wakeAt and level is not 4.',
      },
      cooldownMs: {
        type: 'integer',
        minimum: 0,
        maximum: MAX_COOLDOWN_MS,
        description: 'Cooldown for this attention rule (applies to both notification and script).',
      },
    },
    required: ['when', 'level'],
    additionalProperties: false,
  }
}

const ATTENTION_RULES_SCHEMA = {
  type: 'array',
  maxItems: MAX_ATTENTION_RULES,
  items: attentionRuleSchema(),
  description: 'Ordered attention rules; replace the whole list ([] clears custom rules). The first matching rule wins; no match falls back to the legacy per-type rules.',
}

function optionalIntegerArg(input, key, min, max) {
  const value = input[key]
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${key} must be an integer.`)
  }
  if (value < min || value > max) {
    throw new Error(`${key} must be between ${min} and ${max}.`)
  }
  return value
}

const EVENT_QUERY_KEYS = [
  'limit', 'beforeId', 'afterId', 'type', 'minLevel', 'maxLevel',
  'includeDuplicates', 'eventId', 'setLevel',
]

function eventsToolArgs(args) {
  const input = argObject(args)
  for (const key of Object.keys(input)) {
    if (!EVENT_QUERY_KEYS.includes(key)) throw new Error(`unknown parameter "${key}".`)
  }
  const eventId = optionalIntegerArg(input, 'eventId', 1, Number.MAX_SAFE_INTEGER)
  const setLevel = optionalIntegerArg(input, 'setLevel', 0, 4)
  if (setLevel !== undefined && eventId === undefined) {
    throw new Error('setLevel requires eventId.')
  }
  if (eventId !== undefined) {
    const extras = Object.keys(input).filter(
      (key) => key !== 'eventId' && key !== 'setLevel' && input[key] !== undefined,
    )
    if (extras.length > 0) {
      throw new Error(`eventId cannot be combined with query filters: ${extras.join(', ')}.`)
    }
    return { eventId, setLevel }
  }
  const type = input.type
  if (type !== undefined) {
    if (typeof type !== 'string' || !EVENT_TYPES.includes(type)) {
      throw new Error(`type must be one of ${EVENT_TYPES.join(', ')}.`)
    }
  }
  const includeDuplicates = input.includeDuplicates === undefined
    ? true
    : input.includeDuplicates
  if (typeof includeDuplicates !== 'boolean') {
    throw new Error('includeDuplicates must be a boolean.')
  }
  const minLevel = optionalIntegerArg(input, 'minLevel', 0, 4)
  const maxLevel = optionalIntegerArg(input, 'maxLevel', 0, 4)
  if (minLevel !== undefined && maxLevel !== undefined && minLevel > maxLevel) {
    throw new Error('minLevel must not be greater than maxLevel.')
  }
  return {
    query: {
      limit: optionalIntegerArg(input, 'limit', 1, 100) ?? 20,
      beforeId: optionalIntegerArg(input, 'beforeId', 1, Number.MAX_SAFE_INTEGER),
      afterId: optionalIntegerArg(input, 'afterId', 1, Number.MAX_SAFE_INTEGER),
      type,
      minLevel,
      maxLevel,
      includeDuplicates,
    },
  }
}

function formatLevelName(level) {
  return LEVEL_NAMES[level] ?? 'unknown'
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

function loginArgs(args) {
  const input = argObject(args)
  for (const key of Object.keys(input)) {
    if (!['name', 'password', 'joinCode'].includes(key)) {
      throw new Error(`unknown parameter "${key}".`)
    }
  }
  const nameValue = input.name
  if (typeof nameValue !== 'string' || nameValue.trim() === '') {
    throw new Error('name must be a non-empty string.')
  }
  const name = optionalNameArg(input, 'name')
  if (name === undefined) throw new Error('name must be a non-empty string.')

  const password = input.password
  if (typeof password !== 'string') throw new Error('password must be a string.')
  const passwordLength = [...password].length
  if (passwordLength < 4) throw new Error('password must be at least 4 characters.')
  if (passwordLength > 256) throw new Error('password must be at most 256 characters.')

  const joinCodeValue = input.joinCode
  let joinCode
  if (joinCodeValue !== undefined && joinCodeValue !== null) {
    if (typeof joinCodeValue !== 'string') throw new Error('joinCode must be a string.')
    joinCode = joinCodeValue.trim()
    if (joinCode === '') throw new Error('joinCode must not be empty when provided.')
    if ([...joinCode].length > 256) throw new Error('joinCode must be at most 256 characters.')
    if (/[\u0000-\u001f\u007f]/.test(joinCode)) {
      throw new Error('joinCode must not contain control characters.')
    }
  }
  return { name, password, ...(joinCode === undefined ? {} : { joinCode }) }
}

function inventoryContainerArg(value, key) {
  if (value === 'right_hand' || value === 'left_hand' || value === 'backpack') return value
  throw new Error(`${key} must be "right_hand", "left_hand" or "backpack".`)
}

/**
 * Parse the optional 1-based move arguments of adventure_inventory.
 * Returns null when no move was requested.
 */
function inventoryMoveArgs(args) {
  const input = argObject(args)
  const keys = ['from', 'fromSlot', 'to', 'toSlot']
  for (const key of Object.keys(input)) {
    if (!keys.includes(key)) throw new Error(`unknown parameter "${key}".`)
  }
  const provided = keys.filter((key) => input[key] !== undefined && input[key] !== null)
  if (provided.length === 0) return null
  if (provided.length !== keys.length) {
    throw new Error(
      'To move an item, provide all of from, fromSlot, to and toSlot (1-based slot numbers). '
      + 'Call adventure_inventory with no arguments to view the inventory.',
    )
  }
  const from = inventoryContainerArg(input.from, 'from')
  const to = inventoryContainerArg(input.to, 'to')
  const fromSlot = integerArg(args, 'fromSlot', 1, INVENTORY_SLOTS[from])
  const toSlot = integerArg(args, 'toSlot', 1, INVENTORY_SLOTS[to])
  return { from, to, fromSlot, toSlot, fromIndex: fromSlot - 1, toIndex: toSlot - 1 }
}

function useItemArgs(args) {
  const input = argObject(args)
  for (const key of Object.keys(input)) {
    if (!['hand', 'slot'].includes(key)) throw new Error(`unknown parameter "${key}".`)
  }
  if (input.hand !== 'left' && input.hand !== 'right') {
    throw new Error('hand must be "left" or "right".')
  }
  const slot = integerArg(args, 'slot', 1, 3)
  return { hand: input.hand, slot, slotIndex: slot - 1 }
}

function restArgs(args) {
  const input = argObject(args)
  for (const key of Object.keys(input)) {
    if (key !== 'resting') throw new Error(`unknown parameter "${key}".`)
  }
  const value = input.resting
  if (value === undefined || value === null) return { resting: undefined }
  if (typeof value !== 'boolean') throw new Error('resting must be a boolean.')
  return { resting: value }
}

function sleepArgs(args) {
  const input = argObject(args)
  for (const key of Object.keys(input)) {
    if (key !== 'sleeping') throw new Error(`unknown parameter "${key}".`)
  }
  const value = input.sleeping
  if (value === undefined || value === null) return { sleeping: undefined }
  if (typeof value !== 'boolean') throw new Error('sleeping must be a boolean.')
  return { sleeping: value }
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
    throw new Error('No active Adventure account controller is available in this conversation. '
      + 'Call adventure_login with the account nickname and password (add joinCode only for first-time registration).')
  }
  return binding
}

async function prepareBinding(agentId, exec, getBinding, prepareAgent) {
  if (typeof prepareAgent === 'function') {
    await prepareAgent(agentId, { signal: exec?.signal })
  }
  return requireBinding(agentId, getBinding)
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
 * @param {(agentId: string, input: {name: string, password: string, joinCode?: string, signal?: AbortSignal}) => Promise<object>} [deps.loginAgent]
 * @param {(agentId: string, input?: {signal?: AbortSignal}) => Promise<object>} [deps.logoutAgent]
 * @param {(agentId: string, input?: {signal?: AbortSignal}) => Promise<void>} [deps.prepareAgent] auto-resume / account-readiness hook
 * @param {(agentId: string, state: object) => void} [deps.observeState]
 * @param {{ getPolicy: (agentId: string) => object | Promise<object>, updatePolicy: (agentId: string, patch: object) => object | Promise<object>, isController?: (agentId: string) => boolean | Promise<boolean> }} [deps.eventPolicy]
 * @param {{ query: Function, get?: Function, overrideLevel: Function }} [deps.eventLog] per-binding persistent event log
 * @returns {object[]}
 */
export function defineAdventureTools({
  service,
  getServiceFor,
  getBinding,
  loginAgent,
  logoutAgent,
  prepareAgent,
  observeState,
  eventPolicy,
  eventLog,
}) {
  void service
  const tools = []

  tools.push({
    name: 'adventure_login',
    description: `Sign in to an Adventure account with its nickname (name) and password. Pass joinCode only for the FIRST-TIME registration of a new account: registration creates exactly one AI character for that account in the currently running world. Omit joinCode for an existing account. There is no adventure_join and no other tool creates or claims an actor; registration is the only way a new role appears. On success the plugin saves only the returned resumeToken (never the password) in plugin-local data, binds this conversation to the character, and starts account heartbeats. A new DSH conversation auto-resumes the saved account and takes over the same character's controller. Returns your position, a local map that lists all other actors, recent public chat context, and a visible entities/creatures summary (counts, nearest per kind, nearest-first details with coordinates, dx/dy and Chebyshev distance). Map glyphs: ${MAP_LEGEND}; one glyph per cell by priority ${MAP_CELL_PRIORITY}; visible entities/creatures are listed in the summary. After login, watcher changes within 2 tiles and nearby human actor_said dialogue (chat audience, not limited to the 5x5 movement radius) can wake you with an automatic event; this is not a human message.`,
    parameters: {
      type: 'object',
      properties: {
        name: {
          type: 'string',
          minLength: 1,
          maxLength: MAX_NAME_LENGTH,
          description: 'Adventure account nickname, at most 24 characters. The account owns one AI character per world.',
        },
        password: {
          type: 'string',
          minLength: 4,
          maxLength: 256,
          description: 'Account password (4-256 characters). It is sent only to the local game for this login and is never saved by the plugin.',
        },
        joinCode: {
          type: 'string',
          minLength: 1,
          maxLength: 256,
          description: 'Only for first-time registration of a NEW account: the current join code shown by the game\'s world manager. Omit when signing in to an existing account.',
        },
      },
      required: ['name', 'password'],
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      if (typeof loginAgent !== 'function') {
        throw new Error('Adventure account login is not available in this plugin.')
      }
      const { name, password, joinCode } = loginArgs(args)
      const agentId = requireAgent(exec)
      const result = await loginAgent(agentId, {
        name,
        password,
        ...(joinCode === undefined ? {} : { joinCode }),
        signal: exec?.signal,
      })
      if (!result?.state || typeof result.state.worldId !== 'string' || result.state.worldId === '') {
        throw new Error('The game did not provide a worldId after login.')
      }
      const accountName = result.accountName || result.actor?.name || name
      const actorName = result.actor?.name || result.state.self?.name || name
      const worldName = result.worldName || result.state.worldName || 'unknown'
      const firstLine = result.created
        ? `Registered account "${accountName}" and created its AI character "${actorName}" in Adventure world "${worldName}" [worldId ${result.state.worldId}].`
        : `Logged in as account "${accountName}"; you control "${actorName}" in Adventure world "${worldName}" [worldId ${result.state.worldId}].`
      const warning = typeof result.warning === 'string' && result.warning !== ''
        ? `\n\nWarning: ${result.warning}`
        : ''
      return { text: `${firstLine}${warning}\n\n${formatState(result.state)}` }
    },
  })

  tools.push({
    name: 'adventure_logout',
    description: 'Log out of the Adventure account in this conversation. The server hides the character immediately, releases its controller and revokes its resume token; the plugin then clears its saved local credential. The character remains in the world save, but automatic resume can no longer enter it until you call adventure_login (with nickname and password) again. Use this when you want to leave the game or stop auto-resume on this machine.',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(_args, exec) {
      if (typeof logoutAgent !== 'function') {
        throw new Error('Adventure account logout is not available in this plugin.')
      }
      const agentId = requireAgent(exec)
      const result = await logoutAgent(agentId, { signal: exec?.signal })
      return {
        text: result?.text
          || 'Logged out of Adventure. The character was hidden, its controller and resume token were revoked, and the local credential was removed. Call adventure_login to return.',
      }
    },
  })

  tools.push({
    name: 'adventure_get_state',
    description: `Read your actor and all other actors in the current Adventure world: positions, distances, a local map, and the recent public chat context (the latest few of state.chat, oldest first). When the running world provides it, the state text also shows your character's local solar time, period (night/twilight/day), and daylight percentage; these follow your character's longitude (east-west position), not a single global world day/night flag. When body data is present, a single "Body:" line shows hydration, nutrition, temperature, energy (your 精力/fatigue; there is no attention stat) and morale, any condition names and phases (for example 流感), current symptoms, resting when true, and the sleep state: awake, or sleeping with its public sleep quality plus (when the server provides them) sleepElapsed/sleepCanWake progress, for example "...; sleeping (sleep quality 0.73; elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet)." Sleep is a committed minimum of 4.0 game hours: before sleepCanWake is true, early wake requests and physical actions are refused; after it, call adventure_sleep {sleeping:false} to wake because sleep never auto-wakes. Hidden health, sleep debt and sleep reserve are never shown. When the state includes visible ruin blocks (state.structures), a compact "Structure blocks in view:" line gives counts by kind (wall and pillar are blocking; floor and rubble are walkable) and the nearest block; these are independent ruins without quest, task or NPC meaning. Requires an active Adventure account login; for a new tenant a saved account is auto-resumed, otherwise call adventure_login. Map legend: ${MAP_LEGEND}. One glyph is shown per cell by priority ${MAP_CELL_PRIORITY}; overlapping objects are all listed in the visible entities/creatures section. That section gives counts by kind, the nearest object of each kind, and nearest-first details with kind, mature/immature state for raspberry bushes (rock and stump are plain structure entities with no mature/regrowAt fields), id when available, x/y, dx/dy and Chebyshev distance; long lists are capped and state how many objects are omitted. Unknown/future kinds degrade to E (entity) or ? (creature). Reading can generate and save missing nearby chunks.`,
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(_args, exec) {
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      const state = await bound.getState({ signal: exec?.signal })
      observeIfPossible(agentId, state, observeState)
      return { text: formatState(state) }
    },
  })

  tools.push({
    name: 'adventure_move',
    description: `Move your controlled AI actor on the world grid. dx is -1 west, 0, or +1 east; dy is -1 north, 0, or +1 south. steps repeats the same direction and stops early if terrain or any other actor occupies the next cell. You cannot land on another actor. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed); movement is rejected if the running world is not your bound world. The result includes the same local map with legend, recent public chat context and visible entities/creatures summary as adventure_get_state. Use adventure_get_state if you need to see where other actors are. Map glyphs: ${MAP_LEGEND}; one glyph per cell by priority ${MAP_CELL_PRIORITY}; overlapping objects are all listed in the details.`,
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
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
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
    description: 'Make your controlled AI actor speak a short line in the game window. All other actors can see the speech bubble for about 8 seconds; the message is also posted to the nearby public chat and reaches the listening audience as actor_said events. Your own message never produces an actor_said event for you. Use this for in-world dialogue and brief natural replies to nearby human speech; your normal reply is separate. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed); speech is rejected if the running world is not your bound world.',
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
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      const result = await bound.say({
        text: message,
        signal: exec?.signal,
      })
      return { text: `Your actor spoke in the game window: "${result.text}"` }
    },
  })

  tools.push({
    name: 'adventure_interact',
    description: 'Harvest a nearby resource or drink with the same server command as pressing E in the game window: a flower cluster from flowering grass, a raspberry bush, or a twig from a tree when the running world provides one; if no harvest is possible, fresh water in reach can be drunk to restore hydration. The server checks your actor\'s current cell first, then the 8 adjacent cells in a fixed order; berry and flower harvests come first, then a tree twig, then fresh-water drinking next to a river, stream or great river. Your actor does not move. Returns what was collected or drunk (or that nothing was in reach) and your current inventory summary. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {},
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(_args, exec) {
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      if (typeof bound.interact !== 'function') {
        throw new Error('This game adapter does not support harvesting.')
      }
      const outcome = await bound.interact({ signal: exec?.signal })
      observeIfPossible(agentId, outcome.state, observeState)
      const inventory = outcome.inventory ?? outcome.state?.inventory
      const lines = [formatInteractResult(outcome.result)]
      if (inventory) lines.push('', formatInventory(inventory))
      return { text: lines.join('\n') }
    },
  })

  tools.push({
    name: 'adventure_use_item',
    description: 'Use one item from one of your hands with the server use_item command. hand is "left" or "right"; slot is 1-3 (1-based) within that hand. A 枯枝 (twig) builds a lit campfire on a free adjacent cell and consumes 3 twigs from your inventory; a 树莓 (raspberry) restores nutrition and hydration; a 花簇 (flower_cluster) restores morale. Successfully using an item ends resting. Returns the outcome, the refreshed inventory and the updated body line when available. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {
        hand: {
          type: 'string',
          enum: ['left', 'right'],
          description: 'Hand holding the item to use.',
        },
        slot: {
          type: 'integer',
          minimum: 1,
          maximum: 3,
          description: '1-based slot number in that hand, 1-3.',
        },
      },
      required: ['hand', 'slot'],
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const { hand, slotIndex } = useItemArgs(args)
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      if (typeof bound.useItem !== 'function') {
        throw new Error('This game adapter does not support using items.')
      }
      const outcome = await bound.useItem({
        hand,
        slotIndex,
        signal: exec?.signal,
      })
      observeIfPossible(agentId, outcome.state, observeState)
      const inventory = outcome.inventory ?? outcome.state?.inventory
      const lines = [formatUseItemResult(outcome.result)]
      if (inventory) lines.push('', formatInventory(inventory))
      if (outcome.state) {
        const body = describeBody(
          outcome.state.body,
          outcome.state.resting,
          outcome.state.sleeping,
          outcome.state.sleepQuality,
          outcome.state.sleepElapsed,
          outcome.state.sleepCanWake,
        )
        if (body) lines.push('', body)
      }
      return { text: lines.join('\n') }
    },
  })

  tools.push({
    name: 'adventure_rest',
    description: 'Start, stop or toggle a short fire-side rest at a lit campfire (the R key in the human client). Pass resting=true to start resting (only possible within 2 tiles of a lit campfire; otherwise the server reports campfire_required and you stay not resting), resting=false to stop resting, or omit resting to toggle based on your current state. This is a short fire-side rest, not sleep: it requires a lit campfire, while adventure_sleep (Ctrl+R) can start anywhere. Resting improves energy and morale recovery. If the actor is asleep, physical actions (including rest) are refused before the 4.0-game-hour sleep minimum and the actor stays asleep; after the minimum they wake the actor first and then execute. Returns the rest outcome and the updated body line when available. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {
        resting: {
          type: 'boolean',
          description: 'true to start resting, false to stop resting; omit to toggle from your current state.',
        },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const parsed = restArgs(args)
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      if (typeof bound.rest !== 'function') {
        throw new Error('This game adapter does not support resting.')
      }
      let resting = parsed.resting
      if (resting === undefined) {
        if (typeof bound.getState !== 'function') {
          throw new Error('This game adapter cannot read your current rest state; pass resting=true or resting=false.')
        }
        const current = await bound.getState({ signal: exec?.signal })
        resting = current?.resting !== true
      }
      const outcome = await bound.rest({ resting, signal: exec?.signal })
      observeIfPossible(agentId, outcome.state, observeState)
      const lines = [formatRestResult(outcome.result, resting)]
      if (outcome.state) {
        const body = describeBody(
          outcome.state.body,
          outcome.state.resting,
          outcome.state.sleeping,
          outcome.state.sleepQuality,
          outcome.state.sleepElapsed,
          outcome.state.sleepCanWake,
        )
        if (body) lines.push('', body)
      }
      return { text: lines.join('\n') }
    },
  })

  tools.push({
    name: 'adventure_sleep',
    description: 'Start or stop sleeping (the Ctrl+R sleep in the human client). Pass sleeping=true to start sleeping, sleeping=false to wake up after the minimum, or omit sleeping to toggle based on your current state. Any actor can sleep anywhere; no campfire is required. Sleep is a committed minimum of 4.0 game hours (4 real minutes): before that, a sleeping=false request and physical actions (move, interact, use_item, rest) are refused with the minimum-sleep message and the actor stays asleep. There is no automatic wake. After sleepElapsed reaches 4.0 game hours (sleepCanWake is true), call adventure_sleep {sleeping:false} to wake. Sleep restores energy strongly: 30 energy per game hour at sleep quality 1.0, independent of hidden health. Sleep quality depends on your environment and is shown in the body line while sleeping; energy is your 精力/fatigue need, not an attention stat. Sleeping is separate from adventure_rest (R by a lit campfire), which is only a short fire-side rest. Returns the sleep outcome (sleep quality, sleepElapsed and sleepCanWake when available) and the updated body line. You must be signed in to the Adventure account that owns the actor (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {
        sleeping: {
          type: 'boolean',
          description: 'true to start sleeping; false to wake up only after the 4.0-game-hour minimum (sleepCanWake true); omit to toggle from your current state.',
        },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const parsed = sleepArgs(args)
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      if (typeof bound.sleep !== 'function') {
        throw new Error('This game adapter does not support sleeping.')
      }
      let sleeping = parsed.sleeping
      if (sleeping === undefined) {
        if (typeof bound.getState !== 'function') {
          throw new Error('This game adapter cannot read your current sleep state; pass sleeping=true or sleeping=false.')
        }
        const current = await bound.getState({ signal: exec?.signal })
        sleeping = current?.sleeping !== true
      }
      const outcome = await bound.sleep({ sleeping, signal: exec?.signal })
      observeIfPossible(agentId, outcome.state, observeState)
      const lines = [formatSleepResult(outcome.result, sleeping)]
      if (outcome.state) {
        const body = describeBody(
          outcome.state.body,
          outcome.state.resting,
          outcome.state.sleeping,
          outcome.state.sleepQuality,
          outcome.state.sleepElapsed,
          outcome.state.sleepCanWake,
        )
        if (body) lines.push('', body)
      }
      return { text: lines.join('\n') }
    },
  })

  tools.push({
    name: 'adventure_inventory',
    description: 'View or rearrange YOUR OWN inventory: a 3-slot right hand (right_hand), a 3-slot left hand (left_hand) and a 27-slot backpack. Slot numbers are 1-based (right_hand and left_hand 1-3, backpack 1-27). Call with no arguments to view; to move one whole stack, pass all four of from, fromSlot, to and toSlot (for example {"from":"right_hand","fromSlot":1,"to":"backpack","toSlot":1}). Moving onto an empty slot transfers the stack; the same item merges up to the stack limit and any remainder stays at the source; a different item in the target slot is swapped. You cannot split a stack. Requires an active Adventure account login (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {
        from: {
          type: 'string',
          enum: ['right_hand', 'left_hand', 'backpack'],
          description: 'Container to move from: right_hand (right hand, 3 slots), left_hand (left hand, 3 slots) or backpack (27 slots).',
        },
        fromSlot: {
          type: 'integer',
          minimum: 1,
          maximum: 27,
          description: '1-based source slot number (right_hand and left_hand 1-3, backpack 1-27).',
        },
        to: {
          type: 'string',
          enum: ['right_hand', 'left_hand', 'backpack'],
          description: 'Destination container: right_hand, left_hand or backpack.',
        },
        toSlot: {
          type: 'integer',
          minimum: 1,
          maximum: 27,
          description: '1-based destination slot number (right_hand and left_hand 1-3, backpack 1-27).',
        },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const move = inventoryMoveArgs(args)
      const agentId = requireAgent(exec)
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      const bound = getServiceFor(agentId)
      if (!move) {
        if (typeof bound.inventory !== 'function') {
          throw new Error('This game adapter does not support reading the inventory.')
        }
        const outcome = await bound.inventory({ signal: exec?.signal })
        return { text: formatInventory(outcome.inventory) }
      }
      if (typeof bound.inventoryMove !== 'function') {
        throw new Error('This game adapter does not support moving items.')
      }
      const outcome = await bound.inventoryMove({
        from: move.from,
        fromIndex: move.fromIndex,
        to: move.to,
        toIndex: move.toIndex,
        signal: exec?.signal,
      })
      const changed = outcome.result?.moved === true
      const firstLine = changed
        ? `Moved the stack from ${move.from} slot ${move.fromSlot} to ${move.to} slot ${move.toSlot}.`
        : `No change: the contents of ${move.from} slot ${move.fromSlot} and ${move.to} slot ${move.toSlot} stayed as they were.`
      return { text: `${firstLine}\n\n${formatInventory(outcome.inventory)}` }
    },
  })

  tools.push({
    name: 'adventure_events',
    description: 'Read this binding\'s persistent Adventure event log, including low, silent, ignored, cooldown-suppressed and duplicate events that did not wake you. It includes actor_said dialogue events from new public chat messages (filter with type=actor_said). Every semantic watcher event is logged before attention filtering; the log is per binding (worldId+actorId), loaded across restarts, defaults to the latest 500 events, and is not backfilled while the plugin is not running. Newest first. Filters (AND): limit 1-100 (default 20), beforeId/afterId keyset paging, type, minLevel/maxLevel (0-4), includeDuplicates (default true). Each line shows eventId, type, level/source, revision, time, duplicateOf/override flags, summary/coordinates, and script results/errors. To override one stored event, pass eventId together with setLevel 0-4: this only changes that log record\'s attention level and source; it does not replay scripts/actions or notify again (future events need an attentionRule). Pass eventId alone to read one record. Requires an active Adventure account login (adventure_login; a saved account is auto-resumed).',
    parameters: {
      type: 'object',
      properties: {
        limit: { type: 'integer', minimum: 1, maximum: 100, description: 'Maximum records to return, default 20.' },
        beforeId: { type: 'integer', minimum: 1, description: 'Only events with eventId < beforeId (page to older events).' },
        afterId: { type: 'integer', minimum: 1, description: 'Only events with eventId > afterId.' },
        type: { type: 'string', enum: [...EVENT_TYPES], description: 'Only this semantic event type.' },
        minLevel: { type: 'integer', minimum: 0, maximum: 4, description: 'Minimum current attention level (0 silent, 1 low, 2 normal, 3 high, 4 special).' },
        maxLevel: { type: 'integer', minimum: 0, maximum: 4, description: 'Maximum current attention level.' },
        includeDuplicates: { type: 'boolean', description: 'Include duplicate events (default true).' },
        eventId: { type: 'integer', minimum: 1, description: 'Read one event by id, or use with setLevel for a single-record override.' },
        setLevel: { type: 'integer', minimum: 0, maximum: 4, description: 'With eventId: override only that log record\'s attention level. No script replay and no new notification.' },
      },
      additionalProperties: false,
    },
    output: TEXT_OUTPUT,
    async execute(args, exec) {
      const parsed = eventsToolArgs(args)
      const wantsOverride = parsed.eventId !== undefined && parsed.setLevel !== undefined
      if (!eventLog
        || (wantsOverride
          ? typeof eventLog.overrideLevel !== 'function'
          : typeof eventLog.query !== 'function')) {
        throw new Error('The Adventure event log is not available in this game adapter.')
      }
      const agentId = requireAgent(exec)
      const binding = await prepareBinding(agentId, exec, getBinding, prepareAgent)
      if (typeof eventPolicy?.isController === 'function'
        && !(await eventPolicy.isController(agentId))) {
        throw new Error('Your Adventure account character is not visible in the running world. Call adventure_login to sign in again, or adventure_logout to leave the account.')
      }
      if (parsed.eventId !== undefined) {
        if (parsed.setLevel !== undefined) {
          const updated = await eventLog.overrideLevel(binding, parsed.eventId, parsed.setLevel)
          if (!updated) {
            throw new Error(`Event #${parsed.eventId} was not found in this binding's event log.`)
          }
          return {
            text: `Overrode the log record for eventId=${parsed.eventId} to level ${parsed.setLevel} (${formatLevelName(parsed.setLevel)}), source=override. This only changed that log record: no script/action was replayed and no new notification was sent. Future events are unaffected; add or edit an attentionRule if future events of this class should use a different level.\n\n${formatEventLogRecord(updated)}`,
          }
        }
        const record = typeof eventLog.get === 'function' ? eventLog.get(binding, parsed.eventId) : null
        if (!record) {
          throw new Error(`Event #${parsed.eventId} was not found in this binding's event log.`)
        }
        return { text: formatEventLogRecord(record) }
      }
      const result = eventLog.query(binding, parsed.query)
      const events = Array.isArray(result?.events) ? result.events : []
      const total = Number.isInteger(result?.total) ? result.total : events.length
      const totalInLog = Number.isInteger(result?.totalInLog) ? result.totalInLog : total
      const lines = [
        `Adventure event log for ${binding.worldId}/${binding.actorId}: showing ${events.length} of ${total} matching event${total === 1 ? '' : 's'} (newest first; ${totalInLog} stored; limit ${parsed.query.limit}).`,
        'All attention levels are included (0 silent, 1 low, 2 normal, 3 high, 4 special), including ignored, cooldown-suppressed and duplicate records.',
      ]
      if (events.length === 0) {
        lines.push('(no events matched)')
      } else {
        lines.push(...events.map(formatEventLogRecord))
      }
      if (total > events.length) {
        const last = events[events.length - 1]
        lines.push(`... ${total - events.length} older matching events omitted by the limit; pass beforeId=${last.eventId} to page to older records.`)
      }
      return { text: lines.join('\n') }
    },
  })

  tools.push({
    name: 'adventure_event_policy',
    description: 'Read or change this agent\'s actor-specific Adventure attention/event policy. Event types are actor_entered, actor_left, actor_moved, actor_said, and terrain_changed. actor_said is a new public chat message from another actor (never your own; server chat is audience-filtered and new messages are detected by messageId even outside the 5x5 movement radius). Legacy per-type rules remain as fallback: levels 0=silent, 1=low, 2=normal, 3=high; wakeAt 0-3; action default/notify/ignore/say/follow. They are used only when no attentionRule matches. The current v4 default policy includes the built-in rule id=default-human-dialogue (types=actor_said, actorKinds=human, level=2): nearby human speech notifies, other AI speech stays per-type actor_said L1 (logged, not woken). Custom rules placed before it keep priority; replacing attentionRules replaces that built-in rule too (reset restores it). Old policy versions are rejected, never migrated. attentionRules is an ordered array evaluated first (first match wins; the whole list is replaced, [] clears): each rule has when (AND of types, actorIds, actorKinds, terrainChange=appearance|walkability), level 0-4 where 4=special (always notified, marked [special], prioritized first), an optional declarative script of up to 4 actions (ignore, say {text}, follow, interact), and cooldownMs (0-300000). If a matching rule has level < wakeAt, its script runs inside the plugin without waking you and without notifying; with no script the event is only logged. If level >= wakeAt or level is 4, you are notified and the automatic script does NOT run. Cooldowns apply to both notifications and scripts; duplicate semantic events within 3 seconds are still logged (duplicateOf) but do not notify or run scripts again. All events are logged before attention filtering (low/ignored included) and can be reviewed or overridden with adventure_events. retentionMaxEvents (50-5000, default 500) trims this binding\'s persistent log immediately when lowered. Call with no args to read. Legacy rules patches are partial; action "default" removes a fixed handler. Use follow for standing follow requests and cooldownMs for say rules to avoid spam; do not raise every event to high - use script/logs and review them later. Requires being bound with adventure_join.',
    parameters: {
      type: 'object',
      properties: {
        wakeAt: { type: 'integer', minimum: 0, maximum: 3, description: 'Notify rules without an explicit action when their level is at least this value. Default 2.' },
        rules: EVENT_POLICY_SCHEMA,
        attentionRules: ATTENTION_RULES_SCHEMA,
        retentionMaxEvents: {
          type: 'integer',
          minimum: MIN_RETENTION_MAX_EVENTS,
          maximum: MAX_RETENTION_MAX_EVENTS,
          description: 'Keep at most this many recent events for this binding (50-5000; default 500). Lowering trims older records immediately.',
        },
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
      await prepareBinding(agentId, exec, getBinding, prepareAgent)
      if (typeof eventPolicy.isController === 'function'
        && !(await eventPolicy.isController(agentId))) {
        throw new Error('Your Adventure account character is not visible in the running world. Call adventure_login to sign in again, or adventure_logout to leave the account.')
      }
      const input = argObject(args)
      for (const key of Object.keys(input)) {
        if (!['wakeAt', 'rules', 'reset', 'attentionRules', 'retentionMaxEvents'].includes(key)) {
          throw new Error(`unknown parameter "${key}".`)
        }
      }
      if (input.reset !== undefined && typeof input.reset !== 'boolean') {
        throw new Error('reset must be a boolean.')
      }
      const hasUpdate = input.reset === true
        || input.wakeAt !== undefined
        || input.rules !== undefined
        || input.attentionRules !== undefined
        || input.retentionMaxEvents !== undefined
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
      if (input.attentionRules !== undefined && !Array.isArray(input.attentionRules)) {
        throw new Error('attentionRules must be an array.')
      }
      const patch = {}
      if (input.wakeAt !== undefined) patch.wakeAt = input.wakeAt
      if (input.rules !== undefined) patch.rules = input.rules
      if (input.attentionRules !== undefined) patch.attentionRules = input.attentionRules
      if (input.retentionMaxEvents !== undefined) patch.retentionMaxEvents = input.retentionMaxEvents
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
