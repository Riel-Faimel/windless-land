import { randomUUID } from 'node:crypto'
import {
  appendFileSync,
  mkdirSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join } from 'node:path'
import {
  DEFAULT_RETENTION_MAX_EVENTS,
  LEVEL_NAMES,
  MAX_RETENTION_MAX_EVENTS,
  MIN_RETENTION_MAX_EVENTS,
} from './adventure-policy.js'

export const EVENT_LOG_FORMAT_VERSION = 1
export const EVENT_LOG_FILE_EXTENSION = '.jsonl'

/**
 * Bindings use the same encoded `worldId/actorId` key as the policy library.
 * Accept either the binding object or an already-encoded key string.
 */
export function eventLogBindingKey(binding) {
  if (typeof binding === 'string') {
    if (binding === '') throw new TypeError('event log binding key must not be empty')
    return binding
  }
  if (!binding || typeof binding !== 'object'
    || typeof binding.worldId !== 'string' || typeof binding.actorId !== 'string') {
    throw new TypeError('event log binding requires worldId and actorId strings')
  }
  return `${encodeURIComponent(binding.worldId)}/${encodeURIComponent(binding.actorId)}`
}

function writeAtomically(file, content) {
  mkdirSync(dirname(file), { recursive: true })
  const tempFile = `${file}.${process.pid}.${randomUUID()}.tmp`
  try {
    writeFileSync(tempFile, content, { encoding: 'utf8', mode: 0o600 })
    try {
      renameSync(tempFile, file)
    } catch (renameError) {
      // Some filesystems refuse replacing an existing file; fall back to a direct write.
      writeFileSync(file, content, { encoding: 'utf8', mode: 0o600 })
      try {
        unlinkSync(tempFile)
      } catch (cleanupError) {
        // The temp file may already be gone.
      }
    }
  } catch (error) {
    try {
      unlinkSync(tempFile)
    } catch (cleanupError) {
      // Ignore cleanup failure.
    }
    throw error
  }
}

function validStoredRecord(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
    && Number.isInteger(value.eventId) && value.eventId > 0
    && typeof value.type === 'string'
}

function clone(value) {
  return value === undefined ? undefined : structuredClone(value)
}

function pointText(point) {
  if (!point || !Number.isInteger(point.x) || !Number.isInteger(point.y)) return 'unknown'
  return `(${point.x}, ${point.y})`
}

function describeTerrainChange(change) {
  const from = change?.from || {}
  const to = change?.to || {}
  return `(${change?.x}, ${change?.y}) tile ${from.tile ?? '?'} ${from.walkable ? 'walkable' : 'blocked'}`
    + ` -> tile ${to.tile ?? '?'} ${to.walkable ? 'walkable' : 'blocked'}`
}

function summarizePayload(record) {
  const payload = record.payload || {}
  if (record.type === 'terrain_changed') {
    const changes = Array.isArray(payload.terrainChanges) ? payload.terrainChanges : []
    const shown = changes.slice(0, 6).map(describeTerrainChange).join('; ')
    return `terrain changed: ${changes.length} cell${changes.length === 1 ? '' : 's'}`
      + `${shown ? `: ${shown}` : ''}`
      + `${changes.length > 6 ? `; +${changes.length - 6} more` : ''}`
  }
  const actor = payload.actor && typeof payload.actor === 'object' ? payload.actor : {}
  const actorId = payload.actorId ?? actor.actorId ?? 'unknown'
  const label = actor.name
    ? `${actor.name} (${actor.kind || 'actor'}, id ${actorId})`
    : `actor ${actorId}`
  if (record.type === 'actor_said') {
    const saidName = typeof payload.name === 'string' && payload.name !== ''
      ? payload.name
      : actor.name
    const saidKind = payload.kind ?? actor.kind ?? 'actor'
    const saidLabel = saidName
      ? `${saidName} (${saidKind}, id ${actorId})`
      : `actor ${actorId}`
    const position = Number.isInteger(payload.x) && Number.isInteger(payload.y)
      ? ` at (${payload.x}, ${payload.y})`
      : ''
    const messageId = payload.messageId !== undefined && payload.messageId !== null
      ? ` [msg:${payload.messageId}]`
      : ''
    const text = String(payload.text ?? '').replace(/[\r\n\t]+/g, ' ')
    return `${saidLabel} said${position}${messageId}: "${text}"`
  }
  if (record.type === 'actor_entered') {
    return `${label} entered watch area: ${pointText(payload.from)} -> ${pointText(payload.to)}`
  }
  if (record.type === 'actor_left') {
    return `${label} left watch area: ${pointText(payload.from)} -> ${payload.to ? pointText(payload.to) : 'outside view'}`
  }
  if (record.type === 'actor_moved') {
    return `${label} moved: ${pointText(payload.from)} -> ${pointText(payload.to)}`
  }
  return `${record.type || 'event'}`
}

