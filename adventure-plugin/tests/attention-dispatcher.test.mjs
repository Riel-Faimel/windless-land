import test from 'node:test'
import assert from 'node:assert/strict'
import { AdventureEventDispatcher, DEDUPE_WINDOW_MS } from '../lib/adventure-event-dispatcher.js'
import { AdventureEventLogStore } from '../lib/adventure-event-log.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

function stateAt({
  self = { x: 1, y: 0 },
  others = [actor('human-1', 'human', 'Human', 2, 0)],
  worldId = 'world-7',
  revision = 7,
} = {}) {
  const selfActor = actor('ai-1', 'ai', 'DeepSeek', self.x, self.y)
  return {
    worldId,
    worldName: 'test world',
    seed: 'test-seed',
    revision,
    radius: 2,
    selfActorId: 'ai-1',
    self: selfActor,
    actors: [selfActor, ...others],
  }
}

function change(actorId, {
  from = { x: 5, y: 0 },
  to = { x: 2, y: 0 },
  insideBefore = false,
  insideAfter = true,
  appeared = false,
  disappeared = false,
} = {}) {
  return {
    actorId,
    actor: actor(actorId, 'human', actorId === 'human-1' ? 'Human' : actorId, to?.x ?? from.x, to?.y ?? from.y),
    from,
    to,
    insideBefore,
    insideAfter,
    appeared,
    disappeared,
  }
}

function enteredEvent(actorId = 'human-1', options = {}) {
  return {
    radius: 2,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    actorChanges: [change(actorId, { from: options.from ?? { x: 5, y: 0 }, to: options.to ?? { x: 2, y: 0 } })],
    terrainChanges: [],
  }
}

function leftEvent(actorId = 'human-1', options = {}) {
  const from = options.from ?? { x: 2, y: 0 }
  const to = options.to ?? { x: 4, y: 0 }
  return {
    radius: 2,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    actorChanges: [change(actorId, { from, to, insideBefore: true, insideAfter: false, disappeared: true })],
    terrainChanges: [],
  }
}

function movedEvent(actorId = 'human-1', options = {}) {
  const from = options.from ?? { x: 2, y: 0 }
  const to = options.to ?? { x: 2, y: 1 }
  return {
    radius: 2,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    actorChanges: [change(actorId, { from, to, insideBefore: true, insideAfter: true })],
    terrainChanges: [],
  }
}

function terrainEvent(changes, self = { actorId: 'ai-1', x: 1, y: 0 }) {
  return { radius: 2, self, actorChanges: [], terrainChanges: changes }
}

function appearanceChange(x = 2, y = 1, fromTile = 1, toTile = 2) {
  return {
    x,
    y,
    from: { x, y, tile: fromTile, walkable: true },
    to: { x, y, tile: toTile, walkable: true },
  }
}

function walkabilityChange(x = 2, y = 1) {
  return {
    x,
    y,
    from: { x, y, tile: 2, walkable: true },
    to: { x, y, tile: 16, walkable: false },
  }
}

