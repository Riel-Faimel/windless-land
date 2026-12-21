import test from 'node:test'
import assert from 'node:assert/strict'
import { setTimeout as sleep } from 'node:timers/promises'
import { AdventureNeighborhoodWatcher } from '../lib/adventure-watcher.js'

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

function baseState({ self = actor('ai-1', 'ai', 'DeepSeek', 1, 0), human = actor('human-1', 'human', 'Human', 0, 0) } = {}) {
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    selfActorId: self.actorId,
    self: { ...self },
    actors: [{ ...self }, { ...human }],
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

function moveActor(state, actorId, x, y) {
  return {
    ...state,
    self: state.self.actorId === actorId ? { ...state.self, x, y } : state.self,
    actors: state.actors.map((item) => (item.actorId === actorId ? { ...item, x, y } : { ...item })),
  }
}

async function waitFor(predicate, timeoutMs = 1000) {
  const started = Date.now()
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error('condition was not met in time')
    await sleep(5)
  }
}

function makeWatcher(initial, options = {}) {
  const service = {
    current: initial,
    calls: 0,
    async observe() {
      this.calls += 1
      return { observation: this.current, changed: true, longPoll: false }
    },
  }
  const events = []
  const mismatches = []
  const watcher = new AdventureNeighborhoodWatcher({
    service,
    intervalMs: 10,
    errorBackoffMs: 10,
    maxBackoffMs: 20,
    onEvent: (agentId, event, state) => events.push({ agentId, event, state }),
    onWorldMismatch: (agentId, expectedWorldId, state) => {
      mismatches.push({ agentId, expectedWorldId, state })
    },
    ...options,
  })
  return { watcher, service, events, mismatches }
}

test('watcher emits entered, within and left events without repeating the same state', async () => {
  const { watcher, service, events } = makeWatcher(baseState({
    human: actor('human-1', 'human', 'Human', 5, 0),
  }))
  try {
    watcher.setAgent('agent-1', 'ai-1')
    await sleep(35)
    assert.equal(events.length, 0)

    const near = moveActor(service.current, 'human-1', 2, 0)
    service.current = near
    await waitFor(() => events.length === 1)
    assert.equal(events[0].agentId, 'agent-1')
    assert.equal(events[0].event.actorChanges[0].insideBefore, false)
    assert.equal(events[0].event.actorChanges[0].insideAfter, true)

    await sleep(35)
    assert.equal(events.length, 1)

    service.current = moveActor(near, 'human-1', 2, 1)
    await waitFor(() => events.length === 2)
    assert.deepEqual(events[1].event.actorChanges[0].from, { x: 2, y: 0 })
    assert.deepEqual(events[1].event.actorChanges[0].to, { x: 2, y: 1 })

    service.current = moveActor(service.current, 'human-1', 5, 0)
    await waitFor(() => events.length === 3)
    assert.equal(events[2].event.actorChanges[0].insideBefore, true)
    assert.equal(events[2].event.actorChanges[0].insideAfter, false)
  } finally {
    watcher.stop()
  }
})

test('watcher ignores self movement and observes tool states without replaying them', async () => {
  const { watcher, service, events } = makeWatcher(baseState())
  try {
    watcher.setAgent('agent-1', 'ai-1', service.current)
    await sleep(35)
    assert.equal(events.length, 0)

    service.current = baseState({ self: actor('ai-1', 'ai', 'DeepSeek', 2, 0) })
    await sleep(45)
    assert.equal(events.length, 0)

    const near = moveActor(service.current, 'human-1', 4, 0)
    service.current = near
    assert.equal(watcher.observe('some-other-agent', near), false)
    assert.equal(watcher.observe('agent-1', near), true)
    await sleep(45)
    assert.equal(events.length, 0)
  } finally {
    watcher.stop()
  }
})

function compactObservation({ self = actor('ai-1', 'ai', 'DeepSeek', 1, 0), human = actor('human-1', 'human', 'Human', 5, 0), revision = 7 } = {}) {
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision,
    generatedChunks: 4,
    radius: 2,
    selfActorId: self.actorId,
    self,
    actors: [self, human],
    area: {
      x0: self.x - 2,
      y0: self.y - 2,
      width: 5,
      height: 5,
      tiles: Array.from({ length: 5 }, () => Array(5).fill(0)),
      walkable: Array.from({ length: 5 }, () => Array(5).fill(true)),
    },
  }
}

