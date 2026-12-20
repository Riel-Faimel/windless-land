import { BOARD_SIZE, formatState, stateValue } from './gomoku-format.js'

const DEFAULT_PLAYER_NAME = 'DeepSeek'

const STATE_OUTPUT_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: [
    'ok', 'roomCode', 'url', 'side', 'status', 'turn', 'yourTurn',
    'winner', 'endReason', 'moveCount', 'lastMove', 'text',
  ],
  properties: {
    ok: { type: 'boolean' },
    roomCode: { type: 'string' },
    url: { type: 'string' },
    side: { type: 'string', enum: ['', 'black', 'white'] },
    status: { type: 'string', enum: ['waiting', 'playing', 'finished'] },
    turn: { type: 'string', enum: ['', 'black', 'white'] },
    yourTurn: { type: 'boolean' },
    winner: { type: 'string' },
    endReason: { type: 'string' },
    moveCount: { type: 'integer' },
    lastMove: { type: 'string' },
    text: { type: 'string' },
  },
}

const LIST_OUTPUT_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['serverUrl', 'count', 'text'],
  properties: {
    serverUrl: { type: 'string' },
    count: { type: 'integer' },
    text: { type: 'string' },
  },
}

const STATE_OUTPUT = {
  schema: STATE_OUTPUT_SCHEMA,
  render: (_args, value) => [{
    type: 'text',
    text: value && typeof value.text === 'string' ? value.text : JSON.stringify(value),
  }],
}

const LIST_OUTPUT = {
  schema: LIST_OUTPUT_SCHEMA,
  render: (_args, value) => [{
    type: 'text',
    text: value && typeof value.text === 'string' ? value.text : JSON.stringify(value),
  }],
}

export const GOMOKU_TOOL_NAMES = Object.freeze([
  'gomoku_create',
  'gomoku_join',
  'gomoku_list',
  'gomoku_get_state',
  'gomoku_move',
  'gomoku_chat',
  'gomoku_resign',
  'gomoku_rematch',
])

// ---------------------------------------------------------------- tool arguments

function argObject(args) {
  return args && typeof args === 'object' && !Array.isArray(args) ? args : {}
}

function requireAgent(exec) {
  if (!exec || !exec.agent || typeof exec.agent.id !== 'string') {
    throw new Error('This Gomoku tool requires a live agent session.')
  }
  return exec.agent
}

function roomArg(args) {
  const value = argObject(args).room
  if (typeof value !== 'string' || value.trim() === '') {
    throw new Error('room is required and must be the six-character room code.')
  }
  const room = value.trim().toUpperCase()
  if (!/^[A-Z0-9]{6}$/.test(room)) {
    throw new Error('room must be the six-character room code (for example K7M2QX).')
  }
  return room
}

function playerNameArg(args) {
  const value = argObject(args).player_name
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'string') throw new Error('player_name must be a string.')
  const trimmed = value.trim()
  if (trimmed === '') return undefined
  if ([...trimmed].length > 24) throw new Error('player_name must be at most 24 characters.')
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) throw new Error('player_name must not contain control characters.')
  return trimmed
}

