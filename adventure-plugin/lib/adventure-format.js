/**
 * Presentation helpers for the Adventure AI tools. These functions take only
 * the canonical actor view returned by an AdventureService adapter.
 */

export function signed(value) {
  if (value > 0) return `+${value}`
  if (value < 0) return `${value}`
  return '0'
}

/** How many of the newest public chat messages formatState shows by default. */
export const RECENT_CHAT_LIMIT = 8

/** Stable comparison key for a chat message id (numeric or string ids). */
export function chatMessageIdKey(id) {
  return `${typeof id}:${String(id)}`
}

function validChatMessageId(id) {
  return (typeof id === 'string' && id.trim() !== '')
    || (typeof id === 'number' && Number.isFinite(id))
}

/**
 * Canonicalize the top-level public `state.chat` list. Messages are kept in
 * server order (oldest first); malformed entries and repeated ids are skipped.
 */
export function normalizeChatMessages(chat) {
  if (!Array.isArray(chat)) return []
  const messages = []
  const seen = new Set()
  for (const raw of chat) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
    const id = raw.id
    if (!validChatMessageId(id)) continue
    const actorId = typeof raw.actorId === 'string' ? raw.actorId : ''
    if (actorId.trim() === '') continue
    const key = chatMessageIdKey(id)
    if (seen.has(key)) continue
    seen.add(key)
    messages.push({
      id,
      at: (typeof raw.at === 'number' && Number.isFinite(raw.at)) || typeof raw.at === 'string'
        ? raw.at
        : null,
      actorId,
      name: typeof raw.name === 'string' && raw.name !== '' ? raw.name : actorId,
      kind: typeof raw.kind === 'string' && raw.kind !== '' ? raw.kind : 'actor',
      text: typeof raw.text === 'string' ? raw.text : '',
      x: Number.isInteger(raw.x) ? raw.x : null,
      y: Number.isInteger(raw.y) ? raw.y : null,
    })
  }
  return messages
}

/** Render only the newest RECENT_CHAT_LIMIT public messages as context. */
export function describeRecentChat(chat) {
  const messages = normalizeChatMessages(chat)
  if (messages.length === 0) return []
  const shown = messages.slice(-RECENT_CHAT_LIMIT)
  const omitted = messages.length - shown.length
  const header = omitted > 0
    ? `Recent public chat (latest ${shown.length} of ${messages.length}; ${omitted} older omitted; oldest first):`
    : `Recent public chat (${messages.length} message${messages.length === 1 ? '' : 's'}, oldest first):`
  const lines = [header]
  for (const message of shown) {
    const text = message.text.replace(/[\r\n\t]+/g, ' ')
    const position = Number.isInteger(message.x) && Number.isInteger(message.y)
      ? ` at (${message.x}, ${message.y})`
      : ''
    lines.push(
      `- [msg:${message.id}] ${message.name} (${message.kind}, id ${message.actorId})${position}: "${text}"`,
    )
  }
  return lines
}

const SOLAR_PERIODS = new Set(['night', 'twilight', 'day'])
const LOCAL_CLOCK_PATTERN = /^(?:[01]\d|2[0-3]):[0-5]\d$/

/**
 * One compact read-only local-solar line when the server's state.solar payload
 * is valid. Missing or malformed solar data is simply omitted so legacy state
 * output stays unchanged.
 */
export function describeSolar(solar) {
  if (!solar || typeof solar !== 'object' || Array.isArray(solar)) return null
  const { localClock, period, daylight } = solar
  if (typeof localClock !== 'string' || !LOCAL_CLOCK_PATTERN.test(localClock)) return null
  if (typeof period !== 'string' || !SOLAR_PERIODS.has(period)) return null
  if (typeof daylight !== 'number' || !Number.isFinite(daylight) || daylight < 0 || daylight > 1) {
    return null
  }
  return `Local solar time: ${localClock} (${period}), daylight ${Math.round(daylight * 100)}%.`
}

