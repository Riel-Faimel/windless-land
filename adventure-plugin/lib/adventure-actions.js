/**
 * Fixed plugin-side actions that do not need to wake the model.
 */

/**
 * Move the controlled actor toward another actor until adjacent, blocked, or
 * the move budget is spent. Each step uses the latest state; the service is
 * already bound to the caller's actor.
 *
 * @param {{ move: Function }} service
 * @param {object} state
 * @param {string} targetActorId
 * @param {{ maxMoves?: number, signal?: AbortSignal }} [options]
 */
export async function followActor(
  service,
  state,
  targetActorId,
  { maxMoves = 16, signal } = {},
) {
  let current = state
  let totalMoved = 0
  let moves = 0

  for (; moves < maxMoves; moves += 1) {
    const self = current?.self
    const actors = Array.isArray(current?.actors) ? current.actors : []
    const target = actors.find((actor) => actor && actor.actorId === targetActorId)
    if (!self || !target) {
      return { moved: totalMoved, moves, stopped: 'missing-actor', state: current }
    }
    const dx = target.x - self.x
    const dy = target.y - self.y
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
        stopped: result?.result?.blockedBy || null,
        state: current,
      }
    }
    if (!result?.state) {
      return { moved: totalMoved, moves: moves + 1, stopped: null, state: current }
    }
  }

  return { moved: totalMoved, moves, stopped: 'limit', state: current }
}