function sideArg(args) {
  const value = argObject(args).side
  if (value === undefined || value === null || value === '') return undefined
  if (typeof value !== 'string') throw new Error('side must be "black" or "white".')
  const side = value.trim().toLowerCase()
  if (side !== 'black' && side !== 'white') throw new Error('side must be "black" or "white".')
  return side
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

function textArg(args, key, maxRunes) {
  const value = argObject(args)[key]
  if (typeof value !== 'string') throw new Error(`${key} must be a string.`)
  const trimmed = value.trim()
  if (trimmed === '') throw new Error(`${key} must not be empty.`)
  if ([...trimmed].length > maxRunes) throw new Error(`${key} must be at most ${maxRunes} characters.`)
  return trimmed
}

function booleanArg(args, key) {
  const value = argObject(args)[key]
  if (value === undefined || value === null) return false
  if (typeof value !== 'boolean') throw new Error(`${key} must be a boolean.`)
  return value
}

// ---------------------------------------------------------------- tool definitions

/**
 * Build the eight Gomoku tool definitions against a GameService.
 *
 * The returned definitions know nothing about HTTP, the Go server process, or
 * DSH event delivery. Swapping the server adapter leaves this file unchanged.
 *
 * @param {object} deps
 * @param {import('./game-service.js').GameService} deps.service
 * @param {(agentId: string, room: string) => ({ token: string, side: string, key: string, agentId: string, room: string, name: string } | undefined)} deps.getSeat
 * @param {(agent: { id: string }, view: import('./game-service.js').RoomView, side: string, token: string, name: string) => object} deps.rememberSeat
 * @param {(binding: object, view: import('./game-service.js').RoomView) => void} deps.touchWatcher
 * @returns {object[]}
 */
export function defineGomokuTools({ service, getSeat, rememberSeat, touchWatcher }) {
  const roomUrl = (code) => service.roomUrl(code)
  const tools = []

  tools.push({
    name: 'gomoku_create',
    description: 'Create a new online Gomoku (five-in-a-row) room on the local game server and take a seat as the AI player. Returns the room code and a browser URL to give the human opponent; the game starts when a second player joins. Ask the human to open the URL, or tell them the room code so they can join from the game page.',
    parameters: {
      type: 'object',
      properties: {
        player_name: {
          type: 'string',
          description: 'Display name for the AI player, at most 24 characters. Defaults to "DeepSeek".',
        },
        side: {
          type: 'string',
          enum: ['black', 'white'],
          description: 'Side to take. Black moves first. Defaults to black.',
        },
      },
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const playerName = playerNameArg(args) || DEFAULT_PLAYER_NAME
      const side = sideArg(args) || 'black'
      const response = await service.createRoom({
        name: playerName,
        side,
        kind: 'ai',
        signal: exec.signal,
      })
      const view = response.room
      const binding = rememberSeat(agent, view, response.side, response.token, playerName)
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      const text = formatState(view, response.side, url, [
        `Room created. Share this URL with the human opponent or tell them the room code ${view.code}: ${url}`,
      ])
      return stateValue(view, response.side, text, url)
    },
  })

  tools.push({
    name: 'gomoku_join',
    description: 'Join an existing online Gomoku room by its six-character code and take an open seat as the AI player. Rejoins your existing seat when this session already held one. Returns your side and the room URL to share with the human opponent. If the result says yourTurn is true, call gomoku_move before ending your reply.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
        player_name: {
          type: 'string',
          description: 'Display name for the AI player, at most 24 characters. Defaults to "DeepSeek".',
        },
        side: {
          type: 'string',
          enum: ['black', 'white'],
          description: 'Optional side to take. Omit it to take the open seat; black moves first.',
        },
      },
      required: ['room'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const playerName = playerNameArg(args) || DEFAULT_PLAYER_NAME
      const requestedSide = sideArg(args) || ''
      const existing = getSeat(String(agent.id), room)
      const response = await service.joinRoom({
        room,
        token: existing?.token,
        name: playerName,
        side: requestedSide,
        kind: 'ai',
        signal: exec.signal,
      })
      const view = response.room
      const binding = rememberSeat(agent, view, response.side, response.token, playerName)
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      const text = formatState(view, response.side, url, [
        `Joined room ${view.code} as ${response.side}. Share this URL with the human opponent: ${url}`,
      ])
      return stateValue(view, response.side, text, url)
    },
  })

  tools.push({
    name: 'gomoku_list',
    description: 'List online Gomoku rooms on the local game server with their status, players, whose turn it is, and the browser URL for each room.',
    parameters: {
      type: 'object',
      properties: {
        include_finished: {
          type: 'boolean',
          description: 'Also include finished games. Defaults to false.',
        },
      },
      additionalProperties: false,
    },
    output: LIST_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const includeFinished = booleanArg(args, 'include_finished')
      const rooms = await service.listRooms({ includeFinished, signal: exec.signal })
      const lines = [
        `Server: ${service.publicUrl}`,
        `${rooms.length} room(s)${includeFinished ? '' : ' (finished games hidden)'}:`,
      ]
      for (const room of rooms) {
        const players = room.players
          .map((player) => `${player.side}: ${player.name} [${player.kind === 'ai' ? 'AI' : 'human'}]`)
          .join(' vs ')
        let detail = ''
        if (room.status === 'playing') detail = ` · turn: ${room.turn}`
        else if (room.status === 'finished') {
          detail = ` · result: ${room.winner === 'draw' ? 'draw' : `${room.winner} wins`}`
        } else detail = ' · waiting for opponent'
        const seat = getSeat(String(agent.id), room.code)
        lines.push(
          `- ${room.code} · ${room.status} · ${players || 'no players'}${detail} · ${room.moveCount} move(s) · ${roomUrl(room.code)}${seat ? ` (you: ${seat.side})` : ''}`,
        )
      }
      if (rooms.length === 0) {
        lines.push('No rooms match. Create one with gomoku_create or join a shared code with gomoku_join.')
      }
      const text = lines.join('\n')
      return { serverUrl: service.publicUrl, count: rooms.length, text }
    },
  })

  tools.push({
    name: 'gomoku_get_state',
    description: 'Read the current board, whose turn it is, the result, and recent chat of an online Gomoku room. Also shows any seat this session holds. If the result says yourTurn is true, call gomoku_move before ending your reply.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
      },
      required: ['room'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const view = await service.getRoom({ room, signal: exec.signal })
      const binding = getSeat(String(agent.id), room)
      const side = binding?.side || ''
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      return stateValue(view, side, formatState(view, side, url), url)
    },
  })

  tools.push({
    name: 'gomoku_move',
    description: 'Place your stone in an online Gomoku room. x is the column 0-14 (A-O from left to right); y is the row 0-14 (top to bottom, displayed as rows 1-15). You must hold a seat in the room and it must be your turn. Overlines of five or more also win.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
        x: { type: 'integer', description: 'Column index 0-14 (A=0, B=1, ..., O=14).' },
        y: { type: 'integer', description: 'Row index 0-14 from the top (row 1 is 0, row 15 is 14).' },
      },
      required: ['room', 'x', 'y'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const x = integerArg(args, 'x', 0, BOARD_SIZE - 1)
      const y = integerArg(args, 'y', 0, BOARD_SIZE - 1)
      const binding = getSeat(String(agent.id), room)
      if (!binding) {
        throw new Error(`You do not hold a seat in room ${room} from this session. Join it with gomoku_join first.`)
      }
      const view = await service.move({
        room,
        token: binding.token,
        x,
        y,
        signal: exec.signal,
      })
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      const extra = view.lastMove
        ? [`Move accepted: ${view.lastMove.notation} by ${view.lastMove.side}.`]
        : ['Move accepted.']
      return stateValue(view, binding.side, formatState(view, binding.side, url, extra), url)
    },
  })

  tools.push({
    name: 'gomoku_chat',
    description: 'Send a chat message (maximum 500 characters) to an online Gomoku room. Both players and spectators can read it; your normal reply goes only to your own user, not the opponent. If the result says yourTurn is true, call gomoku_move before ending your reply.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
        message: { type: 'string', description: 'Chat text, at most 500 characters.' },
      },
      required: ['room', 'message'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const message = textArg(args, 'message', 500)
      const binding = getSeat(String(agent.id), room)
      if (!binding) {
        throw new Error(`You do not hold a seat in room ${room} from this session. Join it with gomoku_join first.`)
      }
      const view = await service.chat({
        room,
        token: binding.token,
        text: message,
        signal: exec.signal,
      })
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      return stateValue(view, binding.side, formatState(view, binding.side, url, ['Chat message sent.']), url)
    },
  })

  tools.push({
    name: 'gomoku_resign',
    description: 'Resign an ongoing Gomoku game in this room; the opponent wins.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
      },
      required: ['room'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const binding = getSeat(String(agent.id), room)
      if (!binding) {
        throw new Error(`You do not hold a seat in room ${room} from this session. Join it with gomoku_join first.`)
      }
      const view = await service.resign({
        room,
        token: binding.token,
        signal: exec.signal,
      })
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      return stateValue(view, binding.side, formatState(view, binding.side, url, ['You resigned.']), url)
    },
  })

  tools.push({
    name: 'gomoku_rematch',
    description: 'Start another round in the same Gomoku room after a finished game, if both players want to continue. Seats and colors stay the same and black moves first. If the result says yourTurn is true, call gomoku_move before ending your reply.',
    parameters: {
      type: 'object',
      properties: {
        room: { type: 'string', description: 'Six-character room code, case-insensitive.' },
      },
      required: ['room'],
      additionalProperties: false,
    },
    output: STATE_OUTPUT,
    async execute(args, exec) {
      const agent = requireAgent(exec)
      const room = roomArg(args)
      const binding = getSeat(String(agent.id), room)
      if (!binding) {
        throw new Error(`You do not hold a seat in room ${room} from this session. Join it with gomoku_join first.`)
      }
      const view = await service.rematch({
        room,
        token: binding.token,
        signal: exec.signal,
      })
      touchWatcher(binding, view)
      const url = roomUrl(view.code)
      return stateValue(
        view,
        binding.side,
        formatState(view, binding.side, url, ['Rematch started — black moves first.']),
        url,
      )
    },
  })

  return tools
}

/**
 * Register the Gomoku AI tools with a DSH tools service.
 * @param {{ tools: { register(definition: object): unknown } }} ctx
 * @param {Parameters<typeof defineGomokuTools>[0]} deps
 */
export function registerGomokuTools(ctx, deps) {
  return defineGomokuTools(deps).map((definition) => ctx.tools.register(definition))
}
