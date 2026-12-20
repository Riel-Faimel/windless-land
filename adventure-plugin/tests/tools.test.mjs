import test from 'node:test'
import assert from 'node:assert/strict'
import { assertAdventureService } from '../lib/game-service.js'
import { ADVENTURE_TOOL_NAMES, defineAdventureTools } from '../lib/adventure-tools.js'
import { formatMoveResult } from '../lib/adventure-format.js'

function baseState(overrides = {}) {
  return {
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    human: { x: 0, y: 0, steps: 4, chunkX: 0, chunkY: 0 },
    companion: { name: 'DeepSeek', x: 1, y: 0, steps: 0, chunkX: 0, chunkY: 0 },
    humanOffset: { dx: -1, dy: 0 },
    view: {
      x0: -9,
      y0: -5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(0)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(true)),
    },
    ...overrides,
  }
}

function makeHarness() {
  const harness = {
    calls: [],
    bindings: [],
    observations: [],
    agentId: 'test-agent',
    state: baseState(),
    moveResult: { moved: 1, blocked: null },
  }
  harness.service = {
    async getState(input) {
      harness.calls.push(['getState', input])
      return harness.state
    },
    async join(input) {
      harness.calls.push(['join', input])
      return { created: harness.created ?? true, companion: harness.state.companion, state: harness.state }
    },
    async move(input) {
      harness.calls.push(['move', input])
      return { result: harness.moveResult, state: harness.state }
    },
    async say(input) {
      harness.calls.push(['say', input])
      return { text: input.text }
    },
  }
  harness.tools = new Map(
    defineAdventureTools({
      service: harness.service,
      bindAgent: (agentId, state) => harness.bindings.push({ agentId, state }),
      observeState: (agentId, state) => harness.observations.push({ agentId, state }),
    }).map((tool) => [tool.name, tool]),
  )
  return harness
}

async function callTool(harness, name, args = {}, agentId = harness.agentId) {
  const tool = harness.tools.get(name)
  if (!tool) throw new Error(`missing tool ${name}`)
  const exec = { signal: new AbortController().signal }
  if (agentId) exec.agent = { id: agentId }
  return tool.execute(args, exec)
}

test('AdventureService validation catches incomplete adapters', () => {
  const valid = {
    getState: async () => {},
    join: async () => {},
    move: async () => {},
    say: async () => {},
  }
  assert.equal(assertAdventureService(valid), valid)
  assert.throws(() => assertAdventureService(null), /must be an object/)
  assert.throws(() => assertAdventureService({ getState: async () => {} }), /missing method "join\(\)"/)
})

test('Adventure tools register with descriptions and a text output renderer', () => {
  const harness = makeHarness()
  assert.deepEqual([...harness.tools.keys()], [...ADVENTURE_TOOL_NAMES])
  for (const name of ADVENTURE_TOOL_NAMES) {
    const tool = harness.tools.get(name)
    assert.equal(typeof tool.description, 'string')
    assert.equal(typeof tool.execute, 'function')
    assert.equal(typeof tool.output.render, 'function')
    const rendered = tool.output.render({}, { text: 'sample' })
    assert.deepEqual(rendered, [{ type: 'text', text: 'sample' }])
  }
})

test('adventure_get_state renders both actors, direction and map', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_get_state')
  assert.match(result.text, /You \(DeepSeek\) are at \(1, 0\)\. The human is at \(0, 0\), 1 tile west \(dx=-1, dy=0\)\./)
  assert.match(result.text, /A=you, H=human, \.=walkable, #=blocked/)
  assert.ok(result.text.split('\n').includes('.........HA..........'))
  assert.equal(harness.calls[0][0], 'getState')
  assert.equal(harness.bindings.length, 0)
  assert.equal(harness.observations.length, 1)
  assert.equal(harness.observations[0].agentId, 'test-agent')
  assert.equal(harness.observations[0].state, harness.state)
})

