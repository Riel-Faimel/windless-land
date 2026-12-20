import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import net from 'node:net'
import { apply } from '../plugin/index.js'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const SERVER_BINARY = join(ROOT, 'plugin', 'bin', process.platform === 'win32' ? 'yam-server.exe' : 'yam-server')
// Keep test state inside the workspace: some sandboxed launches let Node write
// its own OS temp directory but deny the spawned game server the same access.
const TEST_TMP = join(ROOT, '.cache', 'plugin-tests')
mkdirSync(TEST_TMP, { recursive: true })
const ALL_TOOLS = [
  'gomoku_chat',
  'gomoku_create',
  'gomoku_get_state',
  'gomoku_join',
  'gomoku_list',
  'gomoku_move',
  'gomoku_rematch',
  'gomoku_resign',
]

function sleep(ms) {
  return new Promise((resolvePromise) => setTimeout(resolvePromise, ms))
}

function getFreePort() {
  return new Promise((resolvePromise, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : null
      server.close((error) => (error ? reject(error) : resolvePromise(port)))
    })
  })
}

async function waitFor(predicate, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const value = await predicate()
    if (value) return value
    await sleep(50)
  }
  throw new Error(`Timed out waiting for ${label}`)
}

async function humanApi(baseUrl, method, path, options = {}) {
  const headers = { Accept: 'application/json' }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  if (options.token) headers.Authorization = `Bearer ${options.token}`
  const response = await fetch(`${baseUrl}${path}`, {
    method,
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  })
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const error = new Error(payload?.error?.message || `HTTP ${response.status}`)
    error.code = payload?.error?.code
    error.status = response.status
    throw error
  }
  return payload
}

async function createHarness(options = {}) {
  const port = options.port ?? await getFreePort()
  const dataDir = options.dataDir ?? mkdtempSync(join(TEST_TMP, 'run-'))
  const ownsDataDir = !options.dataDir
  const tools = new Map()
  const listeners = new Map()
  const cleanupList = []
  const agents = new Map()
  let disposed = false

  function emit(event, payload) {
    for (const listener of listeners.get(event) || []) listener(payload)
  }

  const ctx = {
    tools: {
      register(definition) {
        if (tools.has(definition.name)) throw new Error(`duplicate tool ${definition.name}`)
        tools.set(definition.name, definition)
        return () => tools.delete(definition.name)
      },
    },
    effect(callback) {
      const cleanup = callback()
      if (typeof cleanup === 'function') cleanupList.push(cleanup)
      return () => {}
    },
    on(event, listener) {
      const list = listeners.get(event) || []
      list.push(listener)
      listeners.set(event, list)
      return () => {
        const index = list.indexOf(listener)
        if (index >= 0) list.splice(index, 1)
      }
    },
    agents: {
      get(id) {
        return agents.get(String(id))
      },
      list() {
        return [...agents.values()]
      },
    },
  }

  apply(ctx, {
    port,
    dataDir,
    bind: '127.0.0.1',
    autoStart: true,
    notify: options.notify !== false,
    serverPath: options.serverPath ?? SERVER_BINARY,
  })

  const baseUrl = `http://127.0.0.1:${port}`

  await waitFor(async () => {
    try {
      const response = await fetch(`${baseUrl}/healthz`, { signal: AbortSignal.timeout(600) })
      if (!response.ok) return false
      const body = await response.json().catch(() => null)
      return Boolean(body && body.name === 'yam-gomoku')
    } catch (error) {
      return false
    }
  }, 10000, 'test server to become ready')

  const harness = {
    port,
    dataDir,
    baseUrl,
    tools,
    addAgent(id) {
      const agent = {
        id,
        followups: [],
        inbox: {
          nextTurn: [],
          nextStep: [],
          remove(messageId) {
            for (const list of [this.nextTurn, this.nextStep]) {
              const index = list.findIndex((message) => message.id === messageId)
              if (index >= 0) {
                list.splice(index, 1)
                return true
              }
            }
            return false
          },
        },
        followup(message) {
          this.followups.push(message)
          this.inbox.nextTurn.push(message)
        },
      }
      agents.set(id, agent)
      emit('agent/created', { agent, source: 'startup' })
      return agent
    },
    removeAgent(id) {
      const agent = agents.get(id)
      if (!agent) return
      agents.delete(id)
      emit('agent/disposed', { agent })
    },
    async call(agentId, toolName, args = {}) {
      const tool = tools.get(toolName)
      if (!tool) throw new Error(`unknown tool ${toolName}`)
      const agent = agents.get(agentId)
      if (!agent) throw new Error(`unknown agent ${agentId}`)
      return tool.execute(args, { agent, signal: new AbortController().signal })
    },
    async dispose() {
      if (disposed) return
      disposed = true
      for (const cleanup of [...cleanupList].reverse()) {
        try {
          cleanup()
        } catch (error) {
          // Test cleanup is best-effort.
        }
      }
      const deadline = Date.now() + 5000
      while (Date.now() < deadline) {
        try {
          const response = await fetch(`${baseUrl}/healthz`, { signal: AbortSignal.timeout(400) })
          if (!response.ok) break
          await response.arrayBuffer().catch(() => {})
        } catch (error) {
          break
        }
        await sleep(100)
      }
      if (ownsDataDir) {
        try {
          rmSync(dataDir, { recursive: true, force: true })
        } catch (error) {
          // A still-closing process may hold files briefly; the temp directory is disposable.
        }
      }
    },
  }
  return harness
}

