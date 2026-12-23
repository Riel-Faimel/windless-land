import {
  chatMessageIdKey,
  normalizeChatMessages,
  relativePhrase,
  signed,
} from './adventure-format.js'

export const WATCH_RADIUS = 2

export function chebyshev(dx, dy) {
  return Math.max(Math.abs(dx), Math.abs(dy))
}

/**
 * Stable semantic identity of one typed watcher event. It deliberately ignores
 * revision and wall-clock time; actor_left uses only the old position (its
 * `to` position may keep moving after the actor has left).
 */
export function semanticFingerprint(component, self = null) {
  const type = component?.type ?? null
  const selfPart = self && typeof self === 'object'
    ? [self.actorId ?? null, self.x ?? null, self.y ?? null]
    : null
  const point = (value) => (value && typeof value === 'object'
    ? [value.x ?? null, value.y ?? null]
    : null)
  if (type === 'actor_left') {
    return JSON.stringify([type, component?.actorId ?? null, point(component?.from), selfPart])
  }
  if (type === 'actor_entered') {
    return JSON.stringify([type, component?.actorId ?? null, point(component?.to), selfPart])
  }
  if (type === 'actor_moved') {
    return JSON.stringify([
      type,
      component?.actorId ?? null,
      point(component?.from),
      point(component?.to),
      selfPart,
    ])
  }
  if (type === 'actor_said') {
    return JSON.stringify([
      type,
      component?.messageId ?? null,
      component?.actorId ?? null,
      selfPart,
    ])
  }
  if (type === 'terrain_changed') {
    const changes = Array.isArray(component?.terrainChanges) ? component.terrainChanges : []
    const cells = changes.map((cell) => [
      cell?.x ?? null,
      cell?.y ?? null,
      cell?.from?.tile ?? null,
      cell?.from?.walkable ?? null,
      cell?.to?.tile ?? null,
      cell?.to?.walkable ?? null,
    ]).sort((a, b) => {
      const byX = (a[0] ?? 0) - (b[0] ?? 0)
      if (byX !== 0) return byX
      const byY = (a[1] ?? 0) - (b[1] ?? 0)
      if (byY !== 0) return byY
      const left = JSON.stringify(a)
      const right = JSON.stringify(b)
      return left < right ? -1 : (left > right ? 1 : 0)
    })
    return JSON.stringify([type, selfPart, cells])
  }
  return JSON.stringify([type, selfPart])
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
    // Top-level public chat is already audience-filtered by the server; track
    // all of it by message id so speakers outside the 5x5 movement radius still
    // produce dialogue events. The first baseline simply records the history.
    chat: normalizeChatMessages(state?.chat),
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
  const self = current.self
  const previousChat = Array.isArray(previous.chat) ? previous.chat : []
  const currentChat = Array.isArray(current.chat) ? current.chat : []
  const previousChatIds = new Set(
    previousChat
      .filter((message) => message && typeof message === 'object')
      .map((message) => chatMessageIdKey(message.id)),
  )
  const seenChatIds = new Set()
  const chatChanges = []
  for (const message of currentChat) {
    if (!message || typeof message !== 'object') continue
    const key = chatMessageIdKey(message.id)
    if (previousChatIds.has(key) || seenChatIds.has(key)) continue
    seenChatIds.add(key)
    // Own messages never become events for the speaking agent.
    if (message.actorId === self.actorId) continue
    chatChanges.push(message)
  }
  if (previous.self.x !== current.self.x || previous.self.y !== current.self.y) {
    // A move by the bound actor is a baseline refresh: suppress movement and
    // terrain changes exactly as before, but do not lose new dialogue.
    if (chatChanges.length === 0) return null
    return {
      type: 'nearby-change',
      radius: current.radius,
      self,
      actorChanges: [],
      terrainChanges: [],
      chatChanges,
    }
  }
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
  if (actorChanges.length === 0 && terrain.length === 0 && chatChanges.length === 0) return null
  return {
    type: 'nearby-change',
    radius: current.radius,
    self,
    actorChanges,
    terrainChanges: terrain,
    chatChanges,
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
  for (const message of Array.isArray(event.chatChanges) ? event.chatChanges : []) {
    if (!message || typeof message !== 'object') continue
    events.push({
      type: 'actor_said',
      messageId: message.id,
      actorId: message.actorId,
      actor: {
        actorId: message.actorId,
        kind: message.kind,
        name: message.name,
        x: message.x,
        y: message.y,
      },
      name: message.name,
      kind: message.kind,
      x: message.x,
      y: message.y,
      text: message.text,
      at: message.at,
    })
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

function describeSaidEvent(entry, state) {
  const self = state?.self
  const actor = {
    actorId: entry.actorId ?? entry.actor?.actorId,
    kind: entry.kind ?? entry.actor?.kind,
    name: entry.name ?? entry.actor?.name,
    x: entry.x ?? entry.actor?.x,
    y: entry.y ?? entry.actor?.y,
  }
  const hasPosition = Number.isInteger(actor.x) && Number.isInteger(actor.y)
  const position = hasPosition ? ` at (${actor.x}, ${actor.y})` : ''
  const relative = hasPosition && self && Number.isInteger(self.x) && Number.isInteger(self.y)
    ? `, ${relativePhrase(actor.x - self.x, actor.y - self.y)}`
    : ''
  const messageId = entry.messageId !== undefined && entry.messageId !== null
    ? ` [msg:${entry.messageId}]`
    : ''
  const text = String(entry.text ?? '').replace(/[\r\n\t]+/g, ' ')
  return `${actorLabel(actor)} said${position}${relative}${messageId}: "${text}"`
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
  const specialCount = events.filter((entry) => entry?.level === 4).length
  let header = `[Yam Adventure][world:${worldName}][worldId:${worldId}][v:${revision}] ${events.length} automatic game event${events.length === 1 ? '' : 's'} (not a user message):`
  if (specialCount > 0) {
    header += ` ${specialCount} special event${specialCount === 1 ? '' : 's'} prioritized first.`
  }
  lines.push(header)
  // Stable sort: special (level 4) entries are presented before the rest.
  const ordered = [...events].sort(
    (a, b) => Number(b?.level === 4) - Number(a?.level === 4),
  )

  for (const entry of ordered) {
    const special = entry.level === 4 ? '[special]' : ''
    if (entry.type === 'terrain_changed' && Array.isArray(entry.terrainChanges) && entry.terrainChanges.length > 0) {
      const count = entry.terrainChanges.length
      lines.push(
        `- [event:terrain_changed][level:${entry.level}]${special} Nearby terrain changed at ${count} cell${count === 1 ? '' : 's'}:`,
      )
      for (const change of entry.terrainChanges.slice(0, 8)) {
        lines.push(`  - (${change.x}, ${change.y}): ${describeTerrain(change.from)} -> ${describeTerrain(change.to)}`)
      }
      if (count > 8) lines.push(`  - ... and ${count - 8} more`)
      continue
    }
    if (entry.type === 'actor_said') {
      lines.push(`- [event:actor_said][level:${entry.level}]${special} ${describeSaidEvent(entry, state)}`)
      continue
    }
    if (typeof entry.type === 'string' && entry.type.startsWith('actor_')) {
      lines.push(`- [event:${entry.type}][level:${entry.level}]${special} ${describeActorEvent(entry, state)}`)
    }
  }

  if (self) {
    lines.push(`You (${self.name || 'your actor'}, id ${self.actorId}) are at (${self.x}, ${self.y}).`)
    lines.push(...describeOtherActors(state))
  } else {
    lines.push('Your bound Adventure account character is not present in the running world (it may be offline or a different world may be running). Call adventure_login to sign in again; the plugin never creates a replacement character automatically.')
  }
  lines.push(`Watch radius: ${radius}. Use adventure_get_state if you need a map; use adventure_say to speak. Respond only if it makes sense in the moment.`)
  return lines.join('\n')
}
