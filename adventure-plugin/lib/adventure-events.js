import { relativePhrase, signed } from './adventure-format.js'

export const WATCH_RADIUS = 2

export function chebyshev(dx, dy) {
  return Math.max(Math.abs(dx), Math.abs(dy))
}

function snapshotTerrain(state, radius) {
  const companion = state.companion
  const view = state.area || state.view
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

/**
 * Split one watcher change into typed, policy-matchable events.
 * @param {object | null} event
 * @returns {Array<{ type: string, human?: object, terrainChanges?: object[] }>}
 */
export function classifyNeighborhoodEvent(event) {
  if (!event) return []
  const events = []
  if (event.human) {
    let type = 'human_moved'
    if (!event.human.insideBefore && event.human.insideAfter) type = 'human_entered'
    else if (event.human.insideBefore && !event.human.insideAfter) type = 'human_left'
    events.push({ type, human: event.human })
  }
  if (Array.isArray(event.terrainChanges) && event.terrainChanges.length > 0) {
    events.push({ type: 'terrain_changed', terrainChanges: event.terrainChanges })
  }
  return events
}

function describeTerrain(cell) {
  return `tile ${cell.tile} (${cell.walkable ? 'walkable' : 'blocked'})`
}

function describeMovement(event) {
  const { insideBefore, insideAfter } = event
  if (!insideBefore && insideAfter) return 'entered'
  if (insideBefore && !insideAfter) return 'left'
  return 'moved within'
}

/**
 * Format the compact batch that reaches the agent. The full map stays behind
 * adventure_get_state; this keeps automatic events short.
 * @param {Array<{ type: string, level: number, human?: object, terrainChanges?: object[] }>} events
 * @param {object} state
 */
export function formatEventNotifications(events, state) {
  if (!Array.isArray(events) || events.length === 0) return ''
  const revision = Number.isInteger(state.revision) ? state.revision : 0
  const radius = Number.isInteger(state.radius) ? state.radius : WATCH_RADIUS
  const worldName = state.worldName || state.seed || 'unknown'
  const worldId = state.worldId || 'unknown'
  const lines = []
  lines.push(
    `[Yam Adventure][world:${worldName}][worldId:${worldId}][v:${revision}] ${events.length} automatic game event${events.length === 1 ? '' : 's'} (not a message from the human):`,
  )

  for (const entry of events) {
    if (entry.human) {
      const { from, to, insideBefore, insideAfter } = entry.human
      const companion = state.companion
      const fromPhrase = companion
        ? relativePhrase(from.x - companion.x, from.y - companion.y)
        : `(${from.x}, ${from.y})`
      const toPhrase = companion
        ? relativePhrase(to.x - companion.x, to.y - companion.y)
        : `(${to.x}, ${to.y})`
      lines.push(
        `- [event:${entry.type}][level:${entry.level}] The human ${describeMovement(entry.human)} your ${radius}-tile watch area: (${from.x}, ${from.y}) -> (${to.x}, ${to.y}). Relative to you: ${fromPhrase} (${insideBefore ? 'inside' : 'outside'}) -> ${toPhrase} (${insideAfter ? 'inside' : 'outside'}).`,
      )
    }
    if (Array.isArray(entry.terrainChanges) && entry.terrainChanges.length > 0) {
      const count = entry.terrainChanges.length
      lines.push(
        `- [event:terrain_changed][level:${entry.level}] Nearby terrain changed at ${count} cell${count === 1 ? '' : 's'}:`,
      )
      for (const change of entry.terrainChanges.slice(0, 8)) {
        lines.push(`  - (${change.x}, ${change.y}): ${describeTerrain(change.from)} -> ${describeTerrain(change.to)}`)
      }
      if (count > 8) lines.push(`  - ... and ${count - 8} more`)
    }
  }

  const companion = state.companion
  const human = state.human
  if (companion && human) {
    const dx = human.x - companion.x
    const dy = human.y - companion.y
    lines.push(
      `You (${companion.name}) are at (${companion.x}, ${companion.y}). The human is at (${human.x}, ${human.y}), ${relativePhrase(dx, dy)} (dx=${signed(dx)}, dy=${signed(dy)}).`,
    )
  } else if (human) {
    lines.push(`The human is at (${human.x}, ${human.y}); your companion has not joined yet.`)
  }

  lines.push('Use adventure_get_state if you need a map; use adventure_say to speak. Respond only if it makes sense in the moment.')
  return lines.join('\n')
}
