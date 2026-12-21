import test from 'node:test'
import assert from 'node:assert/strict'
import {
  WATCH_RADIUS,
  classifyNeighborhoodEvent,
  detectNeighborhoodChange,
  formatEventNotifications,
  semanticFingerprint,
  snapshotNeighborhood,
} from '../lib/adventure-events.js'

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

function baseState({
  self = actor('ai-1', 'ai', 'DeepSeek', 1, 0),
  others = [actor('human-1', 'human', 'Human', 0, 0)],
  tile = 0,
  walkable = true,
} = {}) {
  const actors = [self, ...others]
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    selfActorId: self.actorId,
    self: { ...self },
    actors,
    view: {
      x0: self.x - 10,
      y0: self.y - 5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(tile)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(walkable)),
    },
  }
}

function moveActor(state, actorId, x, y) {
  return {
    ...state,
    actors: state.actors.map((item) => (item.actorId === actorId ? { ...item, x, y } : { ...item })),
    view: {
      ...state.view,
      tiles: state.view.tiles.map((row) => [...row]),
      walkable: state.view.walkable.map((row) => [...row]),
    },
  }
}

function withLevels(event, level = 2) {
  return classifyNeighborhoodEvent(event).map((entry) => ({ ...entry, level }))
}

test('snapshotNeighborhood covers the 5x5 area around the bound actor', () => {
  const snapshot = snapshotNeighborhood(baseState())
  assert.equal(snapshot.radius, WATCH_RADIUS)
  assert.deepEqual(snapshot.self, { actorId: 'ai-1', x: 1, y: 0 })
  assert.equal(snapshot.actors['human-1'].name, 'Human')
  assert.equal(snapshot.terrain.length, 25)
  assert.ok(snapshot.terrain.some((cell) => cell.x === 3 && cell.y === 2))
  assert.ok(!snapshot.terrain.some((cell) => cell.x === 4))
})

test('snapshotNeighborhood also accepts a compact observation', () => {
  const state = baseState()
  state.area = {
    x0: state.self.x - 2,
    y0: state.self.y - 2,
    width: 5,
    height: 5,
    tiles: Array.from({ length: 5 }, () => Array(5).fill(0)),
    walkable: Array.from({ length: 5 }, () => Array(5).fill(true)),
  }
  delete state.view
  const snapshot = snapshotNeighborhood(state)
  assert.equal(snapshot.terrain.length, 25)
  assert.ok(snapshot.terrain.some((cell) => cell.x === 3))
  assert.ok(!snapshot.terrain.some((cell) => cell.x === 4))
})

test('other actors entering, leaving and moving within the watch area are distinct events', () => {
  const far = baseState({ others: [actor('human-1', 'human', 'Human', 5, 0)] })
  const near = moveActor(far, 'human-1', 2, 0)
  const entered = detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(near))
  assert.equal(entered.actorChanges.length, 1)
  assert.equal(entered.actorChanges[0].insideBefore, false)
  assert.equal(entered.actorChanges[0].insideAfter, true)
  assert.deepEqual(entered.actorChanges[0].from, { x: 5, y: 0 })
  assert.deepEqual(entered.actorChanges[0].to, { x: 2, y: 0 })
  assert.equal(classifyNeighborhoodEvent(entered)[0].type, 'actor_entered')

  const left = detectNeighborhoodChange(snapshotNeighborhood(near), snapshotNeighborhood(far))
  assert.equal(classifyNeighborhoodEvent(left)[0].type, 'actor_left')

  const movedWithin = moveActor(near, 'human-1', 2, 1)
  const within = detectNeighborhoodChange(snapshotNeighborhood(near), snapshotNeighborhood(movedWithin))
  assert.equal(classifyNeighborhoodEvent(within)[0].type, 'actor_moved')

  const furtherAway = moveActor(far, 'human-1', 6, 0)
  assert.equal(detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(furtherAway)), null)
})

test('a move by the bound actor is a baseline refresh, not its own event', () => {
  const previous = snapshotNeighborhood(baseState())
  const moved = baseState({ self: actor('ai-1', 'ai', 'DeepSeek', 2, 0) })
  assert.equal(detectNeighborhoodChange(previous, snapshotNeighborhood(moved)), null)
})

test('terrain changes in the 5x5 area are reported; outside changes are ignored', () => {
  const previousState = baseState()
  const nextState = baseState()
  const row = 1 - nextState.view.y0
  const col = 1 - nextState.view.x0
  nextState.view.tiles[row][col] = 16
  nextState.view.walkable[row][col] = false
  const event = detectNeighborhoodChange(snapshotNeighborhood(previousState), snapshotNeighborhood(nextState))
  assert.equal(event.actorChanges.length, 0)
  assert.equal(event.terrainChanges.length, 1)
  assert.equal(event.terrainChanges[0].from.walkable, true)
  assert.equal(event.terrainChanges[0].to.walkable, false)
  assert.equal(classifyNeighborhoodEvent(event)[0].type, 'terrain_changed')

  const outside = baseState()
  const outsideRow = 1 - outside.view.y0
  const outsideCol = 4 - outside.view.x0
  outside.view.tiles[outsideRow][outsideCol] = 16
  outside.view.walkable[outsideRow][outsideCol] = false
  assert.equal(
    detectNeighborhoodChange(snapshotNeighborhood(baseState()), snapshotNeighborhood(outside)),
    null,
  )
})

