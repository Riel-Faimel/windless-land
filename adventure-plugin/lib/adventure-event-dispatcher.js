import { followHuman } from './adventure-actions.js'
import { planNeighborhoodEvent } from './adventure-policy.js'

/**
 * Turns one raw watcher delta into fixed actions and/or an agent notification.
 *
 * Policy resolution and routine actions happen entirely in the plugin. Only
 * planned "notify" entries are passed to the callback, in one batch.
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

  _key(agentId, type) {
    return `${agentId}\u0000${type}`
  }

  _coolingDown(agentId, item, now) {
    if (!item.cooldownMs) return false
    const last = this._handledAt.get(this._key(agentId, item.type))
    return typeof last === 'number' && now - last < item.cooldownMs
  }

  _mark(agentId, type, now) {
    this._handledAt.set(this._key(agentId, type), now)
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

    const notifications = []
    let followedThisBatch = false
    let latestState = state

    for (const item of planned) {
      if (item.mode === 'ignore') continue
      if (this._coolingDown(agentId, item, now)) continue

      if (item.mode === 'notify') {
        notifications.push(item)
        this._mark(agentId, item.type, now)
        continue
      }

      if (item.mode === 'say') {
        try {
          await this.service.say({ text: item.action.text, ...(signal ? { signal } : {}) })
          this._mark(agentId, item.type, now)
        } catch (error) {
          this.log('Adventure fixed say action failed:', error?.message || error)
        }
        continue
      }

      if (item.mode === 'follow') {
        if (followedThisBatch) continue
        followedThisBatch = true
        try {
          const followed = await followHuman(this.service, state, {
            maxMoves: this.maxFollowMoves,
            ...(signal ? { signal } : {}),
          })
          if (followed?.state) latestState = followed.state
          this._mark(agentId, item.type, now)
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
