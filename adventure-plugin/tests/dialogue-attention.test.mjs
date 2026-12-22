import test from 'node:test'
import assert from 'node:assert/strict'
import { setTimeout as sleep } from 'node:timers/promises'
import { mkdtemp, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import {
  classifyNeighborhoodEvent,
  detectNeighborhoodChange,
  formatEventNotifications,
  semanticFingerprint,
  snapshotNeighborhood,
} from '../lib/adventure-events.js'
import { RECENT_CHAT_LIMIT, formatState } from '../lib/adventure-format.js'
import { AdventureNeighborhoodWatcher } from '../lib/adventure-watcher.js'
import {
  applyPolicyPatch,
  defaultPolicy,
} from '../lib/adventure-policy.js'
import { AdventureEventLogStore } from '../lib/adventure-event-log.js'
import { AdventureEventDispatcher } from '../lib/adventure-event-dispatcher.js'
import { buildControlPrompt } from '../lib/adventure-prompt.js'

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

function baseState({
  self = actor('ai-1', 'ai', 'DeepSeek', 1, 0),
  others = [actor('human-1', 'human', 'Human', 0, 0)],
  chat = [],
} = {}) {
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    selfActorId: self.actorId,
    self: { ...self },
    actors: [{ ...self }, ...others],
    chat,
    view: {
      x0: self.x - 10,
      y0: self.y - 5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(0)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(true)),
    },
  }
}

function message(id, overrides = {}) {
  return {
    id,
    at: 1000 + id,
    actorId: 'human-1',
    name: 'Human',
    kind: 'human',
    text: `hello ${id}`,
    x: 2,
    y: 0,
    ...overrides,
  }
}

function withChat(state, chat) {
  return { ...state, chat }
}

function saidEventsBetween(previous, current) {
  return classifyNeighborhoodEvent(detectNeighborhoodChange(previous, current))
    .filter((entry) => entry.type === 'actor_said')
}

async function waitFor(predicate, timeoutMs = 1000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('condition was not met in time')
    await sleep(5)
  }
}

test('chat baseline records history without replay; new messages become independent events and self talk is skipped', () => {
  const initial = baseState({
    chat: [
      message(1),
      message(2, { actorId: 'ai-2', name: 'Other', kind: 'ai', text: 'old ai line' }),
      message(3, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'old own line' }),
    ],
  })
  const baseline = snapshotNeighborhood(initial)
  assert.equal(baseline.chat.length, 3)
  // First baseline/complete repeat cannot replay existing chat history.
  assert.equal(detectNeighborhoodChange(baseline, snapshotNeighborhood(initial)), null)

  const next = withChat(initial, [
    ...initial.chat,
    message(4, { text: 'hello there' }),
    message(5, { actorId: 'ai-2', name: 'Other', kind: 'ai', text: 'ai reply' }),
    message(6, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'my own new line' }),
  ])
  const current = snapshotNeighborhood(next)
  const event = detectNeighborhoodChange(baseline, current)
  assert.ok(event)
  assert.deepEqual(event.chatChanges.map((item) => item.id), [4, 5])
  const said = classifyNeighborhoodEvent(event)
  assert.deepEqual(said.map((entry) => entry.type), ['actor_said', 'actor_said'])
  assert.deepEqual(said.map((entry) => entry.messageId), [4, 5])
  assert.deepEqual(said.map((entry) => entry.text), ['hello there', 'ai reply'])
  assert.equal(said[0].actorId, 'human-1')
  assert.equal(said[0].name, 'Human')
  assert.equal(said[0].kind, 'human')
  assert.equal(said[0].x, 2)
  assert.equal(said[0].y, 0)
  assert.equal(said[0].at, 1004)
  assert.deepEqual(said[0].actor, {
    actorId: 'human-1',
    kind: 'human',
    name: 'Human',
    x: 2,
    y: 0,
  })

  // Repeated observations and self-only messages do not emit anything.
  assert.equal(detectNeighborhoodChange(current, snapshotNeighborhood(next)), null)
  const ownOnly = withChat(next, [
    ...next.chat,
    message(7, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'another own line' }),
  ])
  assert.equal(detectNeighborhoodChange(current, snapshotNeighborhood(ownOnly)), null)
})