function makeDispatcher({
  policy = defaultPolicy(),
  state = stateAt(),
  eventLog = null,
  now = () => 1000,
} = {}) {
  const notifications = []
  const logs = []
  const ctx = { state }
  const service = {
    calls: [],
    failNextInteract: false,
    interactOutcome: null,
    async say(input) {
      this.calls.push({ type: 'say', ...input })
      return { text: input.text }
    },
    async move(input) {
      this.calls.push({ type: 'move', ...input })
      const current = {
        ...ctx.state,
        self: { ...ctx.state.self },
        actors: ctx.state.actors.map((item) => ({ ...item })),
      }
      let moved = 0
      let blockedBy = null
      for (let index = 0; index < input.steps; index += 1) {
        const nextX = current.self.x + input.dx
        const nextY = current.self.y + input.dy
        const occupant = current.actors.find((item) => (
          item.actorId !== current.self.actorId && item.x === nextX && item.y === nextY
        ))
        if (occupant) {
          blockedBy = { kind: 'actor', actorId: occupant.actorId, name: occupant.name }
          break
        }
        current.self.x = nextX
        current.self.y = nextY
        moved += 1
      }
      current.actors = current.actors.map((item) => (
        item.actorId === current.self.actorId ? { ...current.self } : item
      ))
      if (moved > 0) {
        ctx.state.self = current.self
        ctx.state.actors = current.actors
      }
      return { result: { moved, blockedBy, generated: 0 }, state: current }
    },
    async interact(input) {
      this.calls.push({ type: 'interact', ...input })
      if (this.failNextInteract) {
        this.failNextInteract = false
        throw new Error('interact boom')
      }
      return this.interactOutcome ?? {
        result: { collected: { item: 'flower_cluster', count: 1, source: { kind: 'flower', x: 0, y: 0 } } },
        inventory: {},
        state: ctx.state,
      }
    },
  }
  const dispatcher = new AdventureEventDispatcher({
    service,
    getPolicy: () => policy,
    notify: (agentId, events, latestState) => notifications.push({ agentId, events, state: latestState }),
    eventLog,
    log: (...args) => logs.push(args.join(' ')),
    now,
  })
  return { dispatcher, service, notifications, logs, ctx, policy }
}

function eventsOf(dispatcher, state = stateAt()) {
  return dispatcher.eventLog.query(
    { worldId: state.worldId, actorId: state.self.actorId },
    { limit: 100 },
  ).events
}

test('every semantic event is logged before attention filtering, including low and duplicate ones', async () => {
  let now = 1000
  const { dispatcher, notifications } = makeDispatcher({ now: () => now })
  const state = stateAt()

  await dispatcher.handle('agent-1', movedEvent(), state)
  assert.equal(notifications.length, 0)
  let events = eventsOf(dispatcher, state)
  assert.equal(events.length, 1)
  assert.equal(events[0].type, 'actor_moved')
  assert.equal(events[0].level, 1)
  assert.equal(events[0].levelSource, 'legacy_rule')
  assert.equal(events[0].handling, 'ignore')
  assert.equal(events[0].duplicateOf, null)
  assert.equal(events[0].revision, 7)
  assert.deepEqual(events[0].self, state.self)
  assert.equal(events[0].payload.actorId, 'human-1')
  assert.deepEqual(events[0].payload.from, { x: 2, y: 0 })
  assert.deepEqual(events[0].payload.to, { x: 2, y: 1 })

  await dispatcher.handle('agent-1', enteredEvent(), state)
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 1, 'the duplicate entered event must not notify twice')
  events = eventsOf(dispatcher, state)
  assert.equal(events.length, 3)
  // Newest first: second entered is a duplicate of the first entered.
  assert.equal(events[0].type, 'actor_entered')
  assert.equal(events[0].duplicateOf, events[1].eventId)
  assert.equal(events[0].handling, 'duplicate')
  assert.equal(events[0].level, 2)
  assert.equal(events[1].handling, 'notify')
  assert.equal(events[1].levelSource, 'legacy_rule')

  // Exactly at the end of the 3 second window the same fingerprint is allowed again.
  now += DEDUPE_WINDOW_MS
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 2)
  events = eventsOf(dispatcher, state)
  assert.equal(events.length, 4)
  assert.equal(events[0].duplicateOf, null)
  assert.equal(events[0].eventId, 4)
})

test('the dedupe window slides with duplicate occurrences while duplicateOf stays the original record', async () => {
  let now = 1000
  const { dispatcher, notifications } = makeDispatcher({ now: () => now })
  const state = stateAt()
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 1)
  now = 2500
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 1)
  let events = eventsOf(dispatcher, state)
  assert.equal(events[0].duplicateOf, 1)
  // 3.5s after the original but only 2s after the duplicate: still inside the sliding window.
  now = 4500
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 1)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].duplicateOf, 1)
  // More than 3s after the last occurrence is allowed again.
  now = 7501
  await dispatcher.handle('agent-1', enteredEvent(), state)
  assert.equal(notifications.length, 2)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].duplicateOf, null)
})

