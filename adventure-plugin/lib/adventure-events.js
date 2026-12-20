import { formatState, relativePhrase } from './adventure-format.js'

export const WATCH_RADIUS = 2

export function chebyshev(dx, dy) {
  return Math.max(Math.abs(dx), Math.abs(dy))
}

function snapshotTerrain(state, radius) {
  const companion = state.companion
  const view = state.view
  if (!view || !Array.isArray(view.tiles) || !Array.isArray(view.walkable)) return []
  const cells = []
  for (let dy = -radius; dy <= radius; dy += 1) {
    for (let dx = -radius; dx <= radius; dx += 1) {
      const x = companion.x + dx
      const y = companion.y + dy
      const row = y - view.y0
      const col = x - view.x0
      if (row < 0 || row >= view.tiles.length) continue
      if (!Array.isArray(view.tiles[row]) || col < 0 || col >= view.tiles[row].length) continue
      cells.push({
        x,
        y,
        tile: view.tiles[row][col],
        walkable: Boolean(view.walkable[row]?.[col]),
      })
    }
  }
  return cells
}

export function snapshotNeighborhood(state, radius = WATCH_RADIUS) {
  if (!state || !state.companion) return null
  const human = state.human
    ? { x: state.human.x, y: state.human.y }
    : null
  return {
    radius,
    companion: { x: state.companion.x, y: state.companion.y },
    human,
    terrain: snapshotTerrain(state, radius),
  }
}

function terrainChanges(previous, current) {
  if (previous.terrain.length === 0 || current.terrain.length === 0) return []
  const previousByCell = new Map(previous.terrain.map((cell) => [`${cell.x},${cell.y}`, cell]))
  const changes = []
  for (const cell of current.terrain) {
    const before = previousByCell.get(`${cell.x},${cell.y}`)
    if (!before) continue
    if (before.tile !== cell.tile || before.walkable !== cell.walkable) {
      changes.push({ x: cell.x, y: cell.y, from: before, to: cell })
    }
  }
  return changes
}

/**
 * Compare two snapshots taken around the same companion cell. A companion move
 * is a refresh of the watcher, not an event for the agent that made the move.
 */
export function detectNeighborhoodChange(previous, current) {
  if (!previous || !current) return null
  if (previous.companion.x !== current.companion.x || previous.companion.y !== current.companion.y) {
    return null
  }

  const companion = current.companion
  let human = null
  if (previous.human && current.human
    && (previous.human.x !== current.human.x || previous.human.y !== current.human.y)) {
    const insideBefore = chebyshev(previous.human.x - companion.x, previous.human.y - companion.y) <= current.radius
    const insideAfter = chebyshev(current.human.x - companion.x, current.human.y - companion.y) <= current.radius
    if (insideBefore || insideAfter) {
      human = {
        from: previous.human,
        to: current.human,
        insideBefore,
        insideAfter,
      }
    }
  }

  const terrain = terrainChanges(previous, current)
  if (!human && terrain.length === 0) return null
  return {
    type: 'nearby-change',
    radius: current.radius,
    companion,
    human,
    terrainChanges: terrain,
  }
}

function describeTerrain(cell) {
  return `tile ${cell.tile} (${cell.walkable ? 'walkable' : 'blocked'})`
}

export function formatNearbyEvent(event, state) {
  const lines = []
  const revision = Number.isInteger(state.revision) ? state.revision : 0
  const side = event.radius * 2 + 1
  lines.push(`[Yam Adventure][event:nearby-change][v:${revision}] Nearby change within ${event.radius} tiles (${side}x${side} area) of your companion.`)

  if (event.human) {
    const companion = state.companion
    const { from, to, insideBefore, insideAfter } = event.human
    let movement = 'moved within'
    if (!insideBefore && insideAfter) movement = 'entered'
    else if (insideBefore && !insideAfter) movement = 'left'
    const fromPhrase = relativePhrase(from.x - companion.x, from.y - companion.y)
    const toPhrase = relativePhrase(to.x - companion.x, to.y - companion.y)
    lines.push(`The human ${movement} your ${event.radius}-tile watch area: (${from.x}, ${from.y}) -> (${to.x}, ${to.y}).`)
    lines.push(`Relative to you: ${fromPhrase} (${insideBefore ? 'inside' : 'outside'}) -> ${toPhrase} (${insideAfter ? 'inside' : 'outside'}).`)
  }

  if (event.terrainChanges.length > 0) {
    const count = event.terrainChanges.length
    lines.push(`Nearby terrain changed at ${count} cell${count === 1 ? '' : 's'}:`)
    for (const change of event.terrainChanges.slice(0, 8)) {
      lines.push(`- (${change.x}, ${change.y}): ${describeTerrain(change.from)} -> ${describeTerrain(change.to)}`)
    }
    if (count > 8) lines.push(`- ... and ${count - 8} more`)
  }

  lines.push('This is an automatic game event, not a message from the human. Respond only if it makes sense in the moment. Use adventure_get_state if you need a fresh view, and adventure_say to speak in the game window.')
  lines.push('')
  lines.push(formatState(state))
  return lines.join('\n')
}