test('dialogue events are delivered for a speaker outside the 5x5 watch radius and survive self movement', () => {
  const initial = baseState({ others: [], chat: [message(10)] })
  const previous = snapshotNeighborhood(initial)
  const movedSelf = actor('ai-1', 'ai', 'DeepSeek', 2, 0)
  const next = baseState({
    self: movedSelf,
    others: [],
    chat: [
      message(10),
      message(11, { actorId: 'far-human', name: 'Far Human', text: 'from far away', x: 50, y: -30 }),
      message(12, { actorId: 'far-ai', name: 'Far AI', kind: 'ai', text: 'far ai', x: -20, y: 40 }),
    ],
  })
  const event = detectNeighborhoodChange(previous, snapshotNeighborhood(next))
  assert.ok(event, 'new chat must survive the self-move baseline refresh')
  assert.equal(event.actorChanges.length, 0)
  assert.equal(event.terrainChanges.length, 0)
  assert.deepEqual(event.chatChanges.map((item) => item.id), [11, 12])
  const said = classifyNeighborhoodEvent(event)
  assert.deepEqual(said.map((entry) => entry.type), ['actor_said', 'actor_said'])
  assert.equal(said[0].text, 'from far away')
  assert.equal(said[0].x, 50)
  assert.equal(said[0].y, -30)
})

test('actor_said semantic fingerprint is keyed by messageId, not text, at or revision', () => {
  const self = { actorId: 'ai-1', x: 1, y: 0 }
  const a = {
    type: 'actor_said',
    messageId: 77,
    actorId: 'human-1',
    actor: { actorId: 'human-1', kind: 'human', name: 'Human' },
    text: 'hello',
    at: 1000,
    revision: 1,
  }
  const b = { ...a, text: 'edited text', at: 9999, revision: 2 }
  assert.equal(semanticFingerprint(a, self), semanticFingerprint(b, self))
  assert.notEqual(semanticFingerprint(a, self), semanticFingerprint({ ...a, messageId: 78 }, self))
  assert.notEqual(semanticFingerprint(a, self), semanticFingerprint(a, { ...self, x: 2 }))
  assert.doesNotMatch(semanticFingerprint(a, self), /revision|at|hello/i)
})

test('actor_said notifications show the speaker, position, message id and text, and honor [special] formatting', () => {
  const state = baseState({ chat: [message(21, { text: 'come look at this' })] })
  const said = saidEventsBetween(snapshotNeighborhood(baseState()), snapshotNeighborhood(state))
  assert.equal(said.length, 1)
  const text = formatEventNotifications([{ ...said[0], level: 2 }], state)
  assert.match(
    text,
    /- \[event:actor_said\]\[level:2\] Human \(human, id human-1\) said at \(2, 0\), 1 tile east \[msg:21\]: "come look at this"/,
  )
  const specialText = formatEventNotifications([{ ...said[0], level: 4 }], state)
  assert.match(specialText, /1 special event prioritized first/)
  assert.match(
    specialText,
    /- \[event:actor_said\]\[level:4\]\[special\] Human \(human, id human-1\) said at \(2, 0\), 1 tile east \[msg:21\]: "come look at this"/,
  )
})

