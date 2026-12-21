import { setTimeout as delay } from 'node:timers/promises'
import { detectNeighborhoodChange, snapshotNeighborhood, WATCH_RADIUS } from './adventure-events.js'

export const DEFAULT_WATCH_INTERVAL_MS = 350
export const DEFAULT_OBSERVE_WAIT_MS = 4000

function pause(ms, signal) {
  if (signal.aborted) return Promise.resolve()
  return delay(ms, undefined, { signal }).catch(() => {})
}

/**
 * Polls the running game and turns changes in the companion's 5x5 neighborhood
 * into event callbacks. The watcher owns its polling loop; binding it to a live
 * agent is the caller's responsibility.
 */
export class AdventureNeighborhoodWatcher {
  constructor({
    service,
    onEvent,
    onWorldMismatch = () => {},
    log = () => {},
    intervalMs = DEFAULT_WATCH_INTERVAL_MS,
    observeWaitMs = DEFAULT_OBSERVE_WAIT_MS,
    errorBackoffMs = 800,
    maxBackoffMs = 5000,
    radius = WATCH_RADIUS,
  }) {
    if (!service || typeof service.getState !== 'function') {
      throw new TypeError('AdventureNeighborhoodWatcher requires a state service')
    }
    if (typeof onEvent !== 'function') {
      throw new TypeError('AdventureNeighborhoodWatcher requires an onEvent callback')
    }
    if (typeof onWorldMismatch !== 'function') {
      throw new TypeError('AdventureNeighborhoodWatcher onWorldMismatch must be a function')
    }
    this.service = service
    this.onEvent = onEvent
    this.onWorldMismatch = onWorldMismatch
    this.log = log
    this.intervalMs = intervalMs
    this.observeWaitMs = observeWaitMs
    this.errorBackoffMs = errorBackoffMs
    this.maxBackoffMs = maxBackoffMs
    this.radius = radius
    this._agentId = null
    this._worldId = null
    this._foreignWorldId = undefined
    this._baseline = null
    this._lastRevision = null
    this._epoch = 0
    this._abort = null
    this._loop = null
    this._lastErrorLogAt = 0
  }

  get agentId() {
    return this._agentId
  }

  /**
   * Bind the watcher to a live agent and world. When initialState is supplied
   * it becomes the baseline, so the state the agent just received is not
   * replayed as an event. On a resume without state, worldId is supplied from
   * the persisted binding; the first matching observation establishes a fresh
   * baseline silently.
   */
  setAgent(agentId, initialState = null, worldId = null) {
    if (typeof agentId !== 'string' || agentId.trim() === '') {
      this.stop()
      return
    }
    const stateWorldId = initialState && typeof initialState.worldId === 'string'
      && initialState.worldId !== ''
      ? initialState.worldId
      : null
    this._agentId = agentId
    this._worldId = stateWorldId
      || (typeof worldId === 'string' && worldId.trim() !== '' ? worldId : null)
    this._foreignWorldId = undefined
    const initialStateMatches = !this._worldId
      || (initialState && initialState.worldId === this._worldId)
    this._baseline = initialState && initialStateMatches
      ? snapshotNeighborhood(initialState, this.radius)
      : null
    this._lastRevision = initialStateMatches
      && initialState
      && Number.isInteger(initialState.revision)
      ? initialState.revision
      : null
    this._epoch += 1
    this._ensureLoop()
  }

  /**
   * Update the baseline from state the bound agent has just observed via a tool.
   * Tool results suppress events for changes the agent has already seen. A
   * state from another world is never allowed to become this watcher's baseline.
   */
  observe(agentId, state) {
    if (agentId !== this._agentId) return false
    if (this._worldId && state?.worldId !== this._worldId) return false
    this._baseline = snapshotNeighborhood(state, this.radius)
    if (state && Number.isInteger(state.revision)) this._lastRevision = state.revision
    this._epoch += 1
    return true
  }

  stop() {
    this._agentId = null
    this._worldId = null
    this._foreignWorldId = undefined
    this._baseline = null
    this._lastRevision = null
    this._epoch += 1
    const controller = this._abort
    this._abort = null
    this._loop = null
    controller?.abort()
  }

  _ensureLoop() {
    if (this._loop || !this._agentId) return
    const controller = new AbortController()
    this._abort = controller
    let loop = null
    loop = this._run(controller)
      .catch((error) => {
        if (!controller.signal.aborted) {
          this.log('Adventure nearby watcher stopped:', error?.message || error)
        }
      })
      .finally(() => {
        if (this._loop === loop) {
          this._loop = null
          this._abort = null
        }
      })
    this._loop = loop
  }

  _logError(error, failures) {
    const now = Date.now()
    if (failures > 1 && now - this._lastErrorLogAt < 30000) return
    this._lastErrorLogAt = now
    this.log('Adventure nearby watcher:', error?.message || error)
  }

  async _nextObservation(signal) {
    if (typeof this.service.observe === 'function') {
      const result = await this.service.observe({
        radius: this.radius,
        waitMs: this.observeWaitMs,
        sinceRevision: this._lastRevision,
        signal,
      })
      if (!result
        || typeof result !== 'object'
        || !result.observation
        || typeof result.observation !== 'object') {
        throw new Error('Adventure state service returned an invalid observation.')
      }
      return { state: result.observation, longPoll: Boolean(result.longPoll) }
    }
    return { state: await this.service.getState({ signal }), longPoll: false }
  }

  async _run(controller) {
    const signal = controller.signal
    let failures = 0

    while (!signal.aborted) {
      const agentId = this._agentId
      if (!agentId) break
      const epoch = this._epoch
      let longPoll = false

      try {
        const result = await this._nextObservation(signal)
        longPoll = result.longPoll
        if (signal.aborted) break
        if (this._agentId !== agentId || this._epoch !== epoch) {
          await pause(this.intervalMs, signal)
          continue
        }
        const state = result.state
        const stateWorldId = typeof state.worldId === 'string' && state.worldId !== ''
          ? state.worldId
          : ''
        if (this._worldId && stateWorldId !== this._worldId) {
          // Never compare a different world with the bound world's baseline.
          // Clear both identity-bound cursors and let the plugin discard stale
          // queued notifications. The agent must adventure_join to bind it.
          this._baseline = null
          this._lastRevision = null
          failures = 0
          if (this._foreignWorldId !== stateWorldId) {
            this._foreignWorldId = stateWorldId
            try {
              await this.onWorldMismatch(agentId, this._worldId, state, signal)
            } catch (error) {
              this.log('Adventure world-mismatch handler failed:', error?.message || error)
            }
          }
          await pause(this.intervalMs, signal)
          continue
        }
        this._foreignWorldId = undefined
        if (Number.isInteger(state.revision)) this._lastRevision = state.revision

        failures = 0
        const snapshot = snapshotNeighborhood(state, this.radius)
        if (!snapshot) {
          this._baseline = null
        } else if (!this._baseline) {
          this._baseline = snapshot
        } else {
          const event = detectNeighborhoodChange(this._baseline, snapshot)
          this._baseline = snapshot
          if (event) {
            try {
              await this.onEvent(agentId, event, state, signal)
            } catch (error) {
              this.log('Adventure nearby event handler failed:', error?.message || error)
            }
          }
        }
      } catch (error) {
        if (signal.aborted) break
        failures += 1
        this._logError(error, failures)
        await pause(Math.min(this.maxBackoffMs, this.errorBackoffMs * 2 ** Math.min(failures - 1, 5)), signal)
        continue
      }

      if (!longPoll) await pause(this.intervalMs, signal)
    }
  }
}
