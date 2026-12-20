const GAME_ERROR_HINTS = {
  ROOM_NOT_FOUND: 'Check the six-character room code with gomoku_list.',
  ROOM_NOT_READY: 'The opponent has not joined yet, so the game has not started.',
  ROOM_FULL: 'Both seats are taken. You can still spectate with gomoku_get_state.',
  SIDE_TAKEN: 'That side already has a player. Join without specifying a side or pick the open side.',
  NOT_YOUR_TURN: 'Wait for your turn; the plugin will notify you when the opponent moves.',
  CELL_OCCUPIED: 'That intersection already has a stone. Choose an empty point.',
  GAME_OVER: 'The game is over. Use gomoku_rematch or create a new room.',
  GAME_NOT_FINISHED: 'The game is still in progress.',
  UNAUTHORIZED: 'The saved seat is not recognized by the server. Join the room again with gomoku_join.',
}

/**
 * GameService adapter for the current Go HTTP server.
 *
 * This is the only file that knows the server's HTTP endpoints. A replacement
 * server implements the same GameService shape in its own adapter and the
 * gomoku_* tools stay untouched.
 */
export class GomokuHttpService {
  constructor({ baseUrl, publicUrl, ensureReady = async () => {} }) {
    if (typeof baseUrl !== 'string' || baseUrl.trim() === '') {
      throw new TypeError('GomokuHttpService requires a baseUrl')
    }
    if (typeof publicUrl !== 'string' || publicUrl.trim() === '') {
      throw new TypeError('GomokuHttpService requires a publicUrl')
    }
    this.baseUrl = baseUrl.replace(/\/+$/, '')
    this.publicUrl = publicUrl.replace(/\/+$/, '')
    this.ensureReady = ensureReady
  }

  roomUrl(code) {
    return `${this.publicUrl}/?room=${encodeURIComponent(code)}`
  }

  async request(method, path, options = {}) {
    const { token, body, signal, timeoutMs = 15000 } = options
    await this.ensureReady()
    const headers = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (token) headers.Authorization = `Bearer ${token}`
    const timeoutSignal = AbortSignal.timeout(timeoutMs)
    const requestSignal = signal ? AbortSignal.any([signal, timeoutSignal]) : timeoutSignal

    let response
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: requestSignal,
      })
    } catch (error) {
      if (signal?.aborted) throw error
      throw new Error(`Cannot reach the Gomoku game server at ${this.baseUrl}: ${error?.message || error}`)
    }

    let payload = null
    try {
      payload = await response.json()
    } catch (error) {
      payload = null
    }
    if (!response.ok) {
      const info = payload && typeof payload === 'object' ? payload.error : null
      const failure = new Error(info?.message || `Gomoku server returned HTTP ${response.status}`)
      failure.code = info?.code || 'HTTP_ERROR'
      failure.status = response.status
      const hint = GAME_ERROR_HINTS[failure.code]
      if (hint) failure.message += ` Hint: ${hint}`
      throw failure
    }
    if (payload === null) throw new Error('Gomoku server returned an empty response.')
    return payload
  }

  async createRoom({ name, side, kind, signal }) {
    const response = await this.request('POST', '/api/rooms', {
      body: { name, side, kind },
      signal,
    })
    return { room: response.room, side: response.side, token: response.token }
  }

  async joinRoom({ room, token, name, side, kind, signal }) {
    const response = await this.request('POST', `/api/rooms/${encodeURIComponent(room)}/join`, {
      body: { name, side, kind },
      token,
      signal,
    })
    return { room: response.room, side: response.side, token: response.token }
  }

  async listRooms({ includeFinished = false, signal } = {}) {
    const response = await this.request(
      'GET',
      `/api/rooms?include_finished=${includeFinished ? 'true' : 'false'}`,
      { signal },
    )
    return Array.isArray(response.rooms) ? response.rooms : []
  }

  async getRoom({ room, signal }) {
    const response = await this.request('GET', `/api/rooms/${encodeURIComponent(room)}`, { signal })
    return response.room
  }

  async waitForRoom({ room, since, timeoutSeconds = 20, signal }) {
    const seconds = Math.max(0, Math.min(25, Number(timeoutSeconds) || 20))
    const response = await this.request(
      'GET',
      `/api/rooms/${encodeURIComponent(room)}/wait?since=${since}&timeout=${seconds}`,
      { signal, timeoutMs: seconds * 1000 + 6000 },
    )
    return { room: response.room, changed: Boolean(response.changed) }
  }

  async move({ room, token, x, y, signal }) {
    const response = await this.request('POST', `/api/rooms/${encodeURIComponent(room)}/move`, {
      body: { x, y },
      token,
      signal,
    })
    return response.room
  }

  async chat({ room, token, text, signal }) {
    const response = await this.request('POST', `/api/rooms/${encodeURIComponent(room)}/chat`, {
      body: { text },
      token,
      signal,
    })
    return response.room
  }

  async resign({ room, token, signal }) {
    const response = await this.request('POST', `/api/rooms/${encodeURIComponent(room)}/resign`, {
      token,
      signal,
    })
    return response.room
  }

  async rematch({ room, token, signal }) {
    const response = await this.request('POST', `/api/rooms/${encodeURIComponent(room)}/rematch`, {
      token,
      signal,
    })
    return response.room
  }
}