test('formatState shows only the newest recent chat messages, including own context, and tolerates malformed chat', () => {
  const messages = Array.from({ length: RECENT_CHAT_LIMIT + 4 }, (_, index) => (
    message(index + 1, { text: `line ${index + 1}` })
  ))
  const text = formatState(baseState({ chat: messages }))
  assert.match(
    text,
    new RegExp(`Recent public chat \\(latest ${RECENT_CHAT_LIMIT} of ${messages.length}; 4 older omitted; oldest first\\):`),
  )
  assert.equal(text.includes('line 4"'), false)
  assert.ok(text.includes('line 5"'))
  assert.ok(text.includes(`line ${messages.length}"`))
  assert.ok(text.indexOf('line 5"') < text.indexOf(`line ${messages.length}"`))
  assert.ok(text.includes(`- [msg:5] Human (human, id human-1) at (2, 0): "line 5"`))

  const withOwn = baseState({
    chat: [
      message(30, { text: 'hello AI' }),
      message(31, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'my in-game reply' }),
      { id: 'bad' },
      null,
    ],
  })
  const ownText = formatState(withOwn)
  assert.match(ownText, /Recent public chat \(2 messages, oldest first\):/)
  assert.ok(ownText.includes(`- [msg:31] DeepSeek (ai, id ai-1) at (2, 0): "my in-game reply"`))
  assert.ok(ownText.indexOf('hello AI') < ownText.indexOf('my in-game reply'))
})

test('control prompt explains dialogue events, the built-in human rule, reply guidance and recent chat context', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /Types: actor_entered, actor_left, actor_moved, terrain_changed, actor_said/)
  assert.match(prompt, /Dialogue events: each new public chat message/)
  assert.match(prompt, /outside the 5x5 movement watch radius/)
  assert.match(prompt, /first baseline \(join\/get_state\/observeState\).*never replays/s)
  assert.match(prompt, /default-human-dialogue/)
  assert.match(prompt, /nearby HUMAN speech notifies you at L2\/normal/)
  assert.match(prompt, /other AI speech stays per-type actor_said L1/)
  assert.match(prompt, /Old policy files are not migrated/)
  assert.match(prompt, /reply briefly with adventure_say/)
  assert.match(prompt, /do not have to answer every message/)
  assert.match(prompt, /recent public chat context/)
  assert.match(prompt, /actor_said L1 default/)
  assert.match(prompt, /attentionRules=1; retentionMaxEvents=500/)
})

test('watcher baselines chat silently, batches new messages, skips self and does not repeat the same observation', async () => {
  const initial = baseState({ chat: [message(1, { text: 'old history' })] })
  const service = {
    current: initial,
    async observe() {
      return { observation: this.current, changed: true, longPoll: false }
    },
  }
  const events = []
  const watcher = new AdventureNeighborhoodWatcher({
    service,
    intervalMs: 10,
    errorBackoffMs: 10,
    maxBackoffMs: 20,
    onEvent: (agentId, event, state) => events.push({ agentId, event, state }),
    onWorldMismatch: () => {},
  })
  try {
    watcher.setAgent('agent-1', 'ai-1')
    await sleep(45)
    assert.equal(events.length, 0, 'existing chat at the first baseline must not be replayed')

    // A tool observation (observeState/get_state) becomes the new baseline.
    const toolSeen = withChat(initial, [
      ...initial.chat,
      message(2, { text: 'seen through tool' }),
    ])
    assert.equal(watcher.observe('agent-1', toolSeen), true)
    service.current = toolSeen
    await sleep(40)
    assert.equal(events.length, 0, 'chat already seen by a tool must not replay')

    // Multiple new messages (one from an AI) plus an own message in one delta.
    service.current = withChat(toolSeen, [
      ...toolSeen.chat,
      message(3, { text: 'new human line' }),
      message(4, { actorId: 'ai-2', name: 'Other', kind: 'ai', text: 'new ai line' }),
      message(5, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'new own line' }),
    ])
    await waitFor(() => events.length === 1)
    assert.equal(events[0].agentId, 'agent-1')
    const said = classifyNeighborhoodEvent(events[0].event).filter((entry) => entry.type === 'actor_said')
    assert.deepEqual(said.map((entry) => entry.messageId), [3, 4])
    assert.deepEqual(said.map((entry) => entry.text), ['new human line', 'new ai line'])

    await sleep(40)
    assert.equal(events.length, 1, 'the same observation must not repeat chat events')

    // Self talk only: baseline advances, no event.
    service.current = withChat(service.current, [
      ...service.current.chat,
      message(6, { actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'my own later line' }),
    ])
    await sleep(40)
    assert.equal(events.length, 1)

    service.current = withChat(service.current, [
      ...service.current.chat,
      message(7, { text: 'after self talk' }),
    ])
    await waitFor(() => events.length === 2)
    const later = classifyNeighborhoodEvent(events[1].event).filter((entry) => entry.type === 'actor_said')
    assert.deepEqual(later.map((entry) => entry.messageId), [7])
  } finally {
    watcher.stop()
  }
})

