import test from 'node:test'
import assert from 'node:assert/strict'
import { assertAdventureService } from '../lib/game-service.js'
import { ADVENTURE_TOOL_NAMES, defineAdventureTools } from '../lib/adventure-tools.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import { formatMoveResult } from '../lib/adventure-format.js'

function baseState(overrides = {}) {
  return {
    worldId: 'world-7',
    worldName: 'test world',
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
    boundWorldId: 'world-7',
    controllerWorldOk: true,
    state: baseState(),
    moveResult: { moved: 1, blocked: null },
  }
  harness.policy = defaultPolicy()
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
  const eventPolicy = {
    getPolicy: () => harness.policy,
    updatePolicy: (patch) => {
      harness.policy = applyPolicyPatch(harness.policy, patch)
      return harness.policy
    },
    isController: (agentId) => agentId === harness.agentId && harness.controllerWorldOk,
  }
  harness.tools = new Map(
    defineAdventureTools({
      service: harness.service,
      bindAgent: (agentId, state) => harness.bindings.push({ agentId, state }),
      observeState: (agentId, state) => harness.observations.push({ agentId, state }),
      getBoundWorldId: (agentId) => agentId === harness.agentId ? harness.boundWorldId : null,
      eventPolicy,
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
  const withObserve = { ...valid, observe: async () => {} }
  assert.equal(assertAdventureService(withObserve), withObserve)
  assert.throws(() => assertAdventureService(null), /must be an object/)
  assert.throws(() => assertAdventureService({ getState: async () => {} }), /missing method "join\(\)"/)
  assert.throws(
    () => assertAdventureService({ ...valid, observe: 'not-a-function' }),
    /observe must be a function/,
  )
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

test('adventure_get_state renders both actors, direction, world identity and map', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_get_state')
  assert.match(result.text, /^Adventure world "test world" \[worldId world-7\] · seed "test-seed"/)
  assert.match(result.text, /You \(DeepSeek\) are at \(1, 0\)\. The human is at \(0, 0\), 1 tile west \(dx=-1, dy=0\)\./)
  assert.match(result.text, /A=you, H=human, \.=walkable, #=blocked/)
  assert.ok(result.text.split('\n').includes('.........HA..........'))
  assert.equal(harness.calls[0][0], 'getState')
  assert.equal(harness.calls[0][1].expectedWorldId, 'world-7')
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
  assert.match(result.text, /Adventure world "test world" \[worldId world-7\] · seed "test-seed"/)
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

test('adventure_join refuses a server that does not identify its world', async () => {
  const harness = makeHarness()
  harness.state = baseState({ worldId: undefined })
  await assert.rejects(
    () => callTool(harness, 'adventure_join'),
    /did not provide a worldId/,
  )
  assert.equal(harness.bindings.length, 0)
})

test('adventure_move forwards validated movement and renders the result', async () => {
  const harness = makeHarness()
  harness.moveResult = { moved: 2, blocked: null }
  const result = await callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 2 })
  assert.match(result.text, /^Moved 2 tiles east\./)
  assert.equal(harness.calls[0][0], 'move')
  assert.equal(harness.calls[0][1].expectedWorldId, 'world-7')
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
  assert.equal(harness.calls[0][1].expectedWorldId, 'world-7')
  assert.equal(harness.observations.length, 0)

  await assert.rejects(() => callTool(harness, 'adventure_say', { message: '   ' }), /must not be empty/)
  await assert.rejects(() => callTool(harness, 'adventure_say', { message: 'x'.repeat(161) }), /at most 160/)
})

test('adventure_event_policy reads and updates the companion-wide policy', async () => {
  const harness = makeHarness()
  const initial = await callTool(harness, 'adventure_event_policy')
  assert.match(initial.text, /Adventure event policy:/)
  assert.match(initial.text, /wakeAt=2/)
  assert.match(initial.text, /human_moved: level=1, action=default/)

  const updated = await callTool(harness, 'adventure_event_policy', {
    wakeAt: 1,
    rules: {
      human_moved: { level: 2, action: 'say', text: 'follow me', cooldownMs: 1000 },
      human_entered: { action: 'follow' },
    },
  })
  assert.match(updated.text, /Updated the Adventure event policy/)
  assert.match(updated.text, /wakeAt=1/)
  assert.match(updated.text, /human_moved: level=2, action=say "follow me", cooldownMs=1000/)
  assert.match(updated.text, /human_entered: level=2, action=follow/)
  assert.equal(harness.policy.wakeAt, 1)
  assert.equal(harness.policy.events.human_moved.level, 2)

  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { wakeAt: 0 }, 'other-agent'),
    /Only the agent currently bound/,
  )
  harness.controllerWorldOk = false
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy'),
    /Only the agent currently bound/,
  )
  harness.controllerWorldOk = true
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { rules: { human_entered: { action: 'say' } } }),
    /say text must be a string/,
  )

  const reset = await callTool(harness, 'adventure_event_policy', { reset: true })
  assert.match(reset.text, /wakeAt=2/)
  assert.equal(harness.policy.events.human_moved.level, 1)
})

test('control tools require a bound world and reject a different running world', async () => {
  const harness = makeHarness()
  harness.boundWorldId = null
  await assert.rejects(
    () => callTool(harness, 'adventure_move', { dx: 1, dy: 0 }),
    /not bound to a world/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_say', { message: 'hi' }),
    /not bound to a world/,
  )
  const readOnly = await callTool(harness, 'adventure_get_state')
  assert.match(readOnly.text, /Adventure world "test world"/)

  harness.boundWorldId = 'old-world'
  harness.state = baseState({ worldId: 'new-world', worldName: 'new land' })
  await assert.rejects(
    () => callTool(harness, 'adventure_get_state'),
    /bound to world old-world.*running world is new land \(new-world\).*adventure_join/s,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_move', { dx: 1, dy: 0 }),
    /bound to world old-world/,
  )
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
