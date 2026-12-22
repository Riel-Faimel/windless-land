import { followActor } from './adventure-actions.js'
import { AdventureEventLogStore } from './adventure-event-log.js'
import { classifyNeighborhoodEvent, semanticFingerprint } from './adventure-events.js'
import { planEventHandling } from './adventure-policy.js'

export const DEDUPE_WINDOW_MS = 3000

function nearestOtherActor(state) {
  const self = state?.self
  if (!self) return null
  let best = null
  let bestDistance = Number.POSITIVE_INFINITY
  for (const actor of Array.isArray(state.actors) ? state.actors : []) {
    if (!actor || actor.actorId === self.actorId) continue
    const distance = Math.max(Math.abs(actor.x - self.x), Math.abs(actor.y - self.y))
    if (distance < bestDistance) {
      best = actor
      bestDistance = distance
    }
  }
  return best
}

function errorMessage(error) {
  return String(error?.message || error)
}

function cloneJson(value) {
  if (value === undefined) return null
  return structuredClone(value)
}

function semanticPayload(item) {
  if (item.type === 'terrain_changed') {
    return { terrainChanges: cloneJson(Array.isArray(item.terrainChanges) ? item.terrainChanges : []) }
  }
  if (item.type === 'actor_said') {
    return {
      messageId: item.messageId ?? null,
      actorId: item.actorId ?? null,
      actor: item.actor ? cloneJson(item.actor) : null,
      name: item.name ?? null,
      kind: item.kind ?? null,
      x: item.x ?? null,
      y: item.y ?? null,
      text: item.text ?? '',
      at: item.at ?? null,
    }
  }
  return {
    actorId: item.actorId ?? null,
    actor: item.actor ? cloneJson(item.actor) : null,
    from: item.from ? cloneJson(item.from) : null,
    to: item.to ? cloneJson(item.to) : null,
    insideBefore: Boolean(item.insideBefore),
    insideAfter: Boolean(item.insideAfter),
    appeared: Boolean(item.appeared),
    disappeared: Boolean(item.disappeared),
  }
}

/**
 * Turns one raw watcher delta into attention decisions, persistent log entries
 * and fixed actions.
 *
 * Every typed semantic event is appended to the per-binding log before any
 * dedupe, cooldown, script or notification filtering. Dedupe is in-memory and
 * per binding/world with a 3 second window; cooldown remains scoped by the
 * resolved rule/type plus actor and world.
 */
export class AdventureEventDispatcher {
  constructor({
    service,
    getPolicy,
    notify,
    eventLog = null,
    log = () => {},
    now = Date.now,
    maxFollowMoves = 16,
    dedupeWindowMs = DEDUPE_WINDOW_MS,
  }) {
    if (!service || typeof service.move !== 'function' || typeof service.say !== 'function') {
      throw new TypeError('AdventureEventDispatcher requires a service with move() and say()')
    }
    if (typeof getPolicy !== 'function') {
      throw new TypeError('AdventureEventDispatcher requires getPolicy()')
    }
    if (typeof notify !== 'function') {
      throw new TypeError('AdventureEventDispatcher requires notify()')
    }
    this.service = service
    this.getPolicy = getPolicy
    this.notify = notify
    this.log = log
    this.now = now
    this.maxFollowMoves = maxFollowMoves
    this.dedupeWindowMs = dedupeWindowMs
    this.eventLog = eventLog || new AdventureEventLogStore({
      log: (...args) => this.log(...args),
      now: () => this.now(),
    })
    this._handledAt = new Map()
    this._dedupe = new Map()
  }

  _key(agentId, item, worldId) {
    return `${agentId}\u0000${worldId || ''}\u0000${item.cooldownKey || item.type}\u0000${item.actorId || ''}`
  }

  _coolingDown(agentId, item, now, worldId) {
    if (!item.cooldownMs) return false
    const last = this._handledAt.get(this._key(agentId, item, worldId))
    return typeof last === 'number' && now - last < item.cooldownMs
  }

  _mark(agentId, item, now, worldId) {
    this._handledAt.set(this._key(agentId, item, worldId), now)
  }

  _cleanupDedupe(now) {
    for (const [key, entry] of this._dedupe) {
      if (now - entry.at >= this.dedupeWindowMs) this._dedupe.delete(key)
    }
  }

