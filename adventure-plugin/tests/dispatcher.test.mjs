import test from 'node:test'
import assert from 'node:assert/strict'
import { AdventureEventDispatcher } from '../lib/adventure-event-dispatcher.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'

function stateAt({ human = { x: 2, y: 0 }, companion = { x: 0, y: 0 } } = {}) {
  return {
    revision: 7,
    radius: 2,
    human: { ...human },
    companion: { name: 'DeepSeek', ...companion },
  }
}

function humanEnteredEvent() {
  return {
    radius: 2,
    human: {
      from: { x: 5, y: 0 },
      to: { x: 2, y: 0 },
      insideBefore: false,
      insideAfter: true,
    },
    terrainChanges: [],
  }
}

function humanMovedEvent() {
  return {
    radius: 2,
    human: {
      from: { x: 2, y: 0 },
      to: { x: 2, y: 1 },
      insideBefore: true,
      insideAfter: true,
    },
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
      const companion = { ...state.companion }
      let moved = 0
      for (let i = 0; i < input.steps; i += 1) {
        const nextX = companion.x + input.dx
        const nextY = companion.y + input.dy
        if (nextX === state.human.x && nextY === state.human.y) break
        companion.x = nextX
        companion.y = nextY
        moved += 1
      }
      state.companion = companion
      return { result: { moved, blocked: moved < input.steps ? 'human' : null }, state }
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

test('default policy ignores routine movement and notifies on entry', async () => {
  const { dispatcher, service, notifications } = makeDispatcher()

  await dispatcher.handle('agent-1', humanMovedEvent(), stateAt())
  assert.equal(notifications.length, 0)
  assert.equal(service.calls.length, 0)

  await dispatcher.handle('agent-1', humanEnteredEvent(), stateAt())
  assert.equal(notifications.length, 1)
  assert.equal(notifications[0].agentId, 'agent-1')
  assert.deepEqual(notifications[0].events.map((entry) => entry.type), ['human_entered'])
  assert.equal(notifications[0].events[0].level, 2)
  assert.equal(service.calls.length, 0)
})

test('fixed say action speaks locally and suppresses waking the agent', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { human_entered: { action: 'say', text: '欢迎回来', cooldownMs: 5000 } },
  })
  let now = 1000
  const { dispatcher, service, notifications } = makeDispatcher({ policy, now: () => now })

  await dispatcher.handle('agent-1', humanEnteredEvent(), stateAt())
  assert.equal(notifications.length, 0)
  assert.deepEqual(service.calls, [{ type: 'say', text: '欢迎回来' }])

  now = 3000
  await dispatcher.handle('agent-1', humanEnteredEvent(), stateAt())
  assert.equal(service.calls.length, 1)

  now = 7000
  await dispatcher.handle('agent-1', humanEnteredEvent(), stateAt())
  assert.equal(service.calls.length, 2)
})

test('explicit notify action wakes even for a low-level event', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { human_moved: { level: 0, action: 'notify' } },
  })
  const { dispatcher, notifications } = makeDispatcher({ policy })
  await dispatcher.handle('agent-1', humanMovedEvent(), stateAt())
  assert.equal(notifications.length, 1)
  assert.equal(notifications[0].events[0].type, 'human_moved')
  assert.equal(notifications[0].events[0].level, 0)
})

test('fixed actions carry the bound world and cooldowns are world scoped', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { human_entered: { action: 'say', text: 'Welcome', cooldownMs: 5000 } },
  })
  const state = { ...stateAt(), worldId: 'world-7', worldName: 'test world' }
  const { dispatcher, service } = makeDispatcher({ policy, state })

  await dispatcher.handle('agent-1', humanEnteredEvent(), state)
  assert.equal(service.calls.length, 1)
  assert.equal(service.calls[0].expectedWorldId, 'world-7')

  await dispatcher.handle('agent-1', humanEnteredEvent(), { ...state, worldId: 'world-8' })
  assert.equal(service.calls.length, 2)
  assert.equal(service.calls[1].expectedWorldId, 'world-8')

  await dispatcher.handle('agent-1', humanEnteredEvent(), state)
  assert.equal(service.calls.length, 2)
})

test('fixed follow action moves the companion locally and passes the latest state', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: {
      human_moved: { action: 'follow' },
      terrain_changed: { action: 'notify' },
    },
  })
  const state = stateAt({ human: { x: 3, y: 0 }, companion: { x: 0, y: 0 } })
  const { dispatcher, service, notifications } = makeDispatcher({ policy, state })
  const event = humanMovedEvent()
  event.terrainChanges = [{ x: 1, y: 1, from: {}, to: {} }]

  await dispatcher.handle('agent-1', event, state)
  assert.equal(notifications.length, 1)
  assert.deepEqual(notifications[0].events.map((entry) => entry.type), ['terrain_changed'])
  assert.equal(notifications[0].state.companion.x, 2)
  assert.ok(service.calls.some((call) => call.type === 'move'))
})