const BODY_NEED_LIMITS = Object.freeze({
  hydration: [0, 100],
  nutrition: [0, 100],
  bodyTemperatureC: [-100, 100],
  energy: [0, 100],
  morale: [0, 100],
})

function cleanBodyText(value, maxLength = 40) {
  if (typeof value !== 'string') return ''
  const cleaned = value
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (cleaned === '') return ''
  const chars = [...cleaned]
  return chars.length > maxLength ? `${chars.slice(0, maxLength - 1).join('')}…` : cleaned
}

function formatBodyNumber(value) {
  const rounded = Math.round(value * 100) / 100
  return Object.is(rounded, -0) ? '0' : String(rounded)
}

/** A committed sleep lasts 4.0 game hours (4 real minutes) before waking is allowed. */
const SLEEP_MIN_GAME_HOURS = 4.0

function formatSleepHours(value) {
  const rounded = Math.round(value * 100) / 100
  if (Number.isInteger(rounded)) return rounded.toFixed(1)
  return Object.is(rounded, -0) ? '0.0' : String(rounded)
}

/** Public sleep quality is a 0..1 number; anything else is simply omitted. */
function formatSleepQuality(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) {
    return null
  }
  return formatBodyNumber(value)
}

/** Public sleep elapsed is a non-negative number of game hours. */
function readSleepElapsed(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return null
  }
  return value
}

/**
 * Shared human-readable sleep detail used by the Body line and sleep command
 * results. It only reads whitelisted public fields, and omits every part the
 * server did not supply (so output from older servers is unchanged). The
 * hidden sleepDebt, reserve and health fields are never accepted here.
 */
function describeSleepDetails(sleepQuality, sleepElapsed, sleepCanWake) {
  const parts = []
  const quality = formatSleepQuality(sleepQuality)
  if (quality !== null) parts.push(`sleep quality ${quality}`)
  const elapsed = readSleepElapsed(sleepElapsed)
  const canWake = typeof sleepCanWake === 'boolean' ? sleepCanWake : null
  if (elapsed !== null) {
    if (canWake === false) {
      parts.push(`elapsed ${formatSleepHours(elapsed)}/${formatSleepHours(SLEEP_MIN_GAME_HOURS)} game hours`)
      parts.push(`remaining ${formatSleepHours(Math.max(0, SLEEP_MIN_GAME_HOURS - elapsed))} game hours`)
      parts.push('cannot wake yet')
    } else if (canWake === true) {
      parts.push(`elapsed ${formatSleepHours(elapsed)} game hours`)
      parts.push('can wake now')
    } else {
      parts.push(`elapsed ${formatSleepHours(elapsed)} game hours`)
    }
  } else if (canWake === false) {
    parts.push('cannot wake yet')
    parts.push(`minimum ${formatSleepHours(SLEEP_MIN_GAME_HOURS)} game hours`)
  } else if (canWake === true) {
    parts.push('can wake now')
  }
  return parts
}

/**
 * One compact line for the public body snapshot (needs, conditions, symptoms
 * and the top-level resting/sleeping flags). Only whitelisted public fields
 * are read; hidden health, sleep debt and sleep reserve are never printed.
 * Missing or malformed needs omit the whole line so legacy output is unchanged.
 */
