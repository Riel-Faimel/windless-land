import test from 'node:test'
import assert from 'node:assert/strict'
import { AdventureEventDispatcher } from '../lib/adventure-event-dispatcher.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y }
}

function stateAt({
  self = { x: 1, y: 0 },
  others = [actor('human-1', 'human', 'Human', 2, 0)],
  worldId = 'world-7',
} = {}) {
  return {
    worldId,
    worldName: 'test world',
    revision: 7,
    radius: 2,
    selfActorId: 'ai-1',
    self: { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', ...self },
    actors: [
      { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', ...self },
      ...others,
    ],
  }
}

function actorChange(actorId = 'human-1', { from = { x: 5, y: 0 }, to = { x: 2, y: 0 }, insideBefore = false, insideAfter = true } = {}) {
  return {
    actorId,
    actor: actor(actorId, 'human', actorId === 'human-1' ? 'Human' : 'Other', to.x, to.y),
    from,
    to,
    insideBefore,
    insideAfter,
    appeared: false,
    disappeared: false,
  }
}

function enteredEvent(actorId = 'human-1') {
  return { radius: 2, self: { actorId: 'ai-1', x: 1, y: 0 }, actorChanges: [actorChange(actorId)], terrainChanges: [] }
}

function movedEvent(actorId = 'human-1') {
  return {
    radius: 2,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    actorChanges: [actorChange(actorId, {
      from: { x: 2, y: 0 },
      to: { x: 2, y: 1 },
      insideBefore: true,
      insideAfter: true,
    })],
    terrainChanges: [],
  }
}

function makeDispatcher({ state = stateAt(), policy = defaultPolicy(), now = () => 1000 } = {}) {
  const notifications = []
  const service = {
    calls: [],
    async say(input) {
      this.calls.push({ type: 'say', ...input })
      return { text: input.text }
    },
    async move(input) {
      this.calls.push({ type: 'move', ...input })
      const current = { ...state }
      current.self = { ...state.self }
      const target = state.actors.find((a) => a.actorId === 'human-1')
      let moved = 0
      for (let i = 0; i < input.steps; i += 1) {
        const nextX = current.self.x + input.dx
        const nextY = current.self.y + input.dy
        if (target && nextX === target.x && nextY === target.y) break
        current.self.x = nextX
        current.self.y = nextY
        moved += 1
      }
      current.actors = current.actors.map((a) => (a.actorId === 'ai-1' ? current.self : a))
      state.self = current.self
      state.actors = current.actors
      return {
        result: { moved, blockedBy: moved < input.steps ? { kind: 'actor', actorId: 'human-1', name: 'Human' } : null },
        state: current,
      }
    },
  }
  const dispatcher = new AdventureEventDispatcher({
    service,
    getPolicy: () => policy,
    notify: (agentId, events, latestState) => notifications.push({ agentId, events, state: latestState }),
    now,
  })
  return { dispatcher, service, notifications, state, policy }
}

test('default policy ignores routine movement and notifies on actor entry', async () => {
  const { dispatcher, service, notifications } = makeDispatcher()
  await dispatcher.handle('agent-1', movedEvent(), stateAt())
  assert.equal(notifications.length, 0)
  assert.equal(service.calls.length, 0)

  await dispatcher.handle('agent-1', enteredEvent(), stateAt())
  assert.equal(notifications.length, 1)
  assert.equal(notifications[0].agentId, 'agent-1')
  assert.deepEqual(notifications[0].events.map((entry) => entry.type), ['actor_entered'])
  assert.equal(notifications[0].events[0].level, 2)
  assert.equal(notifications[0].events[0].actorId, 'human-1')
})

test('fixed say action speaks locally and suppresses waking the agent', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { actor_entered: { action: 'say', text: '欢迎回来', cooldownMs: 5000 } },
  })
  let now = 1000
  const { dispatcher, service, notifications } = makeDispatcher({ policy, now: () => now })
  await dispatcher.handle('agent-1', enteredEvent(), stateAt())
  assert.equal(notifications.length, 0)
  assert.deepEqual(service.calls, [{ type: 'say', text: '欢迎回来' }])

  now = 3000
  await dispatcher.handle('agent-1', enteredEvent(), stateAt())
  assert.equal(service.calls.length, 1)
  now = 7000
  await dispatcher.handle('agent-1', enteredEvent(), stateAt())
  assert.equal(service.calls.length, 2)
})

test('explicit notify action wakes even for a low-level event', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { actor_moved: { level: 0, action: 'notify' } },
  })
  const { dispatcher, notifications } = makeDispatcher({ policy })
  await dispatcher.handle('agent-1', movedEvent(), stateAt())
  assert.equal(notifications.length, 1)
  assert.equal(notifications[0].events[0].type, 'actor_moved')
  assert.equal(notifications[0].events[0].level, 0)
})

test('cooldowns are scoped by world and actor', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { actor_entered: { action: 'say', text: 'Welcome', cooldownMs: 5000 } },
  })
  const state = stateAt({ worldId: 'world-7' })
  const { dispatcher, service } = makeDispatcher({ policy, state })
  await dispatcher.handle('agent-1', enteredEvent('human-1'), state)
  assert.equal(service.calls.length, 1)
  await dispatcher.handle('agent-1', enteredEvent('human-1'), state)
  assert.equal(service.calls.length, 1)
  await dispatcher.handle('agent-1', enteredEvent('human-2'), state)
  assert.equal(service.calls.length, 2)
  const otherWorld = { ...state, worldId: 'world-8' }
  await dispatcher.handle('agent-1', enteredEvent('human-1'), otherWorld)
  assert.equal(service.calls.length, 3)
})

test('fixed follow action chases the actor involved and passes the latest state', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: {
      actor_entered: { action: 'follow' },
      terrain_changed: { action: 'notify' },
    },
  })
  const state = stateAt({
    self: { x: 0, y: 0 },
    others: [actor('human-1', 'human', 'Human', 2, 0)],
  })
  const { dispatcher, service, notifications } = makeDispatcher({ policy, state })
  const event = {
    radius: 2,
    self: { actorId: 'ai-1', x: 0, y: 0 },
    actorChanges: [actorChange('human-1', {
      from: { x: 3, y: 0 },
      to: { x: 2, y: 0 },
      insideBefore: false,
      insideAfter: true,
    })],
    terrainChanges: [{ x: 1, y: 1, from: {}, to: {} }],
  }

  await dispatcher.handle('agent-1', event, state)
  assert.equal(notifications.length, 1)
  assert.deepEqual(notifications[0].events.map((entry) => entry.type), ['terrain_changed'])
  assert.equal(notifications[0].state.self.x, 1)
  assert.ok(service.calls.some((call) => call.type === 'move'))
})

test('fixed follow falls back to the nearest actor for terrain events', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { terrain_changed: { action: 'follow' } },
  })
  const state = stateAt({
    self: { x: 0, y: 0 },
    others: [actor('human-1', 'human', 'Human', 3, 0)],
  })
  const { dispatcher, service } = makeDispatcher({ policy, state })
  const event = {
    radius: 2,
    self: { actorId: 'ai-1', x: 0, y: 0 },
    actorChanges: [],
    terrainChanges: [{ x: 1, y: 1, from: {}, to: {} }],
  }
  await dispatcher.handle('agent-1', event, state)
  assert.ok(service.calls.some((call) => call.type === 'move'))
})
