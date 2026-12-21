/**
 * Fixed plugin-side actions that do not need to wake the model.
 */

/**
 * Move the companion toward the human until adjacent, blocked, or the move
 * budget is spent. Each step uses the latest state; it never lands on the
 * human's tile because the game API stops before it.
 *
 * @param {{ move: Function }} service
 * @param {object} state
 * @param {{ maxMoves?: number, signal?: AbortSignal, expectedWorldId?: string }} [options]
 */
export async function followHuman(
  service,
  state,
  { maxMoves = 16, signal, expectedWorldId } = {},
) {
  let current = state
  let totalMoved = 0
  let moves = 0
  const worldGuard = typeof expectedWorldId === 'string'
    ? expectedWorldId
    : (typeof state?.worldId === 'string' ? state.worldId : undefined)

  for (; moves < maxMoves; moves += 1) {
    const human = current?.human
    const companion = current?.companion
    if (!human || !companion) {
      return { moved: totalMoved, moves, stopped: 'missing-actor', state: current }
    }
    const dx = human.x - companion.x
    const dy = human.y - companion.y
    const distance = Math.max(Math.abs(dx), Math.abs(dy))
    if (distance <= 1) {
      return { moved: totalMoved, moves, stopped: null, state: current }
    }

    const directionX = Math.sign(dx)
    const directionY = Math.sign(dy)
    let steps
    if (dx !== 0 && dy !== 0) {
      steps = Math.min(Math.abs(dx), Math.abs(dy))
    } else {
      steps = Math.max(Math.abs(dx), Math.abs(dy)) - 1
    }
    steps = Math.max(1, Math.min(30, steps))

    const result = await service.move({
      dx: directionX,
      dy: directionY,
      steps,
      ...(signal ? { signal } : {}),
      ...(worldGuard ? { expectedWorldId: worldGuard } : {}),
    })
    const moved = result?.result && Number.isInteger(result.result.moved)
      ? result.result.moved
      : 0
    totalMoved += moved
    if (result?.state) current = result.state
    if (moved === 0) {
      return {
        moved: totalMoved,
        moves: moves + 1,
        stopped: result?.result?.blocked || null,
        state: current,
      }
    }
    if (!result?.state) {
      return { moved: totalMoved, moves: moves + 1, stopped: null, state: current }
    }
  }

  return { moved: totalMoved, moves, stopped: 'limit', state: current }
}