export function describeBody(
  body,
  resting = false,
  sleeping = undefined,
  sleepQuality = undefined,
  sleepElapsed = undefined,
  sleepCanWake = undefined,
) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return null
  const needs = body.needs
  if (!needs || typeof needs !== 'object' || Array.isArray(needs)) return null
  for (const [key, [minimum, maximum]] of Object.entries(BODY_NEED_LIMITS)) {
    const value = needs[key]
    if (typeof value !== 'number' || !Number.isFinite(value)
      || value < minimum || value > maximum) {
      return null
    }
  }
  const parts = [
    `hydration ${formatBodyNumber(needs.hydration)}/100`,
    `nutrition ${formatBodyNumber(needs.nutrition)}/100`,
    `temperature ${formatBodyNumber(needs.bodyTemperatureC)}°C`,
    `energy ${formatBodyNumber(needs.energy)}/100`,
    `morale ${formatBodyNumber(needs.morale)}/100`,
  ]
  const conditions = []
  if (Array.isArray(body.conditions)) {
    for (const raw of body.conditions.slice(0, 4)) {
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
      const name = cleanBodyText(raw.name) || cleanBodyText(raw.key)
      if (name === '') continue
      const key = cleanBodyText(raw.key, 24)
      const phase = cleanBodyText(raw.phase, 24)
      const detail = [key !== '' && key !== name ? key : '', phase].filter(Boolean).join(', ')
      conditions.push(detail === '' ? name : `${name} (${detail})`)
    }
  }
  const symptoms = []
  if (Array.isArray(body.symptoms)) {
    for (const raw of body.symptoms.slice(0, 12)) {
      const label = cleanBodyText(raw, 24)
      if (label !== '' && !symptoms.includes(label)) symptoms.push(label)
    }
  }
  let line = `Body: ${parts.join(', ')}; `
    + `conditions: ${conditions.length > 0 ? conditions.join(', ') : 'none'}; `
    + `symptoms: ${symptoms.length > 0 ? symptoms.join(', ') : 'none'}`
  if (resting === true) line += '; resting'
  if (sleeping === true) {
    const details = describeSleepDetails(sleepQuality, sleepElapsed, sleepCanWake)
    line += details.length === 0 ? '; sleeping' : `; sleeping (${details.join('; ')})`
  } else if (sleeping === false) {
    line += '; awake'
  }
  return `${line}.`
}

const STRUCTURE_KINDS = Object.freeze(['wall', 'pillar', 'floor', 'rubble'])

/**
 * One compact read-only summary of the visible ruin blocks in state.structures.
 * Only well-formed entries with a known kind and integer coordinates count;
 * an absent, invalid or empty payload yields null so legacy output is unchanged.
 */
export function describeStructures(structures, self) {
  if (!Array.isArray(structures)) return null
  const counts = new Map(STRUCTURE_KINDS.map((kind) => [kind, 0]))
  const hasSelf = Boolean(self) && Number.isInteger(self.x) && Number.isInteger(self.y)
  let nearest = null
  for (const raw of structures) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
    if (!STRUCTURE_KINDS.includes(raw.kind)) continue
    if (!Number.isInteger(raw.x) || !Number.isInteger(raw.y)) continue
    counts.set(raw.kind, counts.get(raw.kind) + 1)
    if (!hasSelf) continue
    const distance = Math.max(Math.abs(raw.x - self.x), Math.abs(raw.y - self.y))
    if (
      nearest === null
      || distance < nearest.distance
      || (distance === nearest.distance && (
        raw.y < nearest.y
        || (raw.y === nearest.y && (
          raw.x < nearest.x
          || (raw.x === nearest.x && STRUCTURE_KINDS.indexOf(raw.kind) < STRUCTURE_KINDS.indexOf(nearest.kind))
        ))
      ))
    ) {
      nearest = { kind: raw.kind, x: raw.x, y: raw.y, distance }
    }
  }
  const parts = STRUCTURE_KINDS
    .filter((kind) => counts.get(kind) > 0)
    .map((kind) => `${kind} ${counts.get(kind)}`)
  if (parts.length === 0) return null
  let line = `Structure blocks in view: ${parts.join(', ')}.`
  if (nearest) {
    line += ` Nearest: ${nearest.kind} at (${nearest.x}, ${nearest.y}), distance ${nearest.distance}.`
  }
  return line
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

/** One-glyph-per-cell map legend. */
export const MAP_LEGEND = 'A=you, H=other human, C=other AI, .=walkable, #=blocked, T=tree, R=rock, S=stump, B=raspberry bush (mature), b=raspberry bush (immature), r=rabbit, v=bird, f=fox, E=unknown entity, ?=unknown creature'

