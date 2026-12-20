import { readFile } from 'node:fs/promises'

const DEFAULT_TIMEOUT_MS = 8000
const SUPPORTED_API_VERSIONS = new Set([1, 2])

/**
 * Adapter for the loopback HTTP API exposed by the running Python game.
 * The game writes its port and one-time token to a session file; this class
 * reads that file per call and never binds a port itself.
 */
export class AdventureHttpService {
  constructor({ sessionFile, timeoutMs = DEFAULT_TIMEOUT_MS }) {
    if (typeof sessionFile !== 'string' || sessionFile.trim() === '') {
      throw new TypeError('AdventureHttpService requires a sessionFile')
    }
    this.sessionFile = sessionFile
    this.timeoutMs = timeoutMs
  }

  async _session() {
    let text
    try {
      text = await readFile(this.sessionFile, 'utf8')
    } catch (error) {
      throw new Error(`No running Adventure game found (missing session file ${this.sessionFile}). Start the game window with "python -m adventure", then try again.`)
    }
    let info
    try {
      info = JSON.parse(text)
    } catch (error) {
      throw new Error(`The Adventure session file is not valid JSON: ${this.sessionFile}`)
    }
    if (!info || info.app !== 'yam-adventure') {
      throw new Error(`The session file at ${this.sessionFile} does not belong to the Adventure game.`)
    }
    if (!SUPPORTED_API_VERSIONS.has(info.apiVersion)) {
      throw new Error(`The Adventure game reports an unsupported API version (${info.apiVersion}).`)
    }
    if (!Number.isInteger(info.port) || info.port < 1 || info.port > 65535 || typeof info.token !== 'string' || info.token === '') {
      throw new Error(`The Adventure session file is invalid: ${this.sessionFile}`)
    }
    return info
  }

  async _request(method, path, { body, signal, timeoutMs = this.timeoutMs } = {}) {
    const session = await this._session()
    const timeout = AbortSignal.timeout(Math.max(1000, timeoutMs))
    const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout
    const headers = { Accept: 'application/json', Authorization: `Bearer ${session.token}` }
    if (body !== undefined) headers['Content-Type'] = 'application/json'

    let response
    try {
      response = await fetch(`http://127.0.0.1:${session.port}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: requestSignal,
      })
    } catch (error) {
      if (signal?.aborted) throw error
      if (timeout.aborted) {
        throw new Error(`Timed out waiting for the Adventure game at 127.0.0.1:${session.port}.`)
      }
      throw new Error(`Cannot reach the Adventure game at 127.0.0.1:${session.port}. Make sure the game window is still open (start it with "python -m adventure").`)
    }

    let payload = null
    try {
      payload = await response.json()
    } catch (error) {
      payload = null
    }
    if (!response.ok) {
      const info = payload && typeof payload === 'object' ? payload.error : null
      const failure = new Error(info?.message || `Adventure game API returned HTTP ${response.status}.`)
      failure.code = info?.code || 'HTTP_ERROR'
      failure.status = response.status
      throw failure
    }
    if (payload === null) throw new Error('The Adventure game API returned an empty response.')
    return payload
  }

  _state(response) {
    if (!response || response.ok !== true || !response.state || typeof response.state !== 'object') {
      throw new Error('The Adventure game API returned an invalid state response.')
    }
    return response.state
  }

  async getState({ signal } = {}) {
    const response = await this._request('GET', '/api/state', { signal })
    return this._state(response)
  }

  /**
   * Fetch a compact observation. API v2 can long-poll for a revision change;
   * an API v1 game has no observe route, so this falls back to legacy polling.
   */
  async observe({ radius = 2, waitMs = 4000, sinceRevision, signal } = {}) {
    const session = await this._session()
    if (session.apiVersion < 2) {
      const state = await this.getState({ signal })
      return { observation: state, changed: true, longPoll: false }
    }

    const query = new URLSearchParams()
    query.set('radius', String(radius))
    if (Number.isInteger(waitMs) && waitMs > 0) query.set('waitMs', String(waitMs))
    if (Number.isInteger(sinceRevision)) query.set('since', String(sinceRevision))
    const response = await this._request('GET', `/api/observe?${query.toString()}`, {
      signal,
      timeoutMs: Math.max(this.timeoutMs, waitMs + 2000),
    })
    if (!response || response.ok !== true
      || !response.observation || typeof response.observation !== 'object') {
      throw new Error('The Adventure game API returned an invalid observation response.')
    }
    return {
      observation: response.observation,
      changed: Boolean(response.changed),
      longPoll: true,
    }
  }

  async join({ name, signal } = {}) {
    const body = {}
    if (name !== undefined) body.name = name
    const response = await this._request('POST', '/api/join', { body, signal })
    return {
      created: Boolean(response.created),
      companion: response.companion,
      state: this._state(response),
    }
  }

  async move({ dx, dy, steps, signal } = {}) {
    const response = await this._request('POST', '/api/move', {
      body: { dx, dy, ...(steps === undefined ? {} : { steps }) },
      signal,
    })
    return {
      result: response.result && typeof response.result === 'object'
        ? response.result
        : { moved: 0, blocked: null },
      state: this._state(response),
    }
  }

  async say({ text, signal } = {}) {
    const response = await this._request('POST', '/api/say', { body: { text }, signal })
    return { text: typeof response.text === 'string' ? response.text : text }
  }
}