function describeScript(script) {
  if (!script || !Array.isArray(script.actions)) return ''
  const parts = script.actions.map((action) => {
    const type = action?.type || 'action'
    if (action?.ok === false) {
      const error = typeof action.error === 'string' ? action.error.slice(0, 100) : 'failed'
      return `${type}=FAILED(${error})`
    }
    if (action?.skipped) return `${type}=skipped`
    return `${type}=ok`
  })
  return parts.length > 0 ? ` script=[${parts.join(', ')}]` : ''
}

/** One-line description of a persisted log record for adventure_events output. */
export function formatEventLogRecord(record) {
  const levelName = LEVEL_NAMES[record.level] ?? 'unknown'
  const parts = [
    `eventId=${record.eventId}`,
    `type=${record.type}`,
    `level=${record.level}`,
    `(${levelName})`,
    `source=${record.levelSource || 'unknown'}`,
  ]
  if (record.ruleId) parts.push(`rule=${record.ruleId}`)
  if (record.ruleIndex !== null && record.ruleIndex !== undefined) parts.push(`ruleIndex=${record.ruleIndex}`)
  parts.push(`revision=${record.revision ?? '?'}`)
  parts.push(`time=${record.time}`)
  if (record.duplicateOf !== null && record.duplicateOf !== undefined) {
    parts.push(`duplicateOf=#${record.duplicateOf}`)
  }
  if (record.handling) parts.push(`handling=${record.handling}`)
  if (record.levelSource === 'override') {
    parts.push('override=manual')
    if (record.originalLevel !== undefined) parts.push(`wasLevel=${record.originalLevel}`)
  }
  const self = record.self
  if (self && Number.isInteger(self.x) && Number.isInteger(self.y)) {
    parts.push(`self=(${self.x}, ${self.y})`)
  }
  let line = `- ${parts.join(' ')}: ${summarizePayload(record)}`
  line += describeScript(record.script)
  return line
}

/**
 * Persistent per-binding semantic event log.
 *
 * Each binding is one JSON Lines file under `<directory>/<world>/<actor>.jsonl`
 * plus a small `<actor>.meta.json` sidecar that remembers the next eventId even
 * after trimming. With `directory: null` the store is memory-only (useful for
 * dispatcher tests). The store never throws for a failed write: it calls the
 * injected log() and keeps operating in memory.
 */
export class AdventureEventLogStore {
  constructor({ directory = null, log = () => {}, now = Date.now } = {}) {
    this.directory = directory || null
    this.log = typeof log === 'function' ? log : () => {}
    this.now = typeof now === 'function' ? now : Date.now
    this._states = new Map()
  }

  _paths(key) {
    if (!this.directory) return null
    const slash = key.lastIndexOf('/')
    const world = slash === -1 ? 'default' : key.slice(0, slash)
    const actor = slash === -1 ? key : key.slice(slash + 1)
    const base = join(this.directory, world, actor)
    return { log: `${base}${EVENT_LOG_FILE_EXTENSION}`, meta: `${base}.meta.json` }
  }

  _warn(...args) {
    this.log('Adventure event log:', ...args)
  }

