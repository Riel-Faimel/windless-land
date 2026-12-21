/**
 * Presentation helpers for the Adventure AI tools. These functions take only
 * the canonical state returned by an AdventureService adapter.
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
  place(state.human, 'H')
  place(state.companion, 'A')
  return rows.map((row) => row.join(''))
}

function isInView(actor, view) {
  if (!actor || !view) return false
  return actor.x >= view.x0
    && actor.x < view.x0 + view.width
    && actor.y >= view.y0
    && actor.y < view.y0 + view.height
}

export function formatState(state) {
  const lines = []
  const hasCompanion = Boolean(state.companion)
  const chunks = Number.isInteger(state.generatedChunks) ? state.generatedChunks : 0
  const revision = Number.isInteger(state.revision) ? state.revision : 0
  const worldName = state.worldName || state.seed || 'unknown'
  const worldId = state.worldId || 'unknown'
  lines.push(`Adventure world "${worldName}" [worldId ${worldId}] · seed "${state.seed}" · revision ${revision} · ${chunks} chunk${chunks === 1 ? '' : 's'} generated`)

  const human = state.human
  if (hasCompanion) {
    const companion = state.companion
    const dx = human.x - companion.x
    const dy = human.y - companion.y
    const outside = isInView(human, state.view) ? '' : '; outside this local view'
    lines.push(`You (${companion.name}) are at (${companion.x}, ${companion.y}). The human is at (${human.x}, ${human.y}), ${relativePhrase(dx, dy)} (dx=${signed(dx)}, dy=${signed(dy)})${outside}.`)
  } else {
    lines.push(`You have not joined this game yet. Call adventure_join to appear beside the human at (${human.x}, ${human.y}).`)
  }

  const view = state.view
  if (view) {
    lines.push('')
    lines.push(`Local view (x ${view.x0}..${view.x0 + view.width - 1}, y ${view.y0}..${view.y0 + view.height - 1}; rows increase south; A=you, H=human, .=walkable, #=blocked):`)
    lines.push(...mapRows(state))
  }
  return lines.join('\n')
}

function blockedReason(blocked) {
  if (blocked === 'human') return 'the human is in the way'
  if (blocked === 'terrain') return 'the terrain is blocked'
  return blocked || 'the path is blocked'
}

export function formatMoveResult(result, dx, dy) {
  const moved = result && Number.isInteger(result.moved) ? result.moved : 0
  const blocked = result && typeof result.blocked === 'string' ? result.blocked : null
  const direction = directionName(dx, dy)
  if (moved > 0) {
    let text = `Moved ${moved} tile${moved === 1 ? '' : 's'} ${direction}.`
    if (blocked) text += ` Then stopped: ${blockedReason(blocked)}.`
    return text
  }
  return `Could not move: ${blockedReason(blocked)}.`
}