test('registers all eight tools and lists an empty server', async () => {
  const harness = await createHarness()
  try {
    assert.deepEqual([...harness.tools.keys()].sort(), ALL_TOOLS)
    for (const [toolName, tool] of harness.tools) {
      assert.equal(typeof tool.description, 'string', `${toolName} description`)
      assert.ok(tool.description.length > 30, `${toolName} description is too short`)
      assert.equal(tool.parameters.type, 'object', `${toolName} parameters`)
      assert.equal(typeof tool.execute, 'function', `${toolName} execute`)
      assert.equal(typeof tool.output.render, 'function', `${toolName} render`)
    }
    const rendered = harness.tools.get('gomoku_create').output.render({}, { text: 'hello' })
    assert.deepEqual(rendered, [{ type: 'text', text: 'hello' }])

    harness.addAgent('ai-1')
    const listed = await harness.call('ai-1', 'gomoku_list', {})
    assert.equal(listed.count, 0)
    assert.match(listed.text, /No rooms match/)
    assert.equal(listed.serverUrl, harness.baseUrl)
  } finally {
    await harness.dispose()
  }
})

test('AI tools play a full game against a simulated human', async () => {
  const harness = await createHarness()
  try {
    const agent = harness.addAgent('ai-1')
    const created = await harness.call('ai-1', 'gomoku_create', { player_name: 'DeepSeek', side: 'black' })
    assert.equal(created.side, 'black')
    assert.equal(created.status, 'waiting')
    assert.equal(created.yourTurn, false)
    assert.equal(created.url, `${harness.baseUrl}/?room=${created.roomCode}`)
    assert.match(created.text, /Room created/)
    assert.match(created.text, new RegExp(`Room ${created.roomCode}`))
    const code = created.roomCode

    const listed = await harness.call('ai-1', 'gomoku_list', {})
    assert.equal(listed.count, 1)
    assert.match(listed.text, new RegExp(code))
    assert.match(listed.text, new RegExp(`\\(you: black\\)`))

    const joined = await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/join`, {
      body: { name: 'Alice', kind: 'human' },
    })
    assert.equal(joined.side, 'white')
    assert.equal(joined.room.status, 'playing')
    const humanToken = joined.token

    await waitFor(() => agent.followups.length >= 1, 6000, 'AI turn notification after human joins')
    const nudge = agent.followups[0]
    assert.equal(nudge.role, 'user')
    assert.equal(nudge.source.kind, 'yam-gomoku')
    assert.equal(nudge.content[0].type, 'text')
    assert.match(nudge.content[0].text, new RegExp(code))
    assert.match(nudge.content[0].text, /It is your turn/)
    assert.match(nudge.content[0].text, /gomoku_move/)
    assert.match(nudge.content[0].text, /Board \(columns A-O/)
    assert.equal(agent.inbox.nextTurn.length, 1)

    let state = await harness.call('ai-1', 'gomoku_get_state', { room: code })
    assert.equal(state.yourTurn, true)
    assert.equal(state.side, 'black')
    assert.equal(state.status, 'playing')
    assert.match(state.text, /It is your turn/)
    assert.equal(agent.inbox.nextTurn.length, 1, 'reading state while it is your turn keeps the turn reminder')

    const moved = await harness.call('ai-1', 'gomoku_move', { room: code, x: 7, y: 7 })
    assert.equal(moved.lastMove, 'H8')
    assert.equal(agent.inbox.nextTurn.length, 0, 'moving supersedes the turn reminder')
    assert.equal(moved.turn, 'white')
    assert.equal(moved.yourTurn, false)
    const afterMoveNudges = agent.followups.length
    await sleep(350)
    assert.equal(agent.followups.length, afterMoveNudges, 'AI must not be woken by its own move')

    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_move', { room: code, x: 8, y: 7 }),
      /Hint: Wait for your turn/,
    )

    await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/move`, {
      token: humanToken,
      body: { x: 0, y: 0 },
    })
    await waitFor(() => agent.followups.length > afterMoveNudges, 6000, 'turn notification after human A1')

    const rounds = [
      { ai: [8, 7], human: [0, 1] },
      { ai: [9, 7], human: [0, 2] },
      { ai: [10, 7], human: [0, 3] },
    ]
    for (const round of rounds) {
      const before = agent.followups.length
      const response = await harness.call('ai-1', 'gomoku_move', { room: code, x: round.ai[0], y: round.ai[1] })
      assert.equal(response.status, 'playing')
      assert.equal(response.turn, 'white')
      await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/move`, {
        token: humanToken,
        body: { x: round.human[0], y: round.human[1] },
      })
      await waitFor(() => agent.followups.length > before, 6000, `turn notification after human move ${round.human}`)
    }

    const finalMove = await harness.call('ai-1', 'gomoku_move', { room: code, x: 11, y: 7 })
    assert.equal(finalMove.status, 'finished')
    assert.equal(finalMove.winner, 'black')
    assert.equal(finalMove.endReason, 'five')
    assert.equal(finalMove.yourTurn, false)
    assert.match(finalMove.text, /you win/i)
    assert.match(finalMove.text, /Game over/)

    await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/chat`, {
      token: humanToken,
      body: { text: 'GG' },
    })
    const chatted = await harness.call('ai-1', 'gomoku_get_state', { room: code })
    assert.match(chatted.text, /GG/)
    const sent = await harness.call('ai-1', 'gomoku_chat', { room: code, message: 'Good game!' })
    assert.match(sent.text, /Chat message sent/)
    const rawRoom = await humanApi(harness.baseUrl, 'GET', `/api/rooms/${code}`)
    assert.equal(rawRoom.room.chat.length, 2)
    assert.equal(rawRoom.room.chat[1].text, 'Good game!')
    assert.equal(rawRoom.room.chat[1].kind, 'ai')

    const rematch = await harness.call('ai-1', 'gomoku_rematch', { room: code })
    assert.equal(rematch.status, 'playing')
    assert.equal(rematch.turn, 'black')
    assert.equal(rematch.yourTurn, true)
    assert.equal(rematch.moveCount, 0)
    assert.match(rematch.text, /Rematch started/)
    assert.equal(agent.inbox.nextTurn.length, 1, 'rematching as black queues a turn reminder')
    assert.match(agent.inbox.nextTurn[0].content[0].text, /It is your turn/)
    const rematchMove = await harness.call('ai-1', 'gomoku_move', { room: code, x: 7, y: 7 })
    assert.equal(rematchMove.turn, 'white')
    assert.equal(agent.inbox.nextTurn.length, 0, 'the rematch reminder is cleared by the move')
  } finally {
    await harness.dispose()
  }
})