  _load(key) {
    const state = {
      events: [],
      nextEventId: 1,
      retentionMaxEvents: DEFAULT_RETENTION_MAX_EVENTS,
      badLines: 0,
    }
    const paths = this._paths(key)
    if (!paths) return state
    let text = ''
    try {
      text = readFileSync(paths.log, 'utf8')
    } catch (error) {
      if (error?.code !== 'ENOENT') this._warn('read failed:', error?.message || error)
    }
    const seen = new Set()
    for (const line of text.split(/\r?\n/)) {
      if (line.trim() === '') continue
      let record
      try {
        record = JSON.parse(line)
      } catch (error) {
        state.badLines += 1
        continue
      }
      if (!validStoredRecord(record) || seen.has(record.eventId)) {
        state.badLines += 1
        continue
      }
      seen.add(record.eventId)
      state.events.push(record)
    }
    state.events.sort((a, b) => a.eventId - b.eventId)
    let maxId = 0
    for (const record of state.events) maxId = Math.max(maxId, record.eventId)
    state.nextEventId = maxId + 1
    try {
      const meta = JSON.parse(readFileSync(paths.meta, 'utf8'))
      if (Number.isInteger(meta?.nextEventId) && meta.nextEventId > state.nextEventId) {
        state.nextEventId = meta.nextEventId
      }
    } catch (error) {
      if (error?.code !== 'ENOENT') this._warn('meta read failed:', error?.message || error)
    }
    if (state.badLines > 0) {
      this._warn(`ignored ${state.badLines} invalid line(s) in ${paths.log}`)
    }
    return state
  }

  _state(key) {
    let state = this._states.get(key)
    if (!state) {
      state = this._load(key)
      this._states.set(key, state)
    }
    return state
  }

  _writeAll(key, state) {
    const paths = this._paths(key)
    if (!paths) return
    const body = state.events.length > 0
      ? `${state.events.map((record) => JSON.stringify(record)).join('\n')}\n`
      : ''
    writeAtomically(paths.log, body)
    writeAtomically(paths.meta, `${JSON.stringify({
      version: EVENT_LOG_FORMAT_VERSION,
      nextEventId: state.nextEventId,
    })}\n`)
  }

  _writeMeta(key, state) {
    const paths = this._paths(key)
    if (!paths) return
    writeAtomically(paths.meta, `${JSON.stringify({
      version: EVENT_LOG_FORMAT_VERSION,
      nextEventId: state.nextEventId,
    })}\n`)
  }

  _appendLine(key, state, record) {
    const paths = this._paths(key)
    if (!paths) return
    mkdirSync(dirname(paths.log), { recursive: true })
    appendFileSync(paths.log, `${JSON.stringify(record)}\n`, { encoding: 'utf8', mode: 0o600 })
    this._writeMeta(key, state)
  }

  _persistAppend(key, state, record, overflow) {
    try {
      if (overflow) this._writeAll(key, state)
      else this._appendLine(key, state, record)
    } catch (error) {
      this._warn('write failed:', error?.message || error)
      // The in-memory log still has the record; try one full rewrite so the
      // failure does not lose earlier records either.
      try {
        this._writeAll(key, state)
      } catch (rewriteError) {
        this._warn('rewrite failed:', rewriteError?.message || rewriteError)
      }
    }
  }

  /**
   * Append one semantic event. The returned record is a copy with the assigned
   * per-binding eventId. Write errors are logged and never thrown to the watcher.
   */
  append(binding, input = {}) {
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    const record = {
      eventId: state.nextEventId,
      time: typeof input.time === 'number' && Number.isFinite(input.time) ? input.time : this.now(),
      revision: Number.isInteger(input.revision) ? input.revision : null,
      type: typeof input.type === 'string' ? input.type : 'unknown',
      fingerprint: typeof input.fingerprint === 'string' ? input.fingerprint : '',
      payload: input.payload && typeof input.payload === 'object' ? clone(input.payload) : {},
      self: input.self && typeof input.self === 'object' ? clone(input.self) : null,
      level: Number.isInteger(input.level) ? input.level : 0,
      levelSource: typeof input.levelSource === 'string' ? input.levelSource : 'unknown',
      ruleId: typeof input.ruleId === 'string' ? input.ruleId : null,
      ruleIndex: Number.isInteger(input.ruleIndex) ? input.ruleIndex : null,
      duplicateOf: Number.isInteger(input.duplicateOf) ? input.duplicateOf : null,
      handling: typeof input.handling === 'string' ? input.handling : null,
      script: input.script && typeof input.script === 'object' ? clone(input.script) : null,
      overrideAt: null,
      originalLevel: null,
      originalLevelSource: null,
    }
    state.nextEventId += 1
    state.events.push(record)
    let overflow = false
    if (state.events.length > state.retentionMaxEvents) {
      state.events.splice(0, state.events.length - state.retentionMaxEvents)
      overflow = true
    }
    this._persistAppend(key, state, record, overflow)
    return clone(record)
  }