test('dedupe ignores revision and actor_left to-position, but not different from/self/world', async () => {
  let now = 1000
  const { dispatcher, notifications } = makeDispatcher({ now: () => now })
  const state = stateAt()
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 3, y: 0 } }), state)
  assert.equal(notifications.length, 1)
  const events1 = eventsOf(dispatcher, state)
  assert.equal(events1[0].type, 'actor_left')
  assert.equal(events1[0].level, 3)

  // Same actor and old position, different revision and a further-moving `to`:
  // semantic fingerprint must be identical -> duplicate, no second notification.
  const revision8 = { ...state, revision: 8 }
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 4, y: 0 } }), revision8)
  assert.equal(notifications.length, 1)
  let events = eventsOf(dispatcher, state)
  assert.equal(events.length, 2)
  assert.equal(events[0].duplicateOf, events[1].eventId)
  assert.equal(events[0].revision, 8)
  assert.equal(events[1].revision, 7)

  // A different original position is a different semantic event.
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 1 }, to: { x: 4, y: 0 } }), state)
  assert.equal(notifications.length, 2)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].duplicateOf, null)

  // A different world is isolated (and its log has its own eventIds).
  const otherWorld = { ...state, worldId: 'world-8' }
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 4, y: 0 } }), otherWorld)
  assert.equal(notifications.length, 3)
  assert.equal(eventsOf(dispatcher, otherWorld).length, 1)

  // A different agent id has its own dedupe scope. (The binding log is shared
  // here because both agent ids point at the same worldId+actorId binding.)
  await dispatcher.handle('agent-2', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 4, y: 0 } }), otherWorld)
  assert.equal(notifications.length, 4)
  assert.equal(eventsOf(dispatcher, otherWorld).length, 2)

  // Changing only the bound actor's self position is also a different fingerprint.
  const movedSelf = stateAt({ self: { x: 0, y: 0 } })
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 4, y: 0 } }), movedSelf)
  assert.equal(notifications.length, 5)
})

test('terrain fingerprints are sorted cell changes and do not swallow different cells or tile changes', async () => {
  let now = 1000
  const { dispatcher } = makeDispatcher({ now: () => now })
  const state = stateAt()
  const a = appearanceChange(2, 1, 1, 2)
  const b = appearanceChange(1, 1, 1, 2)
  await dispatcher.handle('agent-1', terrainEvent([a, b]), state)
  await dispatcher.handle('agent-1', terrainEvent([b, a]), state)
  let events = eventsOf(dispatcher, state)
  assert.equal(events.length, 2)
  assert.equal(events[0].duplicateOf, events[1].eventId, 'same changed cells in a different order are duplicates')

  now += DEDUPE_WINDOW_MS
  await dispatcher.handle('agent-1', terrainEvent([appearanceChange(2, 1, 1, 3), b]), state)
  events = eventsOf(dispatcher, state)
  assert.equal(events.length, 3)
  assert.equal(events[0].duplicateOf, null, 'a different to.tile is not a duplicate')
  await dispatcher.handle('agent-1', terrainEvent([appearanceChange(3, 1, 1, 2)]), state)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].duplicateOf, null, 'a different changed cell is not a duplicate')
})

