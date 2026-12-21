import { followActor } from './adventure-actions.js'
import { planNeighborhoodEvent } from './adventure-policy.js'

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

/**
 * Turns one raw watcher delta into fixed actions and/or an agent notification.
 *
 * The service is bound to one controlled actor. Policy resolution and routine
 * actions happen entirely in the plugin; only planned "notify" entries are
 * passed to the callback, in one batch.
 */
export class AdventureEventDispatcher {
  constructor({
    service,
    getPolicy,
    notify,
    log = () => {},
    now = Date.now,
    maxFollowMoves = 16,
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
    this._handledAt = new Map()
  }

  _key(agentId, item, worldId) {
    return `${agentId}\u0000${worldId || ''}\u0000${item.type}\u0000${item.actorId || ''}`
  }

  _coolingDown(agentId, item, now, worldId) {
    if (!item.cooldownMs) return false
    const last = this._handledAt.get(this._key(agentId, item, worldId))
    return typeof last === 'number' && now - last < item.cooldownMs
  }

  _mark(agentId, item, now, worldId) {
    this._handledAt.set(this._key(agentId, item, worldId), now)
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
    const planned = planNeighborhoodEvent(policy, event)
    if (planned.length === 0) return
    const worldId = typeof state?.worldId === 'string' ? state.worldId : ''

    const notifications = []
    let followedThisBatch = false
    let latestState = state

    for (const item of planned) {
      if (item.mode === 'ignore') continue
      if (this._coolingDown(agentId, item, now, worldId)) continue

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
        } catch (error) {
          this.log('Adventure fixed say action failed:', error?.message || error)
        }
        continue
      }

      if (item.mode === 'follow') {
        if (followedThisBatch) continue
        followedThisBatch = true
        let targetId = item.actorId || null
        if (!targetId) targetId = nearestOtherActor(state)?.actorId || null
        if (!targetId) continue
        try {
          const followed = await followActor(this.service, state, targetId, {
            maxMoves: this.maxFollowMoves,
            ...(signal ? { signal } : {}),
          })
          if (followed?.state) latestState = followed.state
          this._mark(agentId, item, now, worldId)
        } catch (error) {
          this.log('Adventure fixed follow action failed:', error?.message || error)
        }
      }
    }

    if (notifications.length > 0) {
      await this.notify(agentId, notifications, latestState)
    }
  }
}
