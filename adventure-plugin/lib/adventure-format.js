/**
 * Presentation helpers for the Adventure AI tools. These functions take only
 * the canonical actor view returned by an AdventureService adapter.
 */

export function signed(value) {
  if (value > 0) return `+${value}`
  if (value < 0) return `${value}`
  return '0'
}

export function directionName(dx, dy) {
  let vertical = ''
  let horizontal = ''
  if (dy < 0) vertical = 'north'
  else if (dy > 0) vertical = 'south'
  if (dx < 0) horizontal = 'west'
  else if (dx > 0) horizontal = 'east'
  return `${vertical}${horizontal}` || 'nowhere'
}

export function relativePhrase(dx, dy) {
  if (dx === 0 && dy === 0) return 'in the same cell'
  const parts = []
  if (dx !== 0) {
    const n = Math.abs(dx)
    parts.push(`${n} tile${n === 1 ? '' : 's'} ${dx > 0 ? 'east' : 'west'}`)
  }
  if (dy !== 0) {
    const n = Math.abs(dy)
    parts.push(`${n} tile${n === 1 ? '' : 's'} ${dy > 0 ? 'south' : 'north'}`)
  }
  return parts.join(' and ')
}

function actorKind(actor) {
  return typeof actor?.kind === 'string' ? actor.kind : 'actor'
}

function mapRows(state) {
  const view = state.view
  if (!view || !Array.isArray(view.walkable)) return []
  const rows = view.walkable.map((row) => row.map((walkable) => (walkable ? '.' : '#')).join('').split(''))
  const place = (actor, glyph) => {
    if (!actor || !Number.isInteger(actor.x) || !Number.isInteger(actor.y)) return
    const row = actor.y - view.y0
    const col = actor.x - view.x0
    if (row < 0 || row >= rows.length || col < 0 || col >= rows[row].length) return
    rows[row][col] = glyph
  }
  for (const actor of Array.isArray(state.actors) ? state.actors : []) {
    if (!actor) continue
    if (actor.actorId === state.selfActorId) place(actor, 'A')
    else if (actorKind(actor) === 'human') place(actor, 'H')
    else place(actor, 'C')
  }
  return rows.map((row) => row.join(''))
}

function isInView(actor, view) {
  if (!actor || !view) return false
  return actor.x >= view.x0
    && actor.x < view.x0 + view.width
    && actor.y >= view.y0
    && actor.y < view.y0 + view.height
}

function describeOthers(state, limit = 12) {
  const self = state.self
  const others = (Array.isArray(state.actors) ? state.actors : [])
    .filter((actor) => actor && actor.actorId !== self?.actorId)
    .map((actor) => ({
      actor,
      distance: self
        ? Math.max(Math.abs(actor.x - self.x), Math.abs(actor.y - self.y))
        : Number.MAX_SAFE_INTEGER,
    }))
    .sort((a, b) => a.distance - b.distance)
  if (others.length === 0) return ['No other actors are in this world.']
  const lines = ['Other actors:']
  for (const { actor, distance } of others.slice(0, limit)) {
    const relative = self ? relativePhrase(actor.x - self.x, actor.y - self.y) : `(${actor.x}, ${actor.y})`
    const outside = !isInView(actor, state.view) ? '; outside this local view' : ''
    lines.push(
      `- ${actor.name} (${actorKind(actor)}, id ${actor.actorId}) at (${actor.x}, ${actor.y}), ${relative}`
      + `${self ? ` (dx=${signed(actor.x - self.x)}, dy=${signed(actor.y - self.y)})` : ''}`
      + `${distance === Number.MAX_SAFE_INTEGER ? '' : `, distance ${distance}`}${outside}.`,
    )
  }
  if (others.length > limit) lines.push(`- ... and ${others.length - limit} more actors.`)
  return lines
}