test('attention rules run scripts only below wakeAt and never when notifying (including special)', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    attentionRules: [
      {
        id: 'low-script',
        when: { types: ['actor_entered'], actorIds: ['human-1'] },
        level: 1,
        script: [{ type: 'say', text: 'hello' }, 'interact'],
      },
      {
        id: 'high-script',
        when: { types: ['actor_moved'], actorIds: ['human-1'] },
        level: 2,
        script: [{ type: 'say', text: 'must not run' }],
      },
      {
        id: 'special-left',
        when: { types: ['actor_left'], actorIds: ['human-1'] },
        level: 4,
        script: ['interact'],
      },
      {
        id: 'low-terrain',
        when: { types: ['terrain_changed'], terrainChange: 'appearance' },
        level: 1,
      },
    ],
  })
  const { dispatcher, service, notifications } = makeDispatcher({ policy })
  const state = stateAt({ others: [actor('human-1', 'human', 'Human', 2, 0), actor('human-2', 'human', 'Other', -2, 0)] })

  await dispatcher.handle('agent-1', enteredEvent('human-1'), state)
  assert.equal(notifications.length, 0)
  assert.deepEqual(service.calls.map((call) => call.type), ['say', 'interact'])
  assert.equal(service.calls[0].text, 'hello')
  let events = eventsOf(dispatcher, state)
  assert.equal(events[0].level, 1)
  assert.equal(events[0].levelSource, 'attention_rule')
  assert.equal(events[0].ruleId, 'low-script')
  assert.equal(events[0].handling, 'script')
  assert.equal(events[0].script.ran, true)
  assert.deepEqual(events[0].script.actions.map((action) => [action.type, action.ok]), [
    ['say', true],
    ['interact', true],
  ])
  assert.equal(events[0].script.actions[1].collected.item, 'flower_cluster')

  // No attention rule matches human-2 entered -> legacy fallback L2 notify.
  await dispatcher.handle('agent-1', enteredEvent('human-2'), state)
  assert.equal(notifications.length, 1)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].levelSource, 'legacy_rule')
  assert.equal(events[0].ruleId, null)
  assert.equal(events[0].level, 2)
  assert.equal(events[0].handling, 'notify')

  // Level 2 is at wakeAt -> notify and the script ("must not run") is skipped.
  await dispatcher.handle('agent-1', movedEvent('human-1'), state)
  assert.equal(notifications.length, 2)
  assert.equal(notifications[1].events[0].level, 2)
  assert.equal(service.calls.some((call) => call.text === 'must not run'), false)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].ruleId, 'high-script')
  assert.equal(events[0].levelSource, 'attention_rule')
  assert.equal(events[0].script, null)

  // Level 4 special always notifies, never runs its script, and is labelled.
  const interactCallsBefore = service.calls.filter((call) => call.type === 'interact').length
  await dispatcher.handle('agent-1', leftEvent('human-1'), state)
  assert.equal(notifications.length, 3)
  assert.equal(notifications[2].events[0].level, 4)
  assert.equal(notifications[2].events[0].ruleId, 'special-left')
  assert.equal(service.calls.filter((call) => call.type === 'interact').length, interactCallsBefore)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].level, 4)
  assert.equal(events[0].script, null)

  // Terrain appearance matches a low rule with no script: log only, no wake.
  const before = notifications.length
  await dispatcher.handle('agent-1', terrainEvent([appearanceChange()]), state)
  assert.equal(notifications.length, before)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].ruleId, 'low-terrain')
  assert.equal(events[0].handling, 'ignore')
  assert.equal(events[0].script, null)
})

