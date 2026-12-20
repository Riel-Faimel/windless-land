import test from 'node:test'
import assert from 'node:assert/strict'
import {
  WATCH_RADIUS,
  detectNeighborhoodChange,
  formatNearbyEvent,
  snapshotNeighborhood,
} from '../lib/adventure-events.js'

function baseState({
  human = { x: 0, y: 0 },
  companion = { x: 1, y: 0 },
  tile = 0,
  walkable = true,
} = {}) {
  return {
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    human: { ...human, steps: 4, chunkX: 0, chunkY: 0 },
    companion: companion
      ? { ...companion, name: 'DeepSeek', steps: 0, chunkX: 0, chunkY: 0 }
      : null,
    humanOffset: null,
    view: {
      x0: companion ? companion.x - 10 : human.x - 10,
      y0: companion ? companion.y - 5 : human.y - 5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(tile)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(walkable)),
    },
  }
}

function moveHuman(state, x, y) {
  return {
    ...state,
    human: { ...state.human, x, y },
    view: {
      ...state.view,
      tiles: state.view.tiles.map((row) => [...row]),
      walkable: state.view.walkable.map((row) => [...row]),
    },
  }
}

test('snapshotNeighborhood covers the 5x5 area around the companion', () => {
  const snapshot = snapshotNeighborhood(baseState())
  assert.equal(snapshot.radius, WATCH_RADIUS)
  assert.equal(snapshot.companion.x, 1)
  assert.equal(snapshot.companion.y, 0)
  assert.deepEqual(snapshot.human, { x: 0, y: 0 })
  assert.equal(snapshot.terrain.length, 25)
  assert.ok(snapshot.terrain.some((cell) => cell.x === 3 && cell.y === 2))
  assert.ok(!snapshot.terrain.some((cell) => cell.x === 4))
  assert.equal(snapshotNeighborhood(baseState({ companion: null })), null)
})

test('human entering, leaving and moving within the watch area are distinct events', () => {
  const companion = { x: 1, y: 0 }
  const far = baseState({ human: { x: 5, y: 0 }, companion })
  const near = moveHuman(far, 2, 0)
  const entered = detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(near))
  assert.equal(entered.human.insideBefore, false)
  assert.equal(entered.human.insideAfter, true)
  assert.deepEqual(entered.human.from, { x: 5, y: 0 })
  assert.deepEqual(entered.human.to, { x: 2, y: 0 })

  const left = detectNeighborhoodChange(snapshotNeighborhood(near), snapshotNeighborhood(far))
  assert.equal(left.human.insideBefore, true)
  assert.equal(left.human.insideAfter, false)

  const movedWithin = moveHuman(near, 2, 1)
  const within = detectNeighborhoodChange(snapshotNeighborhood(near), snapshotNeighborhood(movedWithin))
  assert.equal(within.human.insideBefore, true)
  assert.equal(within.human.insideAfter, true)
  assert.deepEqual(within.human.to, { x: 2, y: 1 })

  const furtherAway = moveHuman(far, 6, 0)
  assert.equal(detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(furtherAway)), null)
})

test('companion movement is a baseline refresh, not an agent event', () => {
  const previous = snapshotNeighborhood(baseState())
  const moved = baseState({ companion: { x: 2, y: 0 } })
  assert.equal(detectNeighborhoodChange(previous, snapshotNeighborhood(moved)), null)
})

test('terrain changes in the 5x5 area are reported even without human movement', () => {
  const previousState = baseState()
  const nextState = baseState()
  const row = 1 - nextState.view.y0
  const col = 1 - nextState.view.x0
  nextState.view.tiles[row][col] = 16
  nextState.view.walkable[row][col] = false

  const event = detectNeighborhoodChange(snapshotNeighborhood(previousState), snapshotNeighborhood(nextState))
  assert.equal(event.human, null)
  assert.equal(event.terrainChanges.length, 1)
  assert.equal(event.terrainChanges[0].x, 1)
  assert.equal(event.terrainChanges[0].y, 1)
  assert.equal(event.terrainChanges[0].from.walkable, true)
  assert.equal(event.terrainChanges[0].to.walkable, false)
})

test('terrain changes outside the 5x5 area are ignored', () => {
  const previousState = baseState()
  const nextState = baseState()
  const row = 1 - nextState.view.y0
  const col = 4 - nextState.view.x0
  nextState.view.tiles[row][col] = 16
  nextState.view.walkable[row][col] = false
  assert.equal(detectNeighborhoodChange(snapshotNeighborhood(previousState), snapshotNeighborhood(nextState)), null)
})

test('nearby event text explains the change and includes the current state', () => {
  const far = baseState({ human: { x: 5, y: 0 } })
  const near = moveHuman(far, 2, 0)
  const event = detectNeighborhoodChange(snapshotNeighborhood(far), snapshotNeighborhood(near))
  const text = formatNearbyEvent(event, near)
  assert.match(text, /^\[Yam Adventure\]\[event:nearby-change\]\[v:7\] Nearby change within 2 tiles \(5x5 area\)/)
  assert.match(text, /The human entered your 2-tile watch area: \(5, 0\) -> \(2, 0\)\./)
  assert.match(text, /Relative to you: 4 tiles east \(outside\) -> 1 tile east \(inside\)\./)
  assert.match(text, /This is an automatic game event, not a message from the human\./)
  assert.match(text, /Adventure world · seed "test-seed" · revision 7/)
  assert.match(text, /A=you, H=human/)
})

test('terrain-only event text lists the changed cells', () => {
  const previousState = baseState()
  const nextState = baseState()
  const row = 1 - nextState.view.y0
  const col = 2 - nextState.view.x0
  nextState.view.tiles[row][col] = 16
  nextState.view.walkable[row][col] = false
  const event = detectNeighborhoodChange(snapshotNeighborhood(previousState), snapshotNeighborhood(nextState))
  const text = formatNearbyEvent(event, nextState)
  assert.match(text, /Nearby terrain changed at 1 cell:/)
  assert.match(text, /- \(2, 1\): tile 0 \(walkable\) -> tile 16 \(blocked\)/)
})
