import test from 'node:test'
import assert from 'node:assert/strict'
import { assertAdventureService } from '../lib/game-service.js'
import { ADVENTURE_TOOL_NAMES, defineAdventureTools } from '../lib/adventure-tools.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import { formatMoveResult } from '../lib/adventure-format.js'

function baseState(overrides = {}) {
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0, steps: 0, chunkX: 0, chunkY: 0, speech: null }
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    selfActorId: 'ai-1',
    self,
    actors: [
      { actorId: 'human-1', kind: 'human', name: 'Human', x: 0, y: 0, steps: 4, chunkX: 0, chunkY: 0, speech: null },
      self,
    ],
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
    prepares: [],
    logins: [],
    logouts: [],
    observations: [],
    agentId: 'test-agent',
    binding: { worldId: 'world-7', actorId: 'ai-1' },
    controllerWorldOk: true,
    state: baseState(),
    moveResult: { moved: 1, blockedBy: null, generated: 0 },
  }
  harness.policy = defaultPolicy()
  harness.boundService = {
    async getState(input) {
      harness.calls.push(['getState', input])
      return harness.state
    },
    async move(input) {
      harness.calls.push(['move', input])
      return { result: harness.moveResult, state: harness.state }
    },
    async say(input) {
      harness.calls.push(['say', input])
      return { text: input.text }
    },
    async observe(input) {
      harness.calls.push(['observe', input])
      return { observation: harness.state, changed: false, longPoll: true }
    },
  }
  const eventPolicy = {
    getPolicy: () => harness.policy,
    updatePolicy: (_agentId, patch) => {
      harness.policy = applyPolicyPatch(harness.policy, patch)
      return harness.policy
    },
    isController: () => harness.controllerWorldOk,
  }
  harness.tools = new Map(
    defineAdventureTools({
      service: {},
      getServiceFor: () => harness.boundService,
      getBinding: (agentId) => (agentId === harness.agentId ? harness.binding : null),
      prepareAgent: async (agentId) => {
        harness.prepares.push(agentId)
      },
      loginAgent: async (agentId, input) => {
        harness.logins.push({ agentId, input })
        harness.binding = { worldId: 'world-7', actorId: 'ai-1' }
        harness.state = baseState()
        return {
          created: harness.created ?? true,
          actor: harness.state.self,
          state: harness.state,
          worldId: 'world-7',
          worldName: 'test world',
          accountName: input.name,
        }
      },
      logoutAgent: async (agentId) => {
        harness.logouts.push(agentId)
        return { text: 'Logged out for test.' }
      },
      observeState: (agentId, state) => harness.observations.push({ agentId, state }),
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
    worldInfo: async () => {},
    getState: async () => {},
    observe: async () => {},
    registerAccount: async () => {},
    loginAccount: async () => {},
    resumeAccount: async () => {},
    logoutAccount: async () => {},
    heartbeatAccount: async () => {},
    move: async () => {},
    say: async () => {},
  }
  assert.equal(assertAdventureService(valid), valid)
  assert.throws(() => assertAdventureService(null), /must be an object/)
  assert.throws(() => assertAdventureService({ getState: async () => {} }), /missing method "worldInfo\(\)"/)
  assert.throws(
    () => assertAdventureService({ ...valid, observe: 'not-a-function' }),
    /missing method "observe\(\)"/,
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

test('adventure_login calls loginAgent and reports the actor and other actors', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_login', {
    name: '同行者',
    password: 'secret-password',
    joinCode: 'join-code',
  })
  assert.match(result.text, /^Registered account "同行者" and created its AI character "DeepSeek"/)
  assert.match(result.text, /Adventure world "test world" \[worldId world-7\]/)
  assert.ok(result.text.includes('Local view'))
  assert.equal(harness.logins.length, 1)
  assert.equal(harness.logins[0].input.name, '同行者')
  assert.equal(harness.logins[0].input.password, 'secret-password')
  assert.equal(harness.logins[0].input.joinCode, 'join-code')

  harness.created = false
  const again = await callTool(harness, 'adventure_login', { name: '同行者', password: 'secret-password' })
  assert.match(again.text, /^Logged in as account "同行者"; you control "DeepSeek"/)
  assert.equal(harness.logins.length, 2)
  assert.equal(harness.logins[1].input.joinCode, undefined)

  await assert.rejects(
    () => callTool(harness, 'adventure_login', { name: 'x', password: 'abc' }),
    /password must be at least 4 characters/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_login', { name: '', password: 'secret' }),
    /name must be a non-empty string/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_login', { name: 'x', password: 'secret', extra: true }),
    /unknown parameter "extra"/,
  )
})

test('adventure_logout calls logoutAgent and there is no legacy adventure_join tool', async () => {
  const harness = makeHarness()
  assert.equal(harness.tools.has('adventure_join'), false)
  assert.ok(ADVENTURE_TOOL_NAMES.includes('adventure_logout'))
  const result = await callTool(harness, 'adventure_logout')
  assert.equal(result.text, 'Logged out for test.')
  assert.deepEqual(harness.logouts, ['test-agent'])
})