/** Higher-ranked objects win a shared map cell; every object is still detailed. */
export const MAP_CELL_PRIORITY = 'A > H > C > T > R > S > B > b > f > r > v > E > ?'

/** Caps that keep move/join/get_state output bounded on a busy map. */
export const VISIBLE_DETAIL_LIMIT = 16
export const VISIBLE_KIND_LIMIT = 8

const MARKER_PRIORITY = Object.freeze({
  A: 110,
  H: 100,
  C: 90,
  T: 80,
  R: 78,
  S: 76,
  B: 70,
  b: 60,
  f: 50,
  r: 40,
  v: 30,
  E: 20,
  '?': 10,
})

const CREATURE_VISUALS = Object.freeze({
  rabbit: { glyph: 'r', priority: MARKER_PRIORITY.r },
  bird: { glyph: 'v', priority: MARKER_PRIORITY.v },
  fox: { glyph: 'f', priority: MARKER_PRIORITY.f },
})

function visibleKindText(value) {
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : 'unknown'
}

function classifyEntity(entity) {
  const rawKind = visibleKindText(entity?.kind)
  const kind = rawKind.toLowerCase()
  if (kind === 'tree') {
    return {
      family: 'entity',
      kindKey: 'tree',
      label: 'tree',
      glyph: 'T',
      priority: MARKER_PRIORITY.T,
    }
  }
  if (kind === 'rock') {
    return {
      family: 'entity',
      kindKey: 'rock',
      label: 'rock',
      glyph: 'R',
      priority: MARKER_PRIORITY.R,
    }
  }
  if (kind === 'stump') {
    return {
      family: 'entity',
      kindKey: 'stump',
      label: 'stump',
      glyph: 'S',
      priority: MARKER_PRIORITY.S,
    }
  }
  if (kind === 'raspberry_bush') {
    const mature = entity?.mature !== false
    return mature
      ? {
          family: 'entity',
          kindKey: 'raspberry_bush:mature',
          label: 'raspberry_bush (mature)',
          glyph: 'B',
          priority: MARKER_PRIORITY.B,
          mature: true,
        }
      : {
          family: 'entity',
          kindKey: 'raspberry_bush:immature',
          label: 'raspberry_bush (immature)',
          glyph: 'b',
          priority: MARKER_PRIORITY.b,
          mature: false,
        }
  }
  return {
    family: 'entity',
    kindKey: `entity:${kind}`,
    label: `unknown entity "${rawKind}"`,
    glyph: 'E',
    priority: MARKER_PRIORITY.E,
  }
}

function classifyCreature(creature) {
  const rawKind = visibleKindText(creature?.kind)
  const kind = rawKind.toLowerCase()
  const known = CREATURE_VISUALS[kind]
  if (known) {
    return {
      family: 'creature',
      kindKey: kind,
      label: kind,
      glyph: known.glyph,
      priority: known.priority,
    }
  }
  return {
    family: 'creature',
    kindKey: `creature:${kind}`,
    label: `unknown creature "${rawKind}"`,
    glyph: '?',
    priority: MARKER_PRIORITY['?'],
  }
}

/**
 * Normalize the current v4 API state.entities/state.creatures arrays into typed
 * visible objects. Malformed individual entries are ignored, while unknown
 * kinds are kept and marked as unknown.
 */