test('watcher long-polls compact observations with a revision cursor', async () => {
  const first = compactObservation()
  const service = {
    current: first,
    calls: [],
    async getState() {
      throw new Error('the observer should use observe()')
    },
    async observe({ radius, waitMs, sinceRevision }) {
      this.calls.push({ radius, waitMs, sinceRevision })
      const until = Date.now() + 15
      while (Date.now() < until && (!sinceRevision || this.current.revision === sinceRevision)) {
        await sleep(2)
      }
      return {
        observation: this.current,
        changed: !sinceRevision || this.current.revision !== sinceRevision,
        longPoll: true,
      }
    },
  }
  const events = []
  const watcher = new AdventureNeighborhoodWatcher({
    service,
    intervalMs: 5,
    observeWaitMs: 15,
    errorBackoffMs: 5,
    maxBackoffMs: 10,
    onEvent: (agentId, event, state) => events.push({ agentId, event, state }),
  })
  try {
    watcher.setAgent('agent-1', 'ai-1', first)
    await sleep(30)
    assert.ok(service.calls.length >= 1)
    assert.equal(service.calls[0].radius, 2)
    assert.equal(service.calls[0].waitMs, 15)
    assert.equal(service.calls[0].sinceRevision, 7)

    service.current = compactObservation({
      human: actor('human-1', 'human', 'Human', 2, 0),
      revision: 8,
    })
    await waitFor(() => events.length === 1)
    assert.equal(events[0].agentId, 'agent-1')
    assert.equal(events[0].event.actorChanges[0].insideBefore, false)
    assert.equal(events[0].event.actorChanges[0].insideAfter, true)
    assert.equal(events[0].state.revision, 8)
    assert.ok(service.calls.some((call) => call.sinceRevision === 7))
  } finally {
    watcher.stop()
  }
})

test('watcher drops a foreign world and requires the bound world to return', async () => {
  const initial = baseState({ human: actor('human-1', 'human', 'Human', 5, 0) })
  const { watcher, service, events, mismatches } = makeWatcher(initial)
  try {
    watcher.setAgent('agent-1', 'ai-1', initial)
    await sleep(25)
    assert.equal(events.length, 0)

    const foreign = baseState({ human: actor('human-1', 'human', 'Human', 0, 0) })
    foreign.worldId = 'world-8'
    foreign.worldName = 'other world'
    service.current = foreign
    await waitFor(() => mismatches.length === 1)
    assert.equal(mismatches[0].expectedWorldId, 'world-7')
    assert.equal(mismatches[0].state.worldId, 'world-8')
    assert.equal(events.length, 0)

    await sleep(30)
    assert.equal(mismatches.length, 1)
    assert.equal(watcher.observe('agent-1', foreign), false)
    const foreign2 = { ...foreign, worldId: 'world-9', worldName: 'third world' }
    service.current = foreign2
    await waitFor(() => mismatches.length === 2)

    const back = moveActor(initial, 'human-1', 2, 0)
    service.current = back
    await sleep(45)
    assert.equal(events.length, 0)
    service.current = moveActor(back, 'human-1', 2, 1)
    await waitFor(() => events.length === 1)
    assert.equal(events[0].event.actorChanges[0].from.x, 2)
    assert.equal(events[0].event.actorChanges[0].to.y, 1)
  } finally {
    watcher.stop()
  }
})

test('watcher ignores a same-world state where its bound actor is missing', async () => {
  const { watcher, service, events } = makeWatcher(baseState())
  try {
    watcher.setAgent('agent-1', 'ai-1', service.current)
    await sleep(25)
    service.current = {
      ...service.current,
      selfActorId: null,
      self: null,
      actors: service.current.actors.filter((item) => item.actorId !== 'ai-1'),
    }
    await sleep(35)
    assert.equal(events.length, 0)
    assert.equal(watcher.observe('agent-1', service.current), false)
  } finally {
    watcher.stop()
  }
})

test('watcher retries after connection errors and delivers a later change', async () => {
  const initial = baseState({ human: actor('human-1', 'human', 'Human', 5, 0) })
  let fail = true
  const events = []
  const service = {
    current: initial,
    async observe() {
      if (fail) throw new Error('game is closed')
      return { observation: this.current, changed: true, longPoll: false }
    },
  }
  const watcher = new AdventureNeighborhoodWatcher({
    service,
    intervalMs: 10,
    errorBackoffMs: 10,
    maxBackoffMs: 20,
    onEvent: (agentId, event, state) => events.push({ agentId, event, state }),
  })
  try {
    watcher.setAgent('agent-1', 'ai-1', initial)
    await sleep(60)
    assert.equal(events.length, 0)
    fail = false
    service.current = moveActor(initial, 'human-1', 2, 0)
    await waitFor(() => events.length === 1)
    assert.equal(events[0].event.actorChanges[0].insideAfter, true)
  } finally {
    watcher.stop()
  }
})