test('adventure_get_state handles a game without a companion', async () => {
  const harness = makeHarness()
  harness.state = baseState({
    companion: null,
    humanOffset: null,
    view: {
      x0: -10,
      y0: -5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(0)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(true)),
    },
  })
  const result = await callTool(harness, 'adventure_get_state')
  assert.match(result.text, /You have not joined this game yet\. Call adventure_join/)
  assert.ok(result.text.split('\n').includes('..........H..........'))
})

test('adventure_join calls the service and reports the result', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_join', { name: '同行者' })
  assert.match(result.text, /^Joined the game as DeepSeek\./)
  assert.match(result.text, /Seed|Adventure world · seed "test-seed"/)
  assert.equal(harness.calls[0][0], 'join')
  assert.equal(harness.calls[0][1].name, '同行者')
  assert.equal(harness.bindings.length, 1)
  assert.equal(harness.bindings[0].agentId, 'test-agent')
  assert.equal(harness.bindings[0].state, harness.state)

  harness.created = false
  const again = await callTool(harness, 'adventure_join')
  assert.match(again.text, /^Already in the game as DeepSeek\./)
  assert.equal(harness.bindings.length, 2)
})

test('adventure_move forwards validated movement and renders the result', async () => {
  const harness = makeHarness()
  harness.moveResult = { moved: 2, blocked: null }
  const result = await callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 2 })
  assert.match(result.text, /^Moved 2 tiles east\./)
  assert.equal(harness.calls[0][0], 'move')
  assert.deepEqual(
    { dx: harness.calls[0][1].dx, dy: harness.calls[0][1].dy, steps: harness.calls[0][1].steps },
    { dx: 1, dy: 0, steps: 2 },
  )
  assert.equal(harness.observations.length, 1)
  assert.equal(harness.observations[0].agentId, 'test-agent')
  assert.equal(harness.observations[0].state, harness.state)

  harness.moveResult = { moved: 1, blocked: 'human' }
  const stopped = await callTool(harness, 'adventure_move', { dx: 0, dy: 1, steps: 2 })
  assert.match(stopped.text, /^Moved 1 tile south\. Then stopped: the human is in the way\./)

  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 2, dy: 0 }), /dx must be between/)
  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 0, dy: 0 }), /cannot both be zero/)
  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 0 }), /steps must be between/)
  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 31 }), /steps must be between/)
})

test('adventure_say trims and forwards speech and validates length', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_say', { message: '  你好  ' })
  assert.equal(result.text, 'The companion spoke in the game window: "你好"')
  assert.equal(harness.calls[0][0], 'say')
  assert.equal(harness.calls[0][1].text, '你好')
  assert.equal(harness.observations.length, 0)

  await assert.rejects(() => callTool(harness, 'adventure_say', { message: '   ' }), /must not be empty/)
  await assert.rejects(() => callTool(harness, 'adventure_say', { message: 'x'.repeat(161) }), /at most 160/)
})

test('event callbacks are optional when tool execution has no live agent', async () => {
  const harness = makeHarness()
  const join = await callTool(harness, 'adventure_join', {}, null)
  assert.match(join.text, /^Joined the game as DeepSeek\./)
  assert.equal(harness.bindings.length, 0)

  const state = await callTool(harness, 'adventure_get_state', {}, null)
  assert.match(state.text, /You \(DeepSeek\) are at/)
  assert.equal(harness.observations.length, 0)
})

test('move summaries describe blocked and diagonal movement', () => {
  assert.equal(formatMoveResult({ moved: 0, blocked: 'human' }, 1, 0), 'Could not move: the human is in the way.')
  assert.equal(formatMoveResult({ moved: 3, blocked: 'terrain' }, -1, -1), 'Moved 3 tiles northwest. Then stopped: the terrain is blocked.')
  assert.equal(formatMoveResult({ moved: 1, blocked: null }, 0, -1), 'Moved 1 tile north.')
})