test('joining as black while the human is white queues a reminder that a same-turn move clears', async () => {
  const harness = await createHarness()
  try {
    const agent = harness.addAgent('ai-black')
    const human = await humanApi(harness.baseUrl, 'POST', '/api/rooms', {
      body: { name: 'White', side: 'white', kind: 'human' },
    })
    const code = human.room.code
    const joined = await harness.call('ai-black', 'gomoku_join', {
      room: code,
      player_name: 'DeepSeek',
      side: 'black',
    })
    assert.equal(joined.side, 'black')
    assert.equal(joined.yourTurn, true)
    assert.equal(joined.status, 'playing')
    assert.equal(agent.followups.length, 1)
    assert.equal(agent.inbox.nextTurn.length, 1)
    assert.equal(agent.followups[0].source.kind, 'yam-gomoku')
    assert.match(agent.followups[0].content[0].text, /It is your turn/)
    const moved = await harness.call('ai-black', 'gomoku_move', { room: code, x: 7, y: 7 })
    assert.equal(moved.turn, 'white')
    assert.equal(agent.inbox.nextTurn.length, 0)
  } finally {
    await harness.dispose()
  }
})

test('a stale finish notice is cleared when the human rematches on the AI off-turn', async () => {
  const harness = await createHarness()
  try {
    const agent = harness.addAgent('ai-white')
    const created = await harness.call('ai-white', 'gomoku_create', {
      side: 'white',
      player_name: 'DeepSeek',
    })
    const code = created.roomCode
    const joined = await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/join`, {
      body: { name: 'Black', kind: 'human' },
    })
    assert.equal(joined.side, 'black')
    const humanToken = joined.token

    await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/move`, {
      token: humanToken,
      body: { x: 7, y: 7 },
    })
    await waitFor(() => agent.followups.length >= 1, 6000, 'AI turn notification')
    const resigned = await harness.call('ai-white', 'gomoku_resign', { room: code })
    assert.equal(resigned.status, 'finished')
    assert.equal(resigned.winner, 'black')

    await sleep(200)
    await harness.call('ai-white', 'gomoku_get_state', { room: code })
    await sleep(100)
    assert.equal(agent.inbox.nextTurn.length, 0)

    // Simulate the kind of finish notice a busy AI could still have queued.
    agent.inbox.nextTurn.push({
      id: 'stale-finish-notice',
      role: 'user',
      content: [{ type: 'text', text: `[Yam Gomoku][room:${code}][v:1] You won the Gomoku game in room ${code}.` }],
      source: { kind: 'yam-gomoku' },
    })
    assert.equal(agent.inbox.nextTurn.length, 1)

    const rematch = await humanApi(harness.baseUrl, 'POST', `/api/rooms/${code}/rematch`, {
      token: humanToken,
    })
    assert.equal(rematch.room.status, 'playing')
    assert.equal(rematch.room.turn, 'black')
    await waitFor(() => agent.inbox.nextTurn.length === 0, 6000, 'stale finish notification to be cleared')
    assert.equal(agent.inbox.nextTurn.length, 0, 'white moves second, so rematch queues no new reminder')
  } finally {
    await harness.dispose()
  }
})

