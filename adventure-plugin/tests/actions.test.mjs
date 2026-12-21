import test from 'node:test'
import assert from 'node:assert/strict'
import { followActor } from '../lib/adventure-actions.js'

function makeState({ self = { x: 0, y: 0 }, target = { x: 5, y: 0 } } = {}) {
  return {
    self: { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', ...self },
    actors: [
      { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', ...self },
      { actorId: 'human-1', kind: 'human', name: 'Human', ...target },
    ],
  }
}

function makeService(state, { blocked = [] } = {}) {
  const blockedCells = new Set(blocked.map(([x, y]) => `${x},${y}`))
  const calls = []
  return {
    state,
    calls,
    async move({ dx, dy, steps }) {
      calls.push({ dx, dy, steps })
      let moved = 0
      for (let i = 0; i < steps; i += 1) {
        const nextX = state.self.x + dx
        const nextY = state.self.y + dy
        const blocker = state.actors.find((actor) => actor.actorId !== 'ai-1'
          && actor.x === nextX && actor.y === nextY)
        if (blocker || blockedCells.has(`${nextX},${nextY}`)) {
          return {
            result: {
              moved,
              blockedBy: blocker
                ? { kind: 'actor', actorId: blocker.actorId, name: blocker.name }
                : { kind: 'terrain' },
            },
            state,
          }
        }
        state.self.x = nextX
        state.self.y = nextY
        moveActor(state, 'ai-1', nextX, nextY)
        moved += 1
      }
      return { result: { moved, blockedBy: null }, state }
    },
  }
}

function moveActor(state, actorId, x, y) {
  const actor = state.actors.find((item) => item.actorId === actorId)
  if (actor) {
    actor.x = x
    actor.y = y
  }
}

test('followActor closes an axis gap without entering the target tile', async () => {
  const state = makeState()
  const service = makeService(state)
  const result = await followActor(service, state, 'human-1')
  assert.equal(result.moved, 4)
  assert.equal(result.stopped, null)
  assert.deepEqual({ x: state.self.x, y: state.self.y }, { x: 4, y: 0 })
  assert.deepEqual(service.calls, [{ dx: 1, dy: 0, steps: 4 }])
})

test('followActor alternates diagonal and straight movement and stabilizes', async () => {
  const state = makeState({ target: { x: 3, y: 1 } })
  const service = makeService(state)
  const result = await followActor(service, state, 'human-1')
  assert.equal(result.moved, 2)
  assert.equal(result.stopped, null)
  assert.deepEqual({ x: state.self.x, y: state.self.y }, { x: 2, y: 1 })
  assert.deepEqual(service.calls, [
    { dx: 1, dy: 1, steps: 1 },
    { dx: 1, dy: 0, steps: 1 },
  ])
})

test('followActor stops when blocked, adjacent or over budget', async () => {
  const blockedState = makeState({ target: { x: 5, y: 0 } })
  const blocked = makeService(blockedState, { blocked: [[1, 0]] })
  const blockedResult = await followActor(blocked, blockedState, 'human-1')
  assert.equal(blockedResult.moved, 0)
  assert.equal(blockedResult.stopped.kind, 'terrain')

  const adjacentState = makeState({ target: { x: 1, y: 0 } })
  const adjacent = makeService(adjacentState)
  const adjacentResult = await followActor(adjacent, adjacentState, 'human-1')
  assert.equal(adjacentResult.moved, 0)
  assert.equal(adjacent.calls.length, 0)

  const farState = makeState({ target: { x: 50, y: 0 } })
  const far = makeService(farState)
  const budget = await followActor(far, farState, 'human-1', { maxMoves: 1 })
  assert.equal(budget.stopped, 'limit')
  assert.equal(budget.moves, 1)
  assert.equal(farState.self.x, 30)
})

test('followActor returns missing-actor when the target is gone', async () => {
  const state = makeState()
  const result = await followActor(makeService(state), state, 'missing')
  assert.equal(result.stopped, 'missing-actor')
  assert.equal(result.moved, 0)
})