test('adventure_get_state requires binding and lists all actors', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_get_state')
  assert.deepEqual(harness.prepares, ['test-agent'])
  assert.match(result.text, /You \(DeepSeek, ai, id ai-1\) are at \(1, 0\), steps 0\./)
  assert.match(result.text, /Other actors:/)
  assert.match(result.text, /Human \(human, id human-1\) at \(0, 0\), 1 tile west/)
  assert.match(result.text, /A=you, H=other human, C=other AI, \.=walkable, #=blocked/)
  assert.ok(result.text.split('\n').includes('.........HA..........'))
  assert.equal(harness.calls[0][0], 'getState')
  assert.equal(harness.observations.length, 1)
  assert.equal(harness.observations[0].agentId, 'test-agent')

  harness.binding = null
  await assert.rejects(
    () => callTool(harness, 'adventure_get_state'),
    /adventure_login/,
  )
})

test('adventure_move forwards movement and renders generic block reasons', async () => {
  const harness = makeHarness()
  harness.moveResult = { moved: 2, blockedBy: null, generated: 0 }
  const result = await callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 2 })
  assert.match(result.text, /^Moved 2 tiles east\./)
  assert.equal(harness.calls[0][0], 'move')
  assert.deepEqual(
    { dx: harness.calls[0][1].dx, dy: harness.calls[0][1].dy, steps: harness.calls[0][1].steps },
    { dx: 1, dy: 0, steps: 2 },
  )
  assert.equal(harness.observations.length, 1)

  harness.moveResult = {
    moved: 1,
    blockedBy: { kind: 'actor', actorId: 'human-1', name: 'Human' },
    generated: 0,
  }
  const stopped = await callTool(harness, 'adventure_move', { dx: 0, dy: 1, steps: 2 })
  assert.match(stopped.text, /^Moved 1 tile south\. Then stopped: Human \(human-1\) is in the way\./)

  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 2, dy: 0 }), /dx must be between/)
  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 0, dy: 0 }), /cannot both be zero/)
  await assert.rejects(() => callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 31 }), /steps must be between/)
})

test('adventure_say trims speech and requires a binding', async () => {
  const harness = makeHarness()
  const result = await callTool(harness, 'adventure_say', { message: '  你好  ' })
  assert.equal(result.text, 'Your actor spoke in the game window: "你好"')
  assert.equal(harness.calls[0][0], 'say')
  assert.equal(harness.calls[0][1].text, '你好')
  await assert.rejects(() => callTool(harness, 'adventure_say', { message: '   ' }), /must not be empty/)
  await assert.rejects(() => callTool(harness, 'adventure_say', { message: 'x'.repeat(161) }), /at most 160/)
})

test('adventure_event_policy reads and updates an actor-specific policy', async () => {
  const harness = makeHarness()
  const initial = await callTool(harness, 'adventure_event_policy')
  assert.match(initial.text, /Adventure event policy:/)
  assert.match(initial.text, /wakeAt=2/)
  assert.match(initial.text, /actor_moved: level=1, action=default/)

  const updated = await callTool(harness, 'adventure_event_policy', {
    wakeAt: 1,
    rules: {
      actor_moved: { level: 2, action: 'say', text: 'follow me', cooldownMs: 1000 },
      actor_entered: { action: 'follow' },
    },
  })
  assert.match(updated.text, /Updated the Adventure event policy/)
  assert.match(updated.text, /wakeAt=1/)
  assert.match(updated.text, /actor_moved: level=2, action=say "follow me", cooldownMs=1000/)
  assert.equal(harness.policy.wakeAt, 1)

  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { wakeAt: 0 }, 'other-agent'),
    /adventure_login/,
  )
  harness.controllerWorldOk = false
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy'),
    /not visible in the running world/,
  )
  harness.controllerWorldOk = true
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { rules: { actor_entered: { action: 'say' } } }),
    /say text must be a string/,
  )
  const reset = await callTool(harness, 'adventure_event_policy', { reset: true })
  assert.match(reset.text, /wakeAt=2/)
  assert.equal(harness.policy.events.actor_moved.level, 1)
})

test('login requires a live agent context', async () => {
  const harness = makeHarness()
  await assert.rejects(
    () => callTool(harness, 'adventure_login', { name: 'x', password: 'secret' }, null),
    /requires a live agent context/,
  )
})

test('move summaries describe blocked and diagonal movement', () => {
  assert.equal(
    formatMoveResult({ moved: 0, blockedBy: { kind: 'actor', actorId: 'human-1', name: 'Human' } }, 1, 0),
    'Could not move: Human (human-1) is in the way.',
  )
  assert.equal(
    formatMoveResult({ moved: 3, blockedBy: { kind: 'terrain' } }, -1, -1),
    'Moved 3 tiles northwest. Then stopped: the terrain is blocked.',
  )
  assert.equal(formatMoveResult({ moved: 1, blockedBy: null }, 0, -1), 'Moved 1 tile north.')
})