test('script actions execute in order, ignore stops, and interact errors are recorded without aborting the script', async () => {
  let now = 1000
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    attentionRules: [
      {
        id: 'chain',
        when: { types: ['actor_moved'], actorIds: ['human-1'] },
        level: 1,
        script: [{ type: 'say', text: 'one' }, 'interact', { type: 'say', text: 'two' }],
        cooldownMs: 5000,
      },
      {
        id: 'failing-interact',
        when: { types: ['actor_entered'], actorIds: ['human-2'] },
        level: 1,
        script: [{ type: 'say', text: 'before' }, 'interact', { type: 'say', text: 'after' }],
      },
      {
        id: 'stop-with-ignore',
        when: { types: ['actor_entered'], actorIds: ['human-3'] },
        level: 1,
        script: ['ignore', { type: 'say', text: 'never' }, 'interact'],
      },
    ],
  })
  const { dispatcher, service, notifications, logs } = makeDispatcher({ policy, now: () => now })
  const state = stateAt({
    others: [
      actor('human-1', 'human', 'Human', 2, 0),
      actor('human-2', 'human', 'Other', -2, 0),
      actor('human-3', 'human', 'Third', 0, 2),
    ],
  })

  await dispatcher.handle('agent-1', movedEvent('human-1'), state)
  assert.deepEqual(service.calls.map((call) => `${call.type}${call.text ? `:${call.text}` : ''}`), [
    'say:one',
    'interact',
    'say:two',
  ])
  let events = eventsOf(dispatcher, state)
  assert.equal(events[0].handling, 'script')
  assert.deepEqual(events[0].script.actions.map((action) => [action.type, action.ok]), [
    ['say', true], ['interact', true], ['say', true],
  ])

  // Within the 3s dedupe window the same event is duplicate and runs nothing.
  now += 1000
  await dispatcher.handle('agent-1', movedEvent('human-1'), state)
  assert.equal(service.calls.length, 3)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].handling, 'duplicate')

  // The duplicate slid the dedupe window to now=2000. At 5100 the dedupe
  // window has expired, but the 5s rule cooldown from 1000 is still active.
  now = 5100
  await dispatcher.handle('agent-1', movedEvent('human-1'), state)
  assert.equal(service.calls.length, 3)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].handling, 'cooldown')
  assert.equal(events[0].duplicateOf, null)

  // After both cooldown and the sliding dedupe window (now opened at 5100), it runs again.
  now = 8200
  await dispatcher.handle('agent-1', movedEvent('human-1'), state)
  assert.equal(service.calls.length, 6)
  assert.equal(notifications.length, 0)

  // Interact failure is logged (ok:false + error) and the following action still runs.
  service.failNextInteract = true
  const callsBefore = service.calls.length
  await dispatcher.handle('agent-1', enteredEvent('human-2'), state)
  assert.deepEqual(
    service.calls.slice(callsBefore).map((call) => `${call.type}${call.text ? `:${call.text}` : ''}`),
    ['say:before', 'interact', 'say:after'],
  )
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].handling, 'script')
  assert.deepEqual(events[0].script.actions.map((action) => action.type), ['say', 'interact', 'say'])
  assert.equal(events[0].script.actions[1].ok, false)
  assert.match(events[0].script.actions[1].error, /interact boom/)
  assert.ok(logs.some((line) => /interact action failed/.test(line)))

  // ignore halts the remaining script actions.
  const beforeIgnore = service.calls.length
  await dispatcher.handle('agent-1', enteredEvent('human-3'), state)
  assert.equal(service.calls.length, beforeIgnore)
  events = eventsOf(dispatcher, state)
  assert.equal(events[0].handling, 'script')
  assert.equal(events[0].script.stopped, true)
  assert.deepEqual(events[0].script.actions, [{ type: 'ignore', ok: true }])
})