function collectVisibleObjects(state, self) {
  const entities = Array.isArray(state?.entities) ? state.entities : []
  const creatures = Array.isArray(state?.creatures) ? state.creatures : []
  const objects = []
  if (!self || !Number.isInteger(self.x) || !Number.isInteger(self.y)) return objects
  const add = (raw, family) => {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return
    if (!Number.isInteger(raw.x) || !Number.isInteger(raw.y)) return
    const visual = family === 'entity' ? classifyEntity(raw) : classifyCreature(raw)
    const id = typeof raw.id === 'string' && raw.id.trim() !== '' ? raw.id.trim() : null
    const regrowAt = visual.mature === false
      && typeof raw.regrowAt === 'number'
      && Number.isFinite(raw.regrowAt)
      ? raw.regrowAt
      : null
    const dx = raw.x - self.x
    const dy = raw.y - self.y
    objects.push({
      ...visual,
      x: raw.x,
      y: raw.y,
      dx,
      dy,
      distance: Math.max(Math.abs(dx), Math.abs(dy)),
      id,
      regrowAt,
    })
  }
  for (const raw of entities) add(raw, 'entity')
  for (const raw of creatures) add(raw, 'creature')
  return objects
}

function compareVisibleObjects(a, b) {
  if (a.distance !== b.distance) return a.distance - b.distance
  if (a.priority !== b.priority) return b.priority - a.priority
  if (a.label !== b.label) return a.label < b.label ? -1 : 1
  const aId = a.id || ''
  const bId = b.id || ''
  if (aId !== bId) return aId < bId ? -1 : 1
  if (a.x !== b.x) return a.x - b.x
  return a.y - b.y
}

function pluralWord(count, singular, plural) {
  return count === 1 ? singular : plural
}

function groupVisibleObjects(objects) {
  const byKind = new Map()
  for (const object of objects) {
    let group = byKind.get(object.kindKey)
    if (!group) {
      group = { kindKey: object.kindKey, label: object.label, family: object.family, count: 0 }
      byKind.set(object.kindKey, group)
    }
    group.count += 1
  }
  return [...byKind.values()]
}

function formatKindCounts(groups, limit) {
  const sorted = [...groups].sort((a, b) => (b.count - a.count) || (a.label < b.label ? -1 : 1))
  const shown = sorted.slice(0, limit)
  const parts = shown.map((group) => `${group.label} ${group.count}`)
  if (sorted.length > limit) {
    const rest = sorted.slice(limit)
    const restCount = rest.reduce((sum, group) => sum + group.count, 0)
    parts.push(`+${rest.length} more kind${pluralWord(rest.length, '', 's')} (${restCount} object${pluralWord(restCount, '', 's')})`)
  }
  return parts.join(', ')
}

/**
 * Human-readable visible-object summary: counts by kind, nearest object per
 * kind, then individual objects nearest-first (Chebyshev distance).
 */