test('event notifications are compact, actor-specific and carry the event type and level', () => {
  const far = baseState({ others: [actor('human-1', 'human', 'Human', 5, 0)] })
  const near = moveActor(far, 'human-1', 2, 0)
  const event = detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(near))
  const text = formatEventNotifications(withLevels(event, 2), near)
  assert.match(text, /^\[Yam Adventure\]\[world:test world\]\[worldId:world-7\]\[v:7\] 1 automatic game event \(not a user message\):\n/)
  assert.match(text, /- \[event:actor_entered\]\[level:2\] Human \(human, id human-1\) entered your watch area: \(5, 0\) -> \(2, 0\)\. Relative to you: 1 tile east\./)
  assert.match(text, /You \(DeepSeek, id ai-1\) are at \(1, 0\)\./)
  assert.match(text, /Other actors:/)
  assert.match(text, /Human \(human, id human-1\) at \(2, 0\)/)
  assert.match(text, /Use adventure_get_state if you need a map/)
  assert.doesNotMatch(text, /Local view|A=you/)
})

test('terrain-only event notifications list changed cells compactly', () => {
  const previousState = baseState()
  const nextState = baseState()
  const row = 1 - nextState.view.y0
  const col = 2 - nextState.view.x0
  nextState.view.tiles[row][col] = 16
  nextState.view.walkable[row][col] = false
  const event = detectNeighborhoodChange(snapshotNeighborhood(previousState), snapshotNeighborhood(nextState))
  const text = formatEventNotifications(withLevels(event, 3), nextState)
  assert.match(text, /- \[event:terrain_changed\]\[level:3\] Nearby terrain changed at 1 cell:/)
  assert.match(text, /  - \(2, 1\): tile 0 \(walkable\) -> tile 16 \(blocked\)/)
})

test('semantic fingerprints ignore revision-derived details and use the documented semantic fields', () => {
  const self = { actorId: 'ai-1', x: 1, y: 0 }
  const leftA = { type: 'actor_left', actorId: 'human-1', from: { x: 2, y: 0 }, to: { x: 3, y: 0 } }
  const leftB = { type: 'actor_left', actorId: 'human-1', from: { x: 2, y: 0 }, to: { x: 9, y: 9 } }
  assert.equal(semanticFingerprint(leftA, self), semanticFingerprint(leftB, self))
  assert.notEqual(
    semanticFingerprint(leftA, self),
    semanticFingerprint({ ...leftA, from: { x: 2, y: 1 } }, self),
  )
  assert.equal(
    semanticFingerprint({ type: 'actor_entered', actorId: 'human-1', from: { x: 4, y: 0 }, to: { x: 2, y: 0 } }, self),
    semanticFingerprint({ type: 'actor_entered', actorId: 'human-1', from: { x: 9, y: 9 }, to: { x: 2, y: 0 } }, self),
  )
  assert.notEqual(
    semanticFingerprint({ type: 'actor_entered', actorId: 'human-1', to: { x: 2, y: 0 } }, self),
    semanticFingerprint({ type: 'actor_entered', actorId: 'human-1', to: { x: 2, y: 1 } }, self),
  )
  assert.notEqual(
    semanticFingerprint({ type: 'actor_moved', actorId: 'human-1', from: { x: 2, y: 0 }, to: { x: 2, y: 1 } }, self),
    semanticFingerprint({ type: 'actor_moved', actorId: 'human-1', from: { x: 2, y: 0 }, to: { x: 2, y: 2 } }, self),
  )
  assert.notEqual(semanticFingerprint(leftA, self), semanticFingerprint(leftA, { ...self, x: 0 }))

  const change = (x, tile, walkable) => ({
    x,
    y: 1,
    from: { tile: 1, walkable: true },
    to: { tile, walkable },
  })
  const a = change(1, 2, true)
  const b = change(2, 4, true)
  assert.equal(
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [a, b] }, self),
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [{ ...b, from: { ...b.from } }, { ...a }] }, self),
  )
  assert.notEqual(
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [a, b] }, self),
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [a, change(2, 4, false)] }, self),
  )
  assert.notEqual(
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [a] }, self),
    semanticFingerprint({ type: 'terrain_changed', terrainChanges: [change(3, 2, true)] }, self),
  )
  assert.doesNotMatch(semanticFingerprint(leftA, self), /revision|time/i)
})

test('level 4 special entries get a marker, are prioritized first, and keep normal lines unchanged', () => {
  const state = baseState()
  const normal = {
    type: 'actor_entered',
    level: 2,
    actorId: 'human-1',
    actor: { actorId: 'human-1', kind: 'human', name: 'Human' },
    from: { x: 5, y: 0 },
    to: { x: 2, y: 0 },
  }
  const special = {
    type: 'terrain_changed',
    level: 4,
    terrainChanges: [{
      x: 2,
      y: 1,
      from: { tile: 1, walkable: true },
      to: { tile: 2, walkable: true },
    }],
  }
  const text = formatEventNotifications([normal, special], state)
  assert.match(
    text,
    /^\[Yam Adventure\]\[world:test world\]\[worldId:world-7\]\[v:7\] 2 automatic game events \(not a user message\): 1 special event prioritized first\.\n/,
  )
  const lines = text.split('\n')
  const specialLine = lines.findIndex((line) => line.includes('[event:terrain_changed]'))
  const normalLine = lines.findIndex((line) => line.includes('[event:actor_entered]'))
  assert.ok(specialLine >= 0 && normalLine >= 0)
  assert.ok(specialLine < normalLine, 'special event must be listed before the ordinary event')
  assert.match(lines[specialLine], /^- \[event:terrain_changed\]\[level:4\]\[special\] Nearby terrain changed at 1 cell:/)
  assert.match(lines[normalLine], /^- \[event:actor_entered\]\[level:2\] Human \(human, id human-1\) entered/)
  assert.equal(lines[normalLine].includes('[special]'), false)
})