test('script follow reuses the nearest actor for terrain and cooldown covers notifications too', async () => {
  let now = 1000
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    attentionRules: [
      {
        id: 'grow-follow',
        when: { types: ['terrain_changed'], terrainChange: 'appearance' },
        level: 1,
        script: ['follow'],
      },
      {
        id: 'special-notify',
        when: { types: ['actor_left'], actorIds: ['human-1'] },
        level: 4,
        cooldownMs: 4000,
      },
    ],
  })
  const { dispatcher, service, notifications } = makeDispatcher({ policy, now: () => now })
  const state = stateAt({
    self: { x: 0, y: 0 },
    others: [actor('human-1', 'human', 'Human', 3, 0), actor('human-2', 'human', 'Other', -2, 0)],
  })
  await dispatcher.handle('agent-1', terrainEvent([appearanceChange()], { actorId: 'ai-1', x: 0, y: 0 }), state)
  assert.ok(service.calls.some((call) => call.type === 'move'))
  const events = eventsOf(dispatcher, state)
  assert.equal(events[0].ruleId, 'grow-follow')
  assert.equal(events[0].handling, 'script')
  assert.equal(events[0].script.actions[0].type, 'follow')
  assert.equal(events[0].script.actions[0].ok, true)
  assert.ok(events[0].script.actions[0].moved > 0)

  now = 2000
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 0 }, to: { x: 4, y: 0 } }), state)
  assert.equal(notifications.length, 1)
  assert.equal(notifications[0].events[0].level, 4)

  // Different from-position => different fingerprint, but same special rule cooldown.
  now = 3000
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 1 }, to: { x: 4, y: 1 } }), state)
  assert.equal(notifications.length, 1)
  const afterCooldownSkip = eventsOf(dispatcher, state)
  assert.equal(afterCooldownSkip[0].handling, 'cooldown')
  assert.equal(afterCooldownSkip[0].duplicateOf, null)
  assert.equal(afterCooldownSkip[0].level, 4)

  // After the 4s cooldown from the first notification and the dedupe window, notify again.
  now = 7000
  await dispatcher.handle('agent-1', leftEvent('human-1', { from: { x: 2, y: 2 }, to: { x: 5, y: 2 } }), state)
  assert.equal(notifications.length, 2)
})

test('special notifications are sorted before ordinary notifications in one batch', async () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    attentionRules: [
      { id: 'special', when: { types: ['actor_left'], actorIds: ['human-1'] }, level: 4 },
      { id: 'high', when: { types: ['actor_entered'], actorIds: ['human-2'] }, level: 3 },
    ],
  })
  const { dispatcher, notifications } = makeDispatcher({ policy })
  const state = stateAt({
    others: [actor('human-1', 'human', 'Human', 3, 0), actor('human-2', 'human', 'Other', 2, 0)],
  })
  const event = {
    radius: 2,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    actorChanges: [
      change('human-2', { from: { x: 4, y: 0 }, to: { x: 2, y: 0 } }),
      change('human-1', {
        from: { x: 3, y: 0 },
        to: { x: 5, y: 0 },
        insideBefore: true,
        insideAfter: false,
        disappeared: true,
      }),
    ],
    terrainChanges: [],
  }
  await dispatcher.handle('agent-1', event, state)
  assert.equal(notifications.length, 1)
  assert.deepEqual(notifications[0].events.map((entry) => entry.level), [4, 3])
  assert.deepEqual(notifications[0].events.map((entry) => entry.type), ['actor_left', 'actor_entered'])
})

test('the dispatcher writes to an injected persistent log across a store restart', async () => {
  const { mkdir, mkdtemp, rm } = await import('node:fs/promises')
  const { join } = await import('node:path')
  const { fileURLToPath } = await import('node:url')
  const root = join(fileURLToPath(new URL('.', import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')
  await mkdir(root, { recursive: true })
  const dir = await mkdtemp(join(root, 'attention-dispatcher-'))
  try {
    const store = new AdventureEventLogStore({ directory: dir })
    const { dispatcher } = makeDispatcher({ eventLog: store })
    const state = stateAt()
    await dispatcher.handle('agent-1', enteredEvent(), state)
    await dispatcher.handle('agent-1', enteredEvent(), state)
    const reopened = new AdventureEventLogStore({ directory: dir })
    const events = reopened.query({ worldId: state.worldId, actorId: state.self.actorId }, { limit: 100 }).events
    assert.equal(events.length, 2)
    assert.equal(events[0].duplicateOf, events[1].eventId)
    assert.equal(events[0].type, 'actor_entered')
    assert.equal(events[1].handling, 'notify')
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