test('saved seats survive a plugin reload and wake the AI after a human move', async () => {
  const dataDir = mkdtempSync(join(TEST_TMP, 'persist-'))
  const agentId = 'resume-agent'
  let first = null
  let second = null
  try {
    first = await createHarness({ dataDir })
    const agent = first.addAgent(agentId)
    const created = await first.call(agentId, 'gomoku_create', { side: 'black' })
    const code = created.roomCode
    const joined = await humanApi(first.baseUrl, 'POST', `/api/rooms/${code}/join`, {
      body: { name: 'Bob', kind: 'human' },
    })
    const humanToken = joined.token
    await waitFor(() => agent.followups.length >= 1, 6000, 'initial turn notification')
    const moved = await first.call(agentId, 'gomoku_move', { room: code, x: 7, y: 7 })
    assert.equal(moved.turn, 'white')
    await first.dispose()
    first = null

    second = await createHarness({ dataDir })
    const resumedAgent = second.addAgent(agentId)
    await sleep(500)
    assert.equal(resumedAgent.followups.length, 0, 'a resumed game on the human turn should not wake the AI')

    const humanMove = await humanApi(second.baseUrl, 'POST', `/api/rooms/${code}/move`, {
      token: humanToken,
      body: { x: 0, y: 0 },
    })
    assert.equal(humanMove.room.turn, 'black')
    await waitFor(() => resumedAgent.followups.length >= 1, 6000, 'resumed turn notification')
    const nudge = resumedAgent.followups[0]
    assert.match(nudge.content[0].text, new RegExp(code))
    assert.match(nudge.content[0].text, /It is your turn/)

    const aiMove = await second.call(agentId, 'gomoku_move', { room: code, x: 8, y: 7 })
    assert.equal(aiMove.lastMove, 'I8')
    assert.equal(aiMove.turn, 'white')
  } finally {
    if (first) await first.dispose()
    if (second) await second.dispose()
    try {
      rmSync(dataDir, { recursive: true, force: true })
    } catch (error) {
      // Best-effort cleanup of the shared temp directory.
    }
  }
})

test('validates arguments and reports server errors with hints', async () => {
  const harness = await createHarness()
  try {
    harness.addAgent('ai-1')
    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_get_state', { room: 'bad' }),
      /six-character room code/,
    )
    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_create', { player_name: 'x'.repeat(25) }),
      /at most 24 characters/,
    )
    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_get_state', { room: 'ABC123' }),
      /Hint: Check the six-character room code/,
    )
    const created = await harness.call('ai-1', 'gomoku_create', {})
    assert.equal(created.side, 'black')
    assert.match(created.text, /DeepSeek/)
    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_move', { room: created.roomCode, x: 15, y: 0 }),
      /between 0 and 14/,
    )
    await assert.rejects(
      () => harness.call('ai-1', 'gomoku_move', { room: created.roomCode, x: 1, y: 1 }),
      /Hint: The opponent has not joined yet/,
    )
  } finally {
    await harness.dispose()
  }
})