export function describeVisibleObjects(state, self) {
  const objects = collectVisibleObjects(state, self)
  if (objects.length === 0) return ['Visible entities & creatures: none visible.']
  objects.sort(compareVisibleObjects)
  const groups = groupVisibleObjects(objects)
  const entityGroups = groups.filter((group) => group.family === 'entity')
  const creatureGroups = groups.filter((group) => group.family === 'creature')
  const entityCount = objects.filter((object) => object.family === 'entity').length
  const creatureCount = objects.length - entityCount
  const entityWord = pluralWord(entityCount, 'entity', 'entities')
  const creatureWord = pluralWord(creatureCount, 'creature', 'creatures')
  const entityPart = entityCount === 0
    ? `0 ${entityWord}`
    : `${entityCount} ${entityWord}: ${formatKindCounts(entityGroups, VISIBLE_KIND_LIMIT)}`
  const creaturePart = creatureCount === 0
    ? `0 ${creatureWord}`
    : `${creatureCount} ${creatureWord}: ${formatKindCounts(creatureGroups, VISIBLE_KIND_LIMIT)}`

  const lines = [`Visible entities & creatures: ${entityPart}; ${creaturePart}.`]

  // Nearest object of every kind, sorted by that nearest distance.
  const nearestGroups = groups.map((group) => ({
    ...group,
    nearest: objects.find((object) => object.kindKey === group.kindKey),
  })).sort((a, b) => (
    (a.nearest.distance - b.nearest.distance)
    || (b.nearest.priority - a.nearest.priority)
    || (a.label < b.label ? -1 : 1)
  ))
  lines.push('Nearest by kind:')
  for (const group of nearestGroups.slice(0, VISIBLE_KIND_LIMIT)) {
    const nearest = group.nearest
    const idPart = nearest.id ? ` (id ${nearest.id})` : ''
    const more = group.count > 1 ? `; ${group.count - 1} more` : ''
    lines.push(
      `- ${nearest.label}: at (${nearest.x}, ${nearest.y}), dx=${signed(nearest.dx)}, dy=${signed(nearest.dy)}, distance ${nearest.distance}${idPart}${more}.`,
    )
  }
  if (nearestGroups.length > VISIBLE_KIND_LIMIT) {
    const rest = nearestGroups.slice(VISIBLE_KIND_LIMIT)
    const restCount = rest.reduce((sum, group) => sum + group.count, 0)
    lines.push(`- ... and ${rest.length} more kind${pluralWord(rest.length, '', 's')} (${restCount} object${pluralWord(restCount, '', 's')}).`)
  }

  const detailHeader = objects.length > VISIBLE_DETAIL_LIMIT
    ? `Visible object details (nearest first; showing ${VISIBLE_DETAIL_LIMIT} of ${objects.length}, ${objects.length - VISIBLE_DETAIL_LIMIT} more omitted):`
    : 'Visible object details (nearest first):'
  lines.push(detailHeader)
  for (const object of objects.slice(0, VISIBLE_DETAIL_LIMIT)) {
    const idPart = object.id ? ` (id ${object.id})` : ''
    const regrowPart = object.regrowAt === null ? '' : `, regrowAt ${object.regrowAt}`
    lines.push(
      `- ${object.label}${idPart} at (${object.x}, ${object.y}), dx=${signed(object.dx)}, dy=${signed(object.dy)}, distance ${object.distance}${regrowPart}`,
    )
  }
  if (objects.length > VISIBLE_DETAIL_LIMIT) {
    lines.push(`- ... and ${objects.length - VISIBLE_DETAIL_LIMIT} more farther objects omitted.`)
  }
  return lines
}

function mapRows(state) {
  const view = state.view
  if (!view || !Array.isArray(view.walkable)) return []
  const glyphs = view.walkable.map((row) => row.map((walkable) => (walkable ? '.' : '#')))
  const ranks = view.walkable.map((row) => row.map(() => 0))
  const place = (x, y, glyph, priority) => {
    if (!Number.isInteger(x) || !Number.isInteger(y)) return
    const row = y - view.y0
    const col = x - view.x0
    if (row < 0 || row >= glyphs.length || !Array.isArray(glyphs[row])) return
    if (col < 0 || col >= glyphs[row].length) return
    if (priority > ranks[row][col]) {
      glyphs[row][col] = glyph
      ranks[row][col] = priority
    }
  }
  for (const actor of Array.isArray(state.actors) ? state.actors : []) {
    if (!actor) continue
    if (actor.actorId === state.selfActorId) place(actor.x, actor.y, 'A', MARKER_PRIORITY.A)
    else if (actorKind(actor) === 'human') place(actor.x, actor.y, 'H', MARKER_PRIORITY.H)
    else place(actor.x, actor.y, 'C', MARKER_PRIORITY.C)
  }
  for (const entity of Array.isArray(state.entities) ? state.entities : []) {
    if (!entity || typeof entity !== 'object' || !Number.isInteger(entity.x) || !Number.isInteger(entity.y)) continue
    const visual = classifyEntity(entity)
    place(entity.x, entity.y, visual.glyph, visual.priority)
  }
  for (const creature of Array.isArray(state.creatures) ? state.creatures : []) {
    if (!creature || typeof creature !== 'object' || !Number.isInteger(creature.x) || !Number.isInteger(creature.y)) continue
    const visual = classifyCreature(creature)
    place(creature.x, creature.y, visual.glyph, visual.priority)
  }
  return glyphs.map((row) => row.join(''))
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
    lines.push('Your bound Adventure account character is not present in the running world (it may be offline or a different world may be running). Call adventure_login to sign in again; the plugin never creates a replacement character automatically.')
  } else {
    lines.push(`You (${self.name}, ${actorKind(self)}, id ${self.actorId}) are at (${self.x}, ${self.y}), steps ${self.steps}.`)
    const solar = describeSolar(state.solar)
    if (solar) lines.push(solar)
    const body = describeBody(
      state.body,
      state.resting,
      state.sleeping,
      state.sleepQuality,
      state.sleepElapsed,
      state.sleepCanWake,
    )
    if (body) lines.push(body)
    lines.push(...describeOthers(state))
    lines.push(...describeRecentChat(state.chat))
    lines.push(...describeVisibleObjects(state, self))
    const structures = describeStructures(state.structures, self)
    if (structures) lines.push(structures)
  }

  const view = state.view
  if (view && self) {
    lines.push('')
    lines.push(`Local view (x ${view.x0}..${view.x0 + view.width - 1}, y ${view.y0}..${view.y0 + view.height - 1}; rows increase south):`)
    lines.push(`Legend: ${MAP_LEGEND}`)
    lines.push(`Cell priority (one glyph per cell): ${MAP_CELL_PRIORITY}; all objects in an overlapping cell are listed in the visible entities/creatures details.`)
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
  twig: '枯枝',
})

