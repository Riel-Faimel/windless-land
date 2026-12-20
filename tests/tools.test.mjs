import test from 'node:test'
import assert from 'node:assert/strict'
import { assertGameService } from '../plugin/lib/game-service.js'
import { defineGomokuTools, GOMOKU_TOOL_NAMES } from '../plugin/lib/gomoku-tools.js'

const BOARD = 15

function emptyBoard() {
  return Array.from({ length: BOARD }, () => Array(BOARD).fill(0))
}

function notation(x, y) {
  return `${String.fromCharCode(65 + x)}${y + 1}`
}

/**
 * A tiny in-memory GameService. It intentionally knows nothing about HTTP or
 * DSH; the tools must work with any adapter that fulfills the contract.
 */
class FakeGameService {
  constructor() {
    this.publicUrl = 'https://game.test'
    this.calls = []
    this.room = null
    this.sideTokens = {}
  }

  record(method, input) {
    this.calls.push({ method, input })
  }

  view() {
    return structuredClone(this.room)
  }

  sideForToken(token) {
    for (const [side, value] of Object.entries(this.sideTokens)) {
      if (value === token) return side
    }
    return null
  }

  roomUrl(code) {
    return `${this.publicUrl}/?room=${encodeURIComponent(code)}`
  }

  async createRoom(input) {
    this.record('createRoom', input)
    const side = input.side || 'black'
    const now = Date.now()
    this.room = {
      code: 'ABC123',
      version: 1,
      status: 'waiting',
      turn: 'black',
      winner: '',
      endReason: '',
      board: emptyBoard(),
      players: [{ name: input.name, side, kind: input.kind || 'human' }],
      moves: [],
      chat: [],
      lastMove: null,
      createdAt: now,
      updatedAt: now,
    }
    this.sideTokens = { [side]: `${side}-token` }
    return { room: this.view(), side, token: `${side}-token` }
  }

  async joinRoom(input) {
    this.record('joinRoom', input)
    if (!this.room) throw new Error('room not found')
    if (input.token && this.sideForToken(input.token)) {
      const side = this.sideForToken(input.token)
      return { room: this.view(), side, token: input.token }
    }
    if (this.room.players.length >= 2) {
      const error = new Error('full')
      error.code = 'ROOM_FULL'
      throw error
    }
    const side = input.side || (this.room.players.some((player) => player.side === 'black') ? 'white' : 'black')
    if (this.room.players.some((player) => player.side === side)) {
      const error = new Error('side taken')
      error.code = 'SIDE_TAKEN'
      throw error
    }
    this.room.players.push({ name: input.name, side, kind: input.kind || 'human' })
    this.sideTokens[side] = `${side}-token`
    if (this.room.players.length === 2) {
      this.room.status = 'playing'
      this.room.turn = 'black'
    }
    this.room.version += 1
    return { room: this.view(), side, token: `${side}-token` }
  }

  async listRooms(input = {}) {
    this.record('listRooms', input)
    if (!this.room) return []
    if (!input.includeFinished && this.room.status === 'finished') return []
    return [{
      code: this.room.code,
      version: this.room.version,
      status: this.room.status,
      turn: this.room.turn,
      winner: this.room.winner,
      endReason: this.room.endReason,
      players: this.room.players,
      moveCount: this.room.moves.length,
      lastMove: this.room.lastMove,
      createdAt: this.room.createdAt,
      updatedAt: this.room.updatedAt,
    }]
  }

  async getRoom(input) {
    this.record('getRoom', input)
    return this.view()
  }

  async waitForRoom(input) {
    this.record('waitForRoom', input)
    return { room: this.view(), changed: false }
  }

  async move(input) {
    this.record('move', input)
    const side = this.sideForToken(input.token)
    if (!side) throw new Error('unauthorized')
    const room = this.room
    room.board[input.y][input.x] = side === 'black' ? 1 : 2
    const move = {
      seq: room.moves.length + 1,
      x: input.x,
      y: input.y,
      side,
      player: room.players.find((player) => player.side === side).name,
      notation: notation(input.x, input.y),
      time: Date.now(),
    }
    room.moves.push(move)
    room.lastMove = move
    room.turn = side === 'black' ? 'white' : 'black'
    room.version += 1
    return this.view()
  }

