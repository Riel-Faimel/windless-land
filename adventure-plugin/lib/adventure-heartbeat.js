export const DEFAULT_HEARTBEAT_INTERVAL_MS = 10_000
/** The server's default presence grace is 30 seconds; never wait longer than this. */
export const MAX_HEARTBEAT_INTERVAL_MS = 10_000

export function isHeartbeatFatalError(error) {
  const status = error?.status
  return status === 401 || status === 403
}

/**
 * A single sequential heartbeat loop for one bound account agent.
 *
 * There is at most one outstanding timer and one in-flight request at a time:
 * the next beat is scheduled only after the previous request settles. stop()
 * clears the timer and aborts the in-flight request. Starting an already
 * running loop is a no-op, so callers cannot accumulate duplicate timers.
 */
export class AdventureHeartbeat {
  constructor({
    heartbeat,
    intervalMs = DEFAULT_HEARTBEAT_INTERVAL_MS,
    getIntervalMs = null,
    isFatal = isHeartbeatFatalError,
    onFatal = null,
    log = () => {},
    setTimer = setTimeout,
    clearTimer = clearTimeout,
  }) {
    if (typeof heartbeat !== 'function') {
      throw new TypeError('AdventureHeartbeat requires a heartbeat function')
    }
    if (!Number.isFinite(intervalMs) || intervalMs <= 0) {
      throw new TypeError('AdventureHeartbeat intervalMs must be a positive number')
    }
    this.heartbeat = heartbeat
    this.intervalMs = Math.min(intervalMs, MAX_HEARTBEAT_INTERVAL_MS)
    this.getIntervalMs = typeof getIntervalMs === 'function' ? getIntervalMs : null
    this.isFatal = typeof isFatal === 'function' ? isFatal : () => false
    this.onFatal = typeof onFatal === 'function' ? onFatal : null
    this.log = typeof log === 'function' ? log : () => {}
    this._setTimer = setTimer
    this._clearTimer = clearTimer
    this._timer = null
    this._running = false
    this._epoch = 0
    this._controller = null
    this.lastError = null
  }

  get running() {
    return this._running
  }

  _nextInterval() {
    let value = this.intervalMs
    if (this.getIntervalMs) {
      try {
        const candidate = this.getIntervalMs()
        if (Number.isFinite(candidate) && candidate > 0) value = candidate
      } catch (error) {
        this.log('Adventure heartbeat interval check failed:', error?.message || error)
      }
    }
    return Math.max(25, Math.min(value, MAX_HEARTBEAT_INTERVAL_MS))
  }

  start() {
    if (this._running) return this
    this._running = true
    this._epoch += 1
    this._controller = new AbortController()
    this.lastError = null
    this._schedule(this._epoch)
    return this
  }

  _schedule(epoch) {
    if (!this._running || epoch !== this._epoch) return
    if (this._timer !== null) this._clearTimer(this._timer)
    this._timer = this._setTimer(() => {
      this._timer = null
      void this._tick(epoch)
    }, this._nextInterval())
    if (this._timer && typeof this._timer.unref === 'function') this._timer.unref()
  }

  async _tick(epoch) {
    if (!this._running || epoch !== this._epoch) return
    const signal = this._controller?.signal
    try {
      await this.heartbeat(signal)
      this.lastError = null
    } catch (error) {
      if (!this._running || epoch !== this._epoch) return
      this.lastError = error
      if (this.isFatal(error)) {
        this.stop()
        try {
          this.onFatal?.(error)
        } catch (callbackError) {
          this.log('Adventure heartbeat fatal handler failed:', callbackError?.message || callbackError)
        }
        return
      }
      this.log('Adventure account heartbeat failed:', error?.message || error)
    }
    if (!this._running || epoch !== this._epoch) return
    this._schedule(epoch)
  }

  stop() {
    if (!this._running && this._timer === null && this._controller === null) return
    this._running = false
    this._epoch += 1
    if (this._timer !== null) {
      this._clearTimer(this._timer)
      this._timer = null
    }
    const controller = this._controller
    this._controller = null
    controller?.abort()
  }
}