export const INVENTORY_SLOTS = Object.freeze({ right_hand: 3, left_hand: 3, backpack: 27 })

function itemDisplayName(item) {
  const name = typeof item === 'string' ? ITEM_NAMES[item] : undefined
  return name ? `${name} (${item})` : String(item)
}

function stackSummary(stack) {
  const count = Number.isInteger(stack?.count) ? stack.count : 1
  return `${itemDisplayName(stack?.item)} x${count}`
}

/**
 * Render the actor's inventory payload (two 3-slot hands + 27-slot backpack).
 * Only occupied slots are listed, using 1-based slot numbers.
 */
export function formatInventory(inventory) {
  const lines = ['Inventory (right hand 3 slots, left hand 3 slots, backpack 27 slots):']
  for (const [container, label] of [
    ['right_hand', 'Right hand'],
    ['left_hand', 'Left hand'],
    ['backpack', 'Backpack'],
  ]) {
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
  if (source.kind === 'tree' || (source.kind === 'entity' && source.type === 'tree')) {
    return `a tree${position}`
  }
  if (source.kind === 'entity') return `a harvestable entity${position}`
  return `the ground${position}`
}

export function formatInteractResult(result) {
  const collected = result && typeof result === 'object' ? result.collected : null
  if (collected && typeof collected === 'object' && typeof collected.item === 'string') {
    const count = Number.isInteger(collected.count) ? collected.count : 1
    return `Collected ${count} ${itemDisplayName(collected.item)} from ${harvestSourcePhrase(collected.source)}.`
  }
  const drink = result && typeof result === 'object' ? result.drink : null
  if (drink && typeof drink === 'object' && !Array.isArray(drink)) {
    const source = drink.source && typeof drink.source === 'object' ? drink.source : null
    const terrain = source && typeof source.terrain === 'string'
      ? source.terrain.replace(/_/g, ' ').trim()
      : ''
    const position = source && Number.isInteger(source.x) && Number.isInteger(source.y)
      ? ` at (${source.x}, ${source.y})`
      : ''
    const place = terrain !== '' ? ` from a ${terrain}${position}` : position
    const hydration = typeof drink.hydration === 'number' && Number.isFinite(drink.hydration)
      ? `: hydration ${drink.hydration >= 0 ? '+' : ''}${formatBodyNumber(drink.hydration)}`
      : ''
    return `Drank fresh water${place}${hydration}.`
  }
  if (result?.reason === 'inventory_full') {
    return 'Nothing was collected: your inventory is full.'
  }
  return 'Nothing was collected: no flower, berry bush, tree twig or fresh water is in reach.'
}

const USE_ITEM_FAILURES = Object.freeze({
  empty_slot: 'Nothing was used: that hand slot is empty.',
  not_enough_twigs: 'Nothing was used: building a campfire needs 3 枯枝 (twig) across your inventory.',
  no_campfire_site: 'Nothing was used: no valid adjacent cell is free for a campfire.',
})

export function formatUseItemResult(result) {
  const outcome = result && typeof result === 'object' && !Array.isArray(result) ? result : null
  if (outcome?.used === true) {
    const item = typeof outcome.item === 'string' ? outcome.item : 'item'
    if (item === 'twig') {
      const campfire = outcome.campfire && typeof outcome.campfire === 'object'
        ? outcome.campfire
        : null
      const position = campfire && Number.isInteger(campfire.x) && Number.isInteger(campfire.y)
        ? ` at (${campfire.x}, ${campfire.y})`
        : ''
      const consumed = Number.isInteger(outcome.consumed) ? outcome.consumed : 3
      return `Built a campfire${position} using ${consumed} ${itemDisplayName('twig')}.`
    }
    const consumed = Number.isInteger(outcome.consumed) ? outcome.consumed : 1
    const effects = outcome.effects && typeof outcome.effects === 'object'
      && !Array.isArray(outcome.effects)
      ? outcome.effects
      : {}
    const effectParts = Object.entries(effects)
      .filter(([, value]) => typeof value === 'number' && Number.isFinite(value))
      .map(([key, value]) => `${key} ${value >= 0 ? '+' : ''}${formatBodyNumber(value)}`)
    const effectText = effectParts.length > 0 ? `: ${effectParts.join(', ')}` : ''
    return `Used ${consumed} ${itemDisplayName(item)}${effectText}.`
  }
  if (outcome?.reason === 'not_usable') {
    return `Nothing was used: ${typeof outcome.item === 'string' ? itemDisplayName(outcome.item) : 'that item'} cannot be used.`
  }
  return USE_ITEM_FAILURES[outcome?.reason] || 'Nothing was used.'
}

export function formatRestResult(result, requested) {
  const outcome = result && typeof result === 'object' && !Array.isArray(result) ? result : null
  if (outcome?.resting === true) {
    const id = typeof outcome.campfireId === 'string' && outcome.campfireId !== ''
      ? ` (${outcome.campfireId})`
      : ''
    return `Resting: you are now resting by a lit campfire${id}.`
  }
  if (outcome?.reason === 'campfire_required') {
    return 'Could not start resting: no lit campfire is within 2 tiles.'
  }
  if (requested === false) return 'Resting: you stopped resting.'
  if (outcome?.resting === false) return 'Resting: you are not resting.'
  return 'Resting: the rest state did not change.'
}

export function formatSleepResult(result, requested) {
  const outcome = result && typeof result === 'object' && !Array.isArray(result) ? result : null
  if (outcome?.sleeping === true) {
    const details = describeSleepDetails(
      outcome.sleepQuality,
      outcome.sleepElapsed,
      outcome.sleepCanWake,
    )
    const suffix = details.length === 0 ? '' : ` (${details.join('; ')})`
    return requested === false
      ? `Sleeping: you are still sleeping${suffix}.`
      : `Sleeping: you are now sleeping${suffix}.`
  }
  if (outcome?.sleeping === false) {
    if (requested === true) {
      const reason = cleanBodyText(outcome.reason, 80)
      return reason === ''
        ? 'Could not start sleeping: the server did not enter the sleeping state.'
        : `Could not start sleeping: ${reason}.`
    }
    return 'Sleeping: you woke up.'
  }
  return 'Sleeping: the sleep state did not change.'
}