export function formatState(state) {
  const lines = []
  const chunks = Number.isInteger(state.generatedChunks) ? state.generatedChunks : 0
  const revision = Number.isInteger(state.revision) ? state.revision : 0
  const worldName = state.worldName || state.seed || 'unknown'
  const worldId = state.worldId || 'unknown'
  lines.push(`Adventure world "${worldName}" [worldId ${worldId}] · seed "${state.seed}" · revision ${revision} · ${chunks} chunk${chunks === 1 ? '' : 's'} generated`)

  const self = state.self
  if (!self) {
    lines.push('Your bound actor is not present in the running world. Call adventure_join to bind a current actor.')
  } else {
    lines.push(`You (${self.name}, ${actorKind(self)}, id ${self.actorId}) are at (${self.x}, ${self.y}), steps ${self.steps}.`)
    lines.push(...describeOthers(state))
  }

  const view = state.view
  if (view && self) {
    lines.push('')
    lines.push(`Local view (x ${view.x0}..${view.x0 + view.width - 1}, y ${view.y0}..${view.y0 + view.height - 1}; rows increase south; A=you, H=other human, C=other AI, .=walkable, #=blocked):`)
    lines.push(...mapRows(state))
  }
  return lines.join('\n')
}

function blockedReason(blocked) {
  if (!blocked) return 'the path is blocked'
  if (blocked.kind === 'actor') {
    return `${blocked.name || 'Another actor'} (${blocked.actorId || 'unknown'}) is in the way`
  }
  if (blocked.kind === 'terrain') return 'the terrain is blocked'
  return `${blocked.kind || 'unknown'} is in the way`
}

export function formatMoveResult(result, dx, dy) {
  const moved = result && Number.isInteger(result.moved) ? result.moved : 0
  const blocked = result ? result.blockedBy || null : null
  const direction = directionName(dx, dy)
  if (moved > 0) {
    let text = `Moved ${moved} tile${moved === 1 ? '' : 's'} ${direction}.`
    if (blocked) text += ` Then stopped: ${blockedReason(blocked)}.`
    return text
  }
  return `Could not move: ${blockedReason(blocked)}.`
}

const ITEM_NAMES = Object.freeze({
  flower_cluster: '花簇',
  raspberry: '树莓',
})

export const INVENTORY_SLOTS = Object.freeze({ hotbar: 9, backpack: 27 })

function itemDisplayName(item) {
  const name = typeof item === 'string' ? ITEM_NAMES[item] : undefined
  return name ? `${name} (${item})` : String(item)
}

function stackSummary(stack) {
  const count = Number.isInteger(stack?.count) ? stack.count : 1
  return `${itemDisplayName(stack?.item)} x${count}`
}

/**
 * Render the actor's inventory payload (9-slot hotbar + 27-slot backpack).
 * Only occupied slots are listed, using 1-based slot numbers.
 */
export function formatInventory(inventory) {
  const lines = ['Inventory (hotbar 9 slots, backpack 27 slots):']
  for (const [container, label] of [['hotbar', 'Hotbar'], ['backpack', 'Backpack']]) {
    const slots = Array.isArray(inventory?.[container]) ? inventory[container] : []
    const parts = []
    for (let index = 0; index < slots.length; index += 1) {
      const stack = slots[index]
      if (!stack || typeof stack !== 'object' || typeof stack.item !== 'string') continue
      parts.push(`${index + 1}. ${stackSummary(stack)}`)
    }
    lines.push(`${label}: ${parts.length > 0 ? parts.join(', ') : 'empty'}`)
  }
  return lines.join('\n')
}

function harvestSourcePhrase(source) {
  if (!source || typeof source !== 'object') return 'the ground'
  const position = Number.isInteger(source.x) && Number.isInteger(source.y)
    ? ` at (${source.x}, ${source.y})`
    : ''
  if (source.kind === 'flower') return `a flower${position}`
  if (source.kind === 'entity' && source.type === 'raspberry_bush') {
    return `a raspberry bush${position}`
  }
  if (source.kind === 'entity') return `a harvestable entity${position}`
  return `the ground${position}`
}

export function formatInteractResult(result) {
  const collected = result && typeof result === 'object' ? result.collected : null
  if (!collected || typeof collected !== 'object' || typeof collected.item !== 'string') {
    if (result?.reason === 'inventory_full') {
      return 'Nothing was collected: your inventory is full.'
    }
    return 'Nothing was collected: no harvestable flower or berry bush is in reach.'
  }
  const count = Number.isInteger(collected.count) ? collected.count : 1
  return `Collected ${count} ${itemDisplayName(collected.item)} from ${harvestSourcePhrase(collected.source)}.`
}