  /** Update only the persisted result/error details of one event's script. */
  updateScript(binding, eventId, script) {
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    const record = state.events.find((item) => item.eventId === eventId)
    if (!record) return null
    record.script = script && typeof script === 'object' ? clone(script) : null
    try {
      this._writeAll(key, state)
    } catch (error) {
      this._warn('script result write failed:', error?.message || error)
    }
    return clone(record)
  }

  /**
   * Change the attention level/source of one stored event only. Scripts are
   * not replayed and no notification is sent. Returns null for a missing id.
   */
  overrideLevel(binding, eventId, level, at = this.now()) {
    if (!Number.isInteger(level) || level < 0 || level > 4) {
      throw new Error('setLevel must be an integer between 0 and 4.')
    }
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    const record = state.events.find((item) => item.eventId === eventId)
    if (!record) return null
    const before = clone(record)
    if (record.originalLevel === null || record.originalLevel === undefined) {
      record.originalLevel = record.level
      record.originalLevelSource = record.levelSource
    }
    record.level = level
    record.levelSource = 'override'
    record.overrideAt = typeof at === 'number' && Number.isFinite(at) ? at : this.now()
    try {
      this._writeAll(key, state)
    } catch (error) {
      const index = state.events.findIndex((item) => item.eventId === eventId)
      if (index !== -1) state.events[index] = before
      throw new Error(`Could not persist the event override: ${error?.message || error}`)
    }
    return clone(record)
  }

  get(binding, eventId) {
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    const record = state.events.find((item) => item.eventId === eventId)
    return record ? clone(record) : null
  }

  /**
   * Query stored events, newest first. Filters are combined with AND; the
   * returned total is the number of matching events before applying limit.
   */
  query(binding, options = {}) {
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    const {
      limit = 20,
      beforeId,
      afterId,
      type,
      minLevel,
      maxLevel,
      includeDuplicates = true,
    } = options || {}
    let matched = state.events.filter((record) => {
      if (Number.isInteger(beforeId) && record.eventId >= beforeId) return false
      if (Number.isInteger(afterId) && record.eventId <= afterId) return false
      if (typeof type === 'string' && record.type !== type) return false
      if (Number.isInteger(minLevel) && record.level < minLevel) return false
      if (Number.isInteger(maxLevel) && record.level > maxLevel) return false
      if (includeDuplicates === false && record.duplicateOf !== null && record.duplicateOf !== undefined) return false
      return true
    })
    const total = matched.length
    matched = [...matched].sort((a, b) => b.eventId - a.eventId)
    const take = Number.isInteger(limit) && limit >= 0 ? limit : 20
    return {
      events: matched.slice(0, take).map(clone),
      total,
      totalInLog: state.events.length,
      limit: take,
    }
  }

  /**
   * Set this binding's retention cap (50-5000). Lowering it trims the oldest
   * records immediately and rewrites the log atomically.
   */
  setRetention(binding, maxEvents) {
    if (!Number.isInteger(maxEvents)
      || maxEvents < MIN_RETENTION_MAX_EVENTS
      || maxEvents > MAX_RETENTION_MAX_EVENTS) {
      throw new Error(
        `retentionMaxEvents must be between ${MIN_RETENTION_MAX_EVENTS} and ${MAX_RETENTION_MAX_EVENTS}.`,
      )
    }
    const key = eventLogBindingKey(binding)
    const state = this._state(key)
    state.retentionMaxEvents = maxEvents
    const removed = Math.max(0, state.events.length - maxEvents)
    if (removed > 0) state.events.splice(0, removed)
    if (removed > 0) {
      try {
        this._writeAll(key, state)
      } catch (error) {
        this._warn('retention rewrite failed:', error?.message || error)
      }
    }
    return {
      retentionMaxEvents: maxEvents,
      retained: state.events.length,
      removed,
    }
  }
}