  _logEvent(binding, input) {
    try {
      return this.eventLog.append(binding, input)
    } catch (error) {
      this.log('Adventure event log write failed:', errorMessage(error))
      return null
    }
  }

  _updateScript(binding, record, script) {
    if (!record || !Number.isInteger(record.eventId)) return
    try {
      if (typeof this.eventLog.updateScript === 'function') {
        this.eventLog.updateScript(binding, record.eventId, script)
      }
    } catch (error) {
      this.log('Adventure event log update failed:', errorMessage(error))
    }
  }

  /**
   * @param {string} agentId
   * @param {object} event raw combined watcher event
   * @param {object} state current full or compact observation
   * @param {AbortSignal} [signal]
   */
  async handle(agentId, event, state, signal) {
    if (typeof agentId !== 'string' || agentId.trim() === '') return
    const now = this.now()
    const policy = this.getPolicy()
    const components = classifyNeighborhoodEvent(event)
    if (components.length === 0) return
    const planned = planEventHandling(policy, components)
    const worldId = typeof state?.worldId === 'string' ? state.worldId : ''
    const fingerprintSelf = state?.self && typeof state.self === 'object'
      ? state.self
      : (event?.self && typeof event.self === 'object' ? event.self : null)
    const logSelf = fingerprintSelf ? cloneJson(fingerprintSelf) : null
    const actorId = (state?.self && typeof state.self.actorId === 'string' && state.self.actorId)
      || (fingerprintSelf && typeof fingerprintSelf.actorId === 'string' && fingerprintSelf.actorId)
      || ''
    const binding = { worldId, actorId }
    this._cleanupDedupe(now)

    const notifications = []
    let followedThisBatch = false
    let latestState = state

    for (const item of planned) {
      const fingerprint = semanticFingerprint(item, fingerprintSelf)
      const dedupeKey = `${agentId}\u0000${worldId}\u0000${fingerprint}`
      const previousDuplicate = this._dedupe.get(dedupeKey)
      const isDuplicate = Boolean(
        previousDuplicate && now - previousDuplicate.at < this.dedupeWindowMs,
      )
      const duplicateOf = isDuplicate ? previousDuplicate.eventId : null
      const coolingDown = !isDuplicate && this._coolingDown(agentId, item, now, worldId)

      let handling = 'ignore'
      if (isDuplicate) handling = 'duplicate'
      else if (coolingDown) handling = 'cooldown'
      else if (item.mode === 'notify' || item.mode === 'script'
        || item.mode === 'say' || item.mode === 'follow' || item.mode === 'ignore') {
        handling = item.mode
      } else {
        handling = String(item.mode || 'ignore')
      }

      // Log before any attention filtering (duplicates, cooldown, ignore, notify,
      // script). The script result is filled in after the actions run.
      const record = this._logEvent(binding, {
        time: now,
        revision: Number.isInteger(state?.revision) ? state.revision : null,
        type: item.type,
        fingerprint,
        payload: semanticPayload(item),
        self: logSelf,
        level: item.level,
        levelSource: item.source === 'attention' ? 'attention_rule' : 'legacy_rule',
        ruleId: item.ruleId ?? null,
        ruleIndex: item.ruleIndex ?? null,
        duplicateOf,
        handling,
        script: null,
      })

      if (isDuplicate) {
        // The window slides with every occurrence, while duplicateOf keeps
        // pointing at the original (non-duplicate) record.
        previousDuplicate.at = now
        continue
      }
      // A non-duplicate event opens the window with itself as the original.
      this._dedupe.set(dedupeKey, { eventId: record?.eventId ?? null, at: now })
      if (coolingDown) continue
      if (item.mode === 'ignore') continue

      if (item.mode === 'notify') {
        notifications.push(item)
        this._mark(agentId, item, now, worldId)
        continue
      }

      if (item.mode === 'say') {
        try {
          await this.service.say({
            text: item.action.text,
            ...(signal ? { signal } : {}),
          })
          this._mark(agentId, item, now, worldId)
          this._updateScript(binding, record, {
            ran: true,
            actions: [{ type: 'say', ok: true, text: item.action.text }],
          })
        } catch (error) {
          this.log('Adventure fixed say action failed:', errorMessage(error))
          this._updateScript(binding, record, {
            ran: true,
            actions: [{ type: 'say', ok: false, error: errorMessage(error) }],
          })
        }
        continue
      }

      if (item.mode === 'follow') {
        if (followedThisBatch) continue
        followedThisBatch = true
        let targetId = item.actorId || null
        if (!targetId) targetId = nearestOtherActor(latestState)?.actorId || null
        if (!targetId) {
          this._updateScript(binding, record, {
            ran: true,
            actions: [{ type: 'follow', ok: false, skipped: true, error: 'no target actor' }],
          })
          continue
        }
        try {
          const followed = await followActor(this.service, latestState, targetId, {
            maxMoves: this.maxFollowMoves,
            ...(signal ? { signal } : {}),
          })
          if (followed?.state) latestState = followed.state
          this._mark(agentId, item, now, worldId)
          this._updateScript(binding, record, {
            ran: true,
            actions: [{
              type: 'follow',
              ok: true,
              moved: Number.isInteger(followed?.moved) ? followed.moved : 0,
              stopped: followed?.stopped ?? null,
            }],
          })
        } catch (error) {
          this.log('Adventure fixed follow action failed:', errorMessage(error))
          this._updateScript(binding, record, {
            ran: true,
            actions: [{ type: 'follow', ok: false, error: errorMessage(error) }],
          })
        }
        continue
      }

      if (item.mode === 'script') {
        const actions = Array.isArray(item.script) ? item.script : []
        const results = []
        let stopped = false
        for (const action of actions) {
          const type = action?.type
          if (type === 'ignore') {
            results.push({ type: 'ignore', ok: true })
            stopped = true
            break
          }
          if (type === 'say') {
            try {
              await this.service.say({
                text: action.text,
                ...(signal ? { signal } : {}),
              })
              results.push({ type: 'say', ok: true, text: action.text })
            } catch (error) {
              this.log('Adventure script say action failed:', errorMessage(error))
              results.push({ type: 'say', ok: false, error: errorMessage(error) })
            }
            continue
          }
          if (type === 'follow') {
            if (followedThisBatch) {
              results.push({ type: 'follow', ok: false, skipped: true, error: 'already followed in this batch' })
              continue
            }
            followedThisBatch = true
            const targetId = item.actorId || nearestOtherActor(latestState)?.actorId || null
            if (!targetId) {
              results.push({ type: 'follow', ok: false, skipped: true, error: 'no target actor' })
              continue
            }
            try {
              const followed = await followActor(this.service, latestState, targetId, {
                maxMoves: this.maxFollowMoves,
                ...(signal ? { signal } : {}),
              })
              if (followed?.state) latestState = followed.state
              results.push({
                type: 'follow',
                ok: true,
                moved: Number.isInteger(followed?.moved) ? followed.moved : 0,
                stopped: followed?.stopped ?? null,
              })
            } catch (error) {
              this.log('Adventure script follow action failed:', errorMessage(error))
              results.push({ type: 'follow', ok: false, error: errorMessage(error) })
            }
            continue
          }
          if (type === 'interact') {
            if (typeof this.service.interact !== 'function') {
              const message = 'the game adapter does not support interact'
              this.log('Adventure script interact action failed:', message)
              results.push({ type: 'interact', ok: false, error: message })
              continue
            }
            try {
              const outcome = await this.service.interact({
                ...(signal ? { signal } : {}),
              })
              if (outcome?.state) latestState = outcome.state
              const entry = {
                type: 'interact',
                ok: true,
                collected: outcome?.result?.collected ?? null,
              }
              if (outcome?.result?.reason) entry.reason = outcome.result.reason
              results.push(entry)
            } catch (error) {
              this.log('Adventure script interact action failed:', errorMessage(error))
              results.push({ type: 'interact', ok: false, error: errorMessage(error) })
            }
            continue
          }
          results.push({
            type: typeof type === 'string' ? type : 'unknown',
            ok: false,
            error: 'unsupported script action',
          })
        }
        // Cooldown covers running a script, including partially failed scripts.
        this._mark(agentId, item, now, worldId)
        this._updateScript(binding, record, {
          ran: true,
          actions: results,
          ...(stopped ? { stopped: true } : {}),
        })
      }
    }

    if (notifications.length > 0) {
      // Stable priority order: special (level 4) first.
      notifications.sort((a, b) => Number(b.level === 4) - Number(a.level === 4))
      await this.notify(agentId, notifications, latestState)
    }
  }
}