  async chat(input) {
    this.record('chat', input)
    const side = this.sideForToken(input.token)
    if (!side) throw new Error('unauthorized')
    const player = this.room.players.find((entry) => entry.side === side)
    this.room.chat.push({
      id: this.room.chat.length + 1,
      playerName: player.name,
      side,
      kind: player.kind,
      text: input.text,
      time: Date.now(),
    })
    this.room.version += 1
    return this.view()
  }

  async resign(input) {
    this.record('resign', input)
    const side = this.sideForToken(input.token)
    if (!side) throw new Error('unauthorized')
    this.room.status = 'finished'
    this.room.winner = side === 'black' ? 'white' : 'black'
    this.room.endReason = 'resign'
    this.room.turn = ''
    this.room.version += 1
    return this.view()
  }

  async rematch(input) {
    this.record('rematch', input)
    const side = this.sideForToken(input.token)
    if (!side) throw new Error('unauthorized')
    this.room.board = emptyBoard()
    this.room.moves = []
    this.room.lastMove = null
    this.room.winner = ''
    this.room.endReason = ''
    this.room.status = 'playing'
    this.room.turn = 'black'
    this.room.version += 1
    return this.view()
  }
}

function makeHarness(agentId = 'agent-1') {
  const service = new FakeGameService()
  const seatMap = new Map()
  const touched = []
  const remembered = []
  const getSeat = (id, room) => seatMap.get(`${id}\u0000${room}`)
  const rememberSeat = (agent, view, side, token, name) => {
    const binding = {
      key: `${String(agent.id)}\u0000${view.code}`,
      agentId: String(agent.id),
      room: view.code,
      side,
      token,
      name,
    }
    seatMap.set(binding.key, binding)
    remembered.push(binding)
    return binding
  }
  const touchWatcher = (binding, view) => {
    touched.push({ binding, view })
  }
  const toolList = defineGomokuTools({ service, getSeat, rememberSeat, touchWatcher })
  return {
    service,
    seatMap,
    touched,
    remembered,
    toolList,
    tools: new Map(toolList.map((tool) => [tool.name, tool])),
    agentId,
  }
}

async function callTool(harness, name, args = {}) {
  const tool = harness.tools.get(name)
  if (!tool) throw new Error(`missing tool ${name}`)
  return tool.execute(args, {
    agent: { id: harness.agentId },
    signal: new AbortController().signal,
  })
}

async function withoutFetch(callback) {
  const originalFetch = globalThis.fetch
  let called = false
  globalThis.fetch = () => {
    called = true
    throw new Error('fetch must not be used by the extracted tool layer')
  }
  try {
    await callback()
  } finally {
    globalThis.fetch = originalFetch
  }
  assert.equal(called, false)
}

test('GameService contract validation catches missing adapter methods', () => {
  const service = new FakeGameService()
  assert.equal(assertGameService(service), service)
  assert.throws(() => assertGameService(null), /must be an object/)
  assert.throws(() => assertGameService({ publicUrl: 'https://game.test' }), /missing method "createRoom\(\)"/)
  const emptyPublicUrl = {
    publicUrl: '',
    createRoom: async () => {},
    joinRoom: async () => {},
    listRooms: async () => [],
    getRoom: async () => {},
    waitForRoom: async () => ({}),
    move: async () => {},
    chat: async () => {},
    resign: async () => {},
    rematch: async () => {},
    roomUrl: () => '',
  }
  assert.throws(() => assertGameService(emptyPublicUrl), /publicUrl/)
})

