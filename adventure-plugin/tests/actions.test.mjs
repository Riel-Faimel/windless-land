import test from 'node:test'
import assert from 'node:assert/strict'
import { followHuman } from '../lib/adventure-actions.js'

function makeService({ human, companion, blocked = [] }) {
  const state = {
    human: { ...human },
    companion: { ...companion },
  }
  const blockedCells = new Set(blocked.map(([x, y]) => `${x},${y}`))
  const calls = []
  return {
    state,
    calls,
    async move({ dx, dy, steps }) {
      calls.push({ dx, dy, steps })
      let moved = 0
      for (let i = 0; i < steps; i += 1) {
        const nextX = state.companion.x + dx
        const nextY = state.companion.y + dy
        if ((nextX === state.human.x && nextY === state.human.y)
          || blockedCells.has(`${nextX},${nextY}`)) {
          return { result: { moved, blocked: blockedCells.has(`${nextX},${nextY}`) ? 'terrain' : 'human' }, state: { ...state } }
        }
        state.companion.x = nextX
        state.companion.y = nextY
        moved += 1
      }
      return { result: { moved, blocked: null }, state: { ...state } }
    },
  }
}

test('followHuman closes an axis gap without entering the human tile', async () => {
  const service = makeService({ human: { x: 5, y: 0 }, companion: { x: 0, y: 0 } })
  const result = await followHuman(service, service.state)
  assert.equal(result.moved, 4)
  assert.equal(result.stopped, null)
  assert.deepEqual(service.state.companion, { x: 4, y: 0 })
  assert.deepEqual(service.calls, [{ dx: 1, dy: 0, steps: 4 }])
})

test('followHuman alternates diagonal and straight movement and stabilizes', async () => {
  const service = makeService({ human: { x: 3, y: 1 }, companion: { x: 0, y: 0 } })
  const result = await followHuman(service, service.state)
  assert.equal(result.moved, 2)
  assert.equal(result.stopped, null)
  assert.deepEqual(service.state.companion, { x: 2, y: 1 })
  assert.deepEqual(service.calls, [
    { dx: 1, dy: 1, steps: 1 },
    { dx: 1, dy: 0, steps: 1 },
  ])
})

test('followHuman stops without looping when the path is blocked or already adjacent', async () => {
  const blocked = makeService({
    human: { x: 5, y: 0 },
    companion: { x: 0, y: 0 },
    blocked: [[1, 0]],
  })
  const blockedResult = await followHuman(blocked, blocked.state)
  assert.equal(blockedResult.moved, 0)
  assert.equal(blockedResult.stopped, 'terrain')
  assert.equal(blocked.calls.length, 1)

  const adjacent = makeService({ human: { x: 1, y: 0 }, companion: { x: 0, y: 0 } })
  const adjacentResult = await followHuman(adjacent, adjacent.state)
  assert.equal(adjacentResult.moved, 0)
  assert.equal(adjacent.calls.length, 0)
})

test('followHuman respects the move budget for a distant human', async () => {
  const service = makeService({ human: { x: 50, y: 0 }, companion: { x: 0, y: 0 } })
  const result = await followHuman(service, service.state, { maxMoves: 1 })
  assert.equal(result.stopped, 'limit')
  assert.equal(result.moves, 1)
  assert.deepEqual(service.state.companion, { x: 30, y: 0 })
})
