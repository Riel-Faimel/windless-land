import { relativePhrase, signed } from './adventure-format.js'

export const WATCH_RADIUS = 2

export function chebyshev(dx, dy) {
  return Math.max(Math.abs(dx), Math.abs(dy))
}

function stateSelf(state) {
  return state && state.self && typeof state.self === 'object' ? state.self : null
}

function stateActors(state) {
  return Array.isArray(state?.actors) ? state.actors : []
}

function snapshotTerrain(state, radius) {
  const self = stateSelf(state)
  const view = state.area || state.view
  if (!self || !view || !Array.isArray(view.tiles) || !Array.isArray(view.walkable)) return []
  const cells = []
  for (let dy = -radius; dy <= radius; dy += 1) {
    for (let dx = -radius; dx <= radius; dx += 1) {
      const x = self.x + dx
      const y = self.y + dy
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

/**
 * Snapshot the neighborhood around the bound actor. Other actors are tracked
 * by stable id even while outside the watch radius so enter/leave transitions
 * can be detected.
 */
export function snapshotNeighborhood(state, radius = WATCH_RADIUS) {
  const self = stateSelf(state)
  if (!self) return null
  const actors = {}
  for (const actor of stateActors(state)) {
    if (!actor || actor.actorId === self.actorId) continue
    if (!Number.isInteger(actor.x) || !Number.isInteger(actor.y)) continue
    actors[actor.actorId] = {
      actorId: actor.actorId,
      name: actor.name,
      kind: actor.kind,
      x: actor.x,
      y: actor.y,
    }
  }
  return {
    radius,
    self: { actorId: self.actorId, x: self.x, y: self.y },
    actors,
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
 * Compare two snapshots around the same actor. A move by the bound actor is a
 * refresh, not an event for that same agent.
 */
export function detectNeighborhoodChange(previous, current) {
  if (!previous || !current) return null
  if (previous.self.x !== current.self.x || previous.self.y !== current.self.y) {
    return null
  }
  const self = current.self
  const actorChanges = []
  for (const [actorId, actor] of Object.entries(current.actors)) {
    const before = previous.actors[actorId]
    if (before && before.x === actor.x && before.y === actor.y) continue
    const insideAfter = chebyshev(actor.x - self.x, actor.y - self.y) <= current.radius
    if (!before) {
      if (insideAfter) {
        actorChanges.push({
          actorId,
          actor,
          from: null,
          to: { x: actor.x, y: actor.y },
          insideBefore: false,
          insideAfter: true,
          appeared: true,
          disappeared: false,
        })
      }
      continue
    }
    const insideBefore = chebyshev(before.x - self.x, before.y - self.y) <= current.radius
    if (insideBefore || insideAfter) {
      actorChanges.push({
        actorId,
        actor,
        from: { x: before.x, y: before.y },
        to: { x: actor.x, y: actor.y },
        insideBefore,
        insideAfter,
        appeared: false,
        disappeared: false,
      })
    }
  }
  for (const [actorId, before] of Object.entries(previous.actors)) {
    if (current.actors[actorId]) continue
    const insideBefore = chebyshev(before.x - self.x, before.y - self.y) <= current.radius
    if (insideBefore) {
      actorChanges.push({
        actorId,
        actor: before,
        from: { x: before.x, y: before.y },
        to: null,
        insideBefore: true,
        insideAfter: false,
        appeared: false,
        disappeared: true,
      })
    }
  }
  const terrain = terrainChanges(previous, current)
  if (actorChanges.length === 0 && terrain.length === 0) return null
  return {
    type: 'nearby-change',
    radius: current.radius,
    self,
    actorChanges,
    terrainChanges: terrain,
  }
}

/**
 * Split one watcher delta into typed, policy-matchable events.
 * @param {object | null} event
 * @returns {Array<{ type: string, actorId?: string, actor?: object, terrainChanges?: object[] }>}
 */
export function classifyNeighborhoodEvent(event) {
  if (!event) return []
  const events = []
  for (const change of event.actorChanges || []) {
    let type = 'actor_moved'
    if (change.disappeared || (change.insideBefore && !change.insideAfter)) type = 'actor_left'
    else if (change.appeared || (!change.insideBefore && change.insideAfter)) type = 'actor_entered'
    events.push({
      type,
      actorId: change.actorId,
      actor: change.actor,
      from: change.from,
      to: change.to,
      insideBefore: change.insideBefore,
      insideAfter: change.insideAfter,
      appeared: Boolean(change.appeared),
      disappeared: Boolean(change.disappeared),
    })
  }
  if (Array.isArray(event.terrainChanges) && event.terrainChanges.length > 0) {
    events.push({ type: 'terrain_changed', terrainChanges: event.terrainChanges })
  }
  return events
}

function describeTerrain(cell) {
  return `tile ${cell.tile} (${cell.walkable ? 'walkable' : 'blocked'})`
}

function actorLabel(actor) {
  const kind = actor?.kind ? `, ${actor.kind}` : ''
  const id = actor?.actorId ? `, id ${actor.actorId}` : ''
  return `${actor?.name || 'an actor'} (${kind.slice(2)}${id})`
}

function describeActorEvent(entry, state) {
  const self = state?.self
  const actor = entry.actor || { actorId: entry.actorId }
  const name = actorLabel(actor)
  if (entry.type === 'actor_entered') {
    if (entry.from) {
      const toPhrase = self ? relativePhrase(entry.to.x - self.x, entry.to.y - self.y) : `(${entry.to.x}, ${entry.to.y})`
      return `${name} entered your watch area: (${entry.from.x}, ${entry.from.y}) -> (${entry.to.x}, ${entry.to.y}). Relative to you: ${toPhrase}.`
    }
    return `${name} appeared inside your watch area at (${entry.to.x}, ${entry.to.y}).`
  }
  if (entry.type === 'actor_left') {
    if (entry.to) {
      const fromPhrase = self ? relativePhrase(entry.from.x - self.x, entry.from.y - self.y) : `(${entry.from.x}, ${entry.from.y})`
      return `${name} left your watch area: (${entry.from.x}, ${entry.from.y}) -> (${entry.to.x}, ${entry.to.y}). Last known relative position: ${fromPhrase}.`
    }
    return `${name} disappeared from your watch area at (${entry.from.x}, ${entry.from.y}).`
  }
  const fromPhrase = self && entry.from ? relativePhrase(entry.from.x - self.x, entry.from.y - self.y) : null
  const toPhrase = self && entry.to ? relativePhrase(entry.to.x - self.x, entry.to.y - self.y) : null
  return `${name} moved within your watch area: (${entry.from.x}, ${entry.from.y}) -> (${entry.to.x}, ${entry.to.y})${toPhrase ? `, now ${toPhrase}` : ''}${fromPhrase ? ` (was ${fromPhrase})` : ''}.`
}

function describeOtherActors(state, limit = 8) {
  const self = state?.self
  const others = stateActors(state)
    .filter((actor) => actor && actor.actorId !== self?.actorId)
    .map((actor) => ({
      actor,
      distance: self && Number.isInteger(actor.x) && Number.isInteger(actor.y)
        ? chebyshev(actor.x - self.x, actor.y - self.y)
        : Number.MAX_SAFE_INTEGER,
    }))
    .sort((a, b) => a.distance - b.distance)
  if (others.length === 0) return ['No other actors are currently in the world.']
  const lines = ['Other actors:']
  for (const { actor, distance } of others.slice(0, limit)) {
    const relative = self && Number.isInteger(actor.x) && Number.isInteger(actor.y)
      ? relativePhrase(actor.x - self.x, actor.y - self.y)
      : `(${actor.x}, ${actor.y})`
    lines.push(`- ${actorLabel(actor)} at (${actor.x}, ${actor.y}), ${relative}${distance === Number.MAX_SAFE_INTEGER ? '' : ` (distance ${distance})`}.`)
  }
  if (others.length > limit) lines.push(`- ... and ${others.length - limit} more actors.`)
  return lines
}

/**
 * Format the compact batch that reaches the agent. The full map stays behind
 * adventure_get_state; this keeps automatic events short.
 * @param {Array<object>} events
 * @param {object} state
 */
export function formatEventNotifications(events, state) {
  if (!Array.isArray(events) || events.length === 0) return ''
  const revision = Number.isInteger(state.revision) ? state.revision : 0
  const radius = Number.isInteger(state.radius) ? state.radius : WATCH_RADIUS
  const worldName = state.worldName || state.seed || 'unknown'
  const worldId = state.worldId || 'unknown'
  const self = stateSelf(state)
  const lines = []
  lines.push(
    `[Yam Adventure][world:${worldName}][worldId:${worldId}][v:${revision}] ${events.length} automatic game event${events.length === 1 ? '' : 's'} (not a user message):`,
  )

  for (const entry of events) {
    if (entry.type === 'terrain_changed' && Array.isArray(entry.terrainChanges) && entry.terrainChanges.length > 0) {
      const count = entry.terrainChanges.length
      lines.push(
        `- [event:terrain_changed][level:${entry.level}] Nearby terrain changed at ${count} cell${count === 1 ? '' : 's'}:`,
      )
      for (const change of entry.terrainChanges.slice(0, 8)) {
        lines.push(`  - (${change.x}, ${change.y}): ${describeTerrain(change.from)} -> ${describeTerrain(change.to)}`)
      }
      if (count > 8) lines.push(`  - ... and ${count - 8} more`)
      continue
    }
    if (typeof entry.type === 'string' && entry.type.startsWith('actor_')) {
      lines.push(`- [event:${entry.type}][level:${entry.level}] ${describeActorEvent(entry, state)}`)
    }
  }

  if (self) {
    lines.push(`You (${self.name || 'your actor'}, id ${self.actorId}) are at (${self.x}, ${self.y}).`)
    lines.push(...describeOtherActors(state))
  } else {
    lines.push('Your bound actor is not present in the running world. Call adventure_join to bind a current actor.')
  }
  lines.push(`Watch radius: ${radius}. Use adventure_get_state if you need a map; use adventure_say to speak. Respond only if it makes sense in the moment.`)
  return lines.join('\n')
}