test('default dispatcher notifies for human dialogue, logs AI dialogue low, persists payloads and dedupes by messageId', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'yam-dialogue-'))
  try {
    let now = 5000
    const notifications = []
    const store = new AdventureEventLogStore({ directory: dir })
    const dispatcher = new AdventureEventDispatcher({
      service: {
        async say() { throw new Error('default dialogue handling must not run a script') },
        async move() { throw new Error('default dialogue handling must not move') },
      },
      eventLog: store,
      getPolicy: () => defaultPolicy(),
      notify: (agentId, events, state) => notifications.push({ agentId, events, state }),
      log: () => {},
      now: () => now,
    })
    const initial = baseState({ chat: [message(40, { text: 'old' })] })
    const baseline = snapshotNeighborhood(initial)
    const next = withChat(initial, [
      ...initial.chat,
      message(41, { text: 'a human greets you', actorId: 'human-1', name: 'Human', kind: 'human', x: 2, y: 0 }),
      message(42, { text: 'an ai speaks', actorId: 'ai-2', name: 'Other', kind: 'ai', x: -2, y: 1 }),
      message(43, { text: 'self note', actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', x: 1, y: 0 }),
    ])
    const event = detectNeighborhoodChange(baseline, snapshotNeighborhood(next))
    assert.ok(event)
    assert.equal(event.chatChanges.length, 2, 'the self message must not become an event')

    await dispatcher.handle('agent-1', event, next)
    assert.equal(notifications.length, 1)
    assert.equal(notifications[0].events.length, 1)
    assert.equal(notifications[0].events[0].type, 'actor_said')
    assert.equal(notifications[0].events[0].messageId, 41)
    assert.equal(notifications[0].events[0].level, 2)
    assert.equal(notifications[0].events[0].text, 'a human greets you')

    let logged = store.query({ worldId: 'world-7', actorId: 'ai-1' }, { limit: 100 }).events
    assert.deepEqual(logged.map((record) => record.type), ['actor_said', 'actor_said'])
    assert.deepEqual(logged.map((record) => record.payload.messageId), [42, 41])
    assert.deepEqual(logged.map((record) => record.level), [1, 2])
    assert.deepEqual(logged.map((record) => record.levelSource), ['legacy_rule', 'attention_rule'])
    assert.equal(logged[1].ruleId, 'default-human-dialogue')
    assert.equal(logged[0].handling, 'ignore')
    assert.equal(logged[1].handling, 'notify')
    assert.equal(logged[1].duplicateOf, null)
    assert.deepEqual(logged[1].payload, {
      messageId: 41,
      actorId: 'human-1',
      actor: { actorId: 'human-1', kind: 'human', name: 'Human', x: 2, y: 0 },
      name: 'Human',
      kind: 'human',
      x: 2,
      y: 0,
      text: 'a human greets you',
      at: 1041,
    })
    assert.equal(logged[1].self.actorId, 'ai-1')
    assert.equal(logged[1].self.x, 1)
    assert.equal(logged[1].self.y, 0)

    // Same messageIds within the dedupe window: still logged, no new notification.
    now = 6000
    await dispatcher.handle('agent-1', event, next)
    assert.equal(notifications.length, 1)
    logged = store.query({ worldId: 'world-7', actorId: 'ai-1' }, { limit: 100 }).events
    assert.equal(logged.length, 4)
    assert.equal(logged[0].handling, 'duplicate')
    assert.equal(logged[0].duplicateOf, 2)
    assert.equal(logged[1].handling, 'duplicate')
    assert.equal(logged[1].duplicateOf, 1)
    assert.equal(logged[0].payload.messageId, 42)
    assert.equal(logged[1].payload.messageId, 41)

    // Query by type=actor_said and verify persistence across a store restart.
    const restarted = new AdventureEventLogStore({ directory: dir })
    const filtered = restarted.query(
      { worldId: 'world-7', actorId: 'ai-1' },
      { type: 'actor_said', limit: 100 },
    )
    assert.equal(filtered.total, 4)
    assert.ok(filtered.events.every((record) => record.type === 'actor_said'))
    const formattedStoreRecord = restarted.query(
      { worldId: 'world-7', actorId: 'ai-1' },
      { limit: 100 },
    )
    assert.equal(formattedStoreRecord.events.length, 4)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('actor_said works with custom attention scripts, special rules and cooldown', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'yam-dialogue-script-'))
  try {
    const calls = []
    const notifications = []
    const service = {
      async say(input) {
        calls.push({ type: 'say', ...input })
        return { text: input.text }
      },
      async move() { throw new Error('dialogue script must not move') },
    }
    const policy = applyPolicyPatch(defaultPolicy(), {
      attentionRules: [
        {
          id: 'answer-ai',
          when: { types: ['actor_said'], actorKinds: ['ai'] },
          level: 1,
          script: [{ type: 'say', text: 'Welcome, fellow AI.' }],
          cooldownMs: 5000,
        },
        {
          id: 'special-human',
          when: { types: ['actor_said'], actorIds: ['human-1'] },
          level: 4,
        },
      ],
    })
    let now = 1000
    const store = new AdventureEventLogStore({ directory: dir })
    const dispatcher = new AdventureEventDispatcher({
      service,
      eventLog: store,
      getPolicy: () => policy,
      notify: (agentId, events, state) => notifications.push({ agentId, events, state }),
      log: () => {},
      now: () => now,
    })
    const initial = baseState({ chat: [] })
    const next = withChat(initial, [
      message(51, { actorId: 'human-1', name: 'Human', kind: 'human', text: 'special hello' }),
      message(52, { actorId: 'ai-2', name: 'Other', kind: 'ai', text: 'ai hello' }),
    ])
    const event = detectNeighborhoodChange(snapshotNeighborhood(initial), snapshotNeighborhood(next))
    await dispatcher.handle('agent-1', event, next)

    assert.equal(calls.length, 1)
    assert.equal(calls[0].text, 'Welcome, fellow AI.')
    assert.equal(notifications.length, 1)
    assert.equal(notifications[0].events.length, 1)
    assert.equal(notifications[0].events[0].messageId, 51)
    assert.equal(notifications[0].events[0].level, 4)
    assert.equal(notifications[0].events[0].ruleId, 'special-human')
    const notificationText = formatEventNotifications(notifications[0].events, next)
    assert.match(notificationText, /\[event:actor_said\]\[level:4\]\[special\]/)

    let logged = store.query({ worldId: 'world-7', actorId: 'ai-1' }, { limit: 100 }).events
    assert.deepEqual(logged.map((record) => record.payload.messageId), [52, 51])
    assert.equal(logged[0].handling, 'script')
    assert.equal(logged[0].script.actions.length, 1)
    assert.equal(logged[0].script.actions[0].ok, true)
    assert.equal(logged[1].handling, 'notify')
    assert.equal(logged[1].level, 4)

    // A new AI message inside the script rule cooldown is logged but does not
    // execute the script again; different messageIds are not dedupe duplicates.
    now = 2000
    const later = withChat(next, [
      ...next.chat,
      message(53, { actorId: 'ai-2', name: 'Other', kind: 'ai', text: 'another ai hello' }),
    ])
    const laterEvent = detectNeighborhoodChange(
      snapshotNeighborhood(next),
      snapshotNeighborhood(later),
    )
    await dispatcher.handle('agent-1', laterEvent, later)
    assert.equal(calls.length, 1)
    logged = store.query({ worldId: 'world-7', actorId: 'ai-1' }, { limit: 100 }).events
    assert.equal(logged[0].payload.messageId, 53)
    assert.equal(logged[0].handling, 'cooldown')
    assert.equal(logged[0].duplicateOf, null)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