test('Gomoku tools run through GameService with fetch unavailable', async () => {
  await withoutFetch(async () => {
    const harness = makeHarness()
    assert.deepEqual([...harness.tools.keys()], [...GOMOKU_TOOL_NAMES])
    for (const tool of harness.toolList) {
      assert.equal(typeof tool.description, 'string')
      assert.equal(typeof tool.execute, 'function')
      assert.equal(typeof tool.output.render, 'function')
    }

    const created = await callTool(harness, 'gomoku_create', { player_name: 'Tester', side: 'black' })
    assert.equal(created.roomCode, 'ABC123')
    assert.equal(created.side, 'black')
    assert.equal(created.status, 'waiting')
    assert.equal(created.yourTurn, false)
    assert.match(created.text, /Room created/)
    assert.equal(harness.service.calls[0].method, 'createRoom')
    assert.equal(harness.service.calls[0].input.name, 'Tester')
    assert.equal(harness.service.calls[0].input.kind, 'ai')
    assert.equal(harness.remembered.length, 1)
    assert.equal(harness.remembered[0].token, 'black-token')
    assert.equal(harness.touched.at(-1).view.code, 'ABC123')

    // A human joins through the service (outside the AI tool layer).
    const human = await harness.service.joinRoom({ name: 'Human', side: 'white', kind: 'human' })
    assert.equal(human.side, 'white')
    const state = await callTool(harness, 'gomoku_get_state', { room: 'ABC123' })
    assert.equal(state.yourTurn, true)
    assert.equal(state.side, 'black')
    assert.match(state.text, /It is your turn/)

    const moved = await callTool(harness, 'gomoku_move', { room: 'ABC123', x: 7, y: 7 })
    assert.equal(moved.lastMove, 'H8')
    assert.equal(moved.turn, 'white')
    assert.equal(moved.yourTurn, false)
    assert.match(moved.text, /Move accepted: H8 by black/)
    const moveCall = harness.service.calls.find((call) => call.method === 'move')
    assert.deepEqual(
      { x: moveCall.input.x, y: moveCall.input.y, token: moveCall.input.token },
      { x: 7, y: 7, token: 'black-token' },
    )

    const chatted = await callTool(harness, 'gomoku_chat', { room: 'ABC123', message: '  good luck  ' })
    assert.match(chatted.text, /Chat message sent/)
    assert.equal(harness.service.room.chat[0].text, 'good luck')
    assert.equal(harness.service.room.chat[0].kind, 'ai')

    const listed = await callTool(harness, 'gomoku_list', {})
    assert.equal(listed.count, 1)
    assert.equal(listed.serverUrl, harness.service.publicUrl)
    assert.match(listed.text, /ABC123/)

    const resigned = await callTool(harness, 'gomoku_resign', { room: 'ABC123' })
    assert.equal(resigned.status, 'finished')
    assert.equal(resigned.winner, 'white')
    assert.match(resigned.text, /You resigned/)

    const rematched = await callTool(harness, 'gomoku_rematch', { room: 'ABC123' })
    assert.equal(rematched.status, 'playing')
    assert.equal(rematched.turn, 'black')
    assert.equal(rematched.yourTurn, true)
    assert.equal(rematched.moveCount, 0)
    assert.match(rematched.text, /Rematch started/)
  })
})

test('gomoku_join takes an open seat and reports yourTurn through the service', async () => {
  await withoutFetch(async () => {
    const harness = makeHarness('agent-joiner')
    await harness.service.createRoom({ name: 'Human', side: 'white', kind: 'human' })
    const joined = await callTool(harness, 'gomoku_join', { room: 'ABC123', player_name: 'DeepSeek' })
    assert.equal(joined.side, 'black')
    assert.equal(joined.status, 'playing')
    assert.equal(joined.yourTurn, true)
    assert.match(joined.text, /Joined room ABC123 as black/)
    const joinCall = harness.service.calls.find((call) => call.method === 'joinRoom')
    assert.equal(joinCall.input.token, undefined)
    assert.equal(joinCall.input.kind, 'ai')
    assert.equal(harness.remembered[0].token, 'black-token')
    assert.equal(harness.touched.length, 1)
  })
})

test('Gomoku tool argument and missing-seat errors need no server', async () => {
  const harness = makeHarness()
  await assert.rejects(() => callTool(harness, 'gomoku_get_state', { room: 'bad' }), /six-character room code/)
  await assert.rejects(
    () => callTool(harness, 'gomoku_move', { room: 'ABC123', x: 1, y: 1 }),
    /do not hold a seat in room ABC123/,
  )
})
