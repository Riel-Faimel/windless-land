import { readFile } from 'node:fs/promises'
import { packWire, unpackWire, WIRE_CONTENT_TYPE } from './wire.js'

const DEFAULT_TIMEOUT_MS = 8000
const SUPPORTED_API_VERSIONS = new Set([4])

function controllerKey(worldId, actorId) {
  return `${worldId}\u0000${actorId}`
}

/**
 * Adapter for the loopback HTTP API exposed by the running Python game.
 *
 * World-level operations use the host token from the session file. Actor
 * operations use a controller token. The adapter caches controller tokens in
 * memory and transparently reclaims its AI actor after a game restart; it does
 * not create a new actor unless joinNew() is explicitly called.
 */
export class AdventureHttpService {
  constructor({ sessionFile, fallbackSessionFiles = [], timeoutMs = DEFAULT_TIMEOUT_MS }) {
    if (typeof sessionFile !== 'string' || sessionFile.trim() === '') {
      throw new TypeError('AdventureHttpService requires a sessionFile')
    }
    this.sessionFile = sessionFile
    this.sessionFiles = [...new Set([
      sessionFile,
      ...(Array.isArray(fallbackSessionFiles) ? fallbackSessionFiles : []),
    ].filter((file) => typeof file === 'string' && file.trim() !== ''))]
    this.timeoutMs = timeoutMs
    this._grants = new Map()
  }

  _parseSession(text, file) {
    let info
    try {
      info = JSON.parse(text)
    } catch (error) {
      throw new Error(`The Adventure session file is not valid JSON: ${file}`)
    }
    if (!info || info.app !== 'yam-adventure') {
      throw new Error(`The session file at ${file} does not belong to the Adventure game.`)
    }
    if (!SUPPORTED_API_VERSIONS.has(info.apiVersion)) {
      throw new Error(`The Adventure game reports an unsupported API version (${info.apiVersion}).`)
    }
    if (!Number.isInteger(info.port) || info.port < 1 || info.port > 65535
      || typeof info.token !== 'string' || info.token === ''
      || typeof info.worldId !== 'string' || info.worldId === ''
      || typeof info.worldName !== 'string' || info.worldName === '') {
      throw new Error(`The Adventure session file is invalid: ${file}`)
    }
    return info
  }

  async _session() {
    let lastError = null
    for (const file of this.sessionFiles) {
      let text
      try {
        text = await readFile(file, 'utf8')
      } catch (error) {
        lastError = error
        continue
      }
      try {
        return this._parseSession(text, file)
      } catch (error) {
        lastError = error
      }
    }
    if (lastError && lastError.code !== 'ENOENT') throw lastError
    throw new Error(`No running Adventure game found (missing session file ${this.sessionFile}). Open the world manager with "python -m adventure" and start a world, then try again.`)
  }

  async _request(method, path, {
    body,
    signal,
    timeoutMs = this.timeoutMs,
    token,
    expectedWorldId,
  } = {}) {
    const session = await this._session()
    const timeout = AbortSignal.timeout(Math.max(1000, timeoutMs))
    const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout
    const headers = {
      Accept: WIRE_CONTENT_TYPE,
      Authorization: `Bearer ${token || session.token}`,
    }
    if (body !== undefined) headers['Content-Type'] = WIRE_CONTENT_TYPE
    if (typeof expectedWorldId === 'string' && expectedWorldId !== '') {
      headers['X-Adventure-World'] = expectedWorldId
    }

    let response
    try {
      response = await fetch(`http://127.0.0.1:${session.port}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : packWire(body),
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
      payload = unpackWire(new Uint8Array(await response.arrayBuffer()))
    } catch (error) {
      payload = null
    }
    if (!response.ok) {
      const info = payload && typeof payload === 'object' ? payload.error : null
      const failure = new Error(info?.message || `Adventure game API returned HTTP ${response.status}.`)
      failure.code = info?.code || 'HTTP_ERROR'
      failure.status = response.status
      if (info?.currentWorldId) failure.currentWorldId = info.currentWorldId
      if (info?.currentWorldName) failure.currentWorldName = info.currentWorldName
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

  _rememberGrant(session, actorId, response) {
    if (!response || typeof response.token !== 'string' || response.token === '') {
      throw new Error('The Adventure game did not issue a controller token.')
    }
    this._grants.set(controllerKey(session.worldId, actorId), {
      token: response.token,
      controllerId: response.controllerId,
      sessionToken: session.token,
    })
  }

  _forgetGrant(session, actorId) {
    this._grants.delete(controllerKey(session.worldId, actorId))
  }

  _expectedWorldError(session, expectedWorldId) {
    if (typeof expectedWorldId !== 'string' || expectedWorldId === '') return null
    if (session.worldId === expectedWorldId) return null
    const failure = new Error(
      `The running world is ${session.worldName || session.worldId} (${session.worldId}), `
      + `but this actor is bound to world ${expectedWorldId}. Call adventure_join to bind the current world.`,
    )
    failure.code = 'WORLD_MISMATCH'
    failure.currentWorldId = session.worldId
    failure.currentWorldName = session.worldName
    return failure
  }

  async _ensureController(actorId, expectedWorldId, signal) {
    if (typeof actorId !== 'string' || actorId.trim() === '') {
      throw new Error('A controller operation requires an actorId.')
    }
    const session = await this._session()
    const mismatch = this._expectedWorldError(session, expectedWorldId)
    if (mismatch) throw mismatch
    const key = controllerKey(session.worldId, actorId)
    const cached = this._grants.get(key)
    if (cached && cached.sessionToken === session.token) return cached.token
    this._grants.delete(key)
    const response = await this._request('POST', '/api/controllers', {
      body: { kind: 'ai', actorId, force: true },
      signal,
      token: session.token,
      ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
        ? { expectedWorldId }
        : {}),
    })
    this._rememberGrant(session, actorId, response)
    return response.token
  }

  async _withController(actorId, expectedWorldId, action, signal) {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const token = await this._ensureController(actorId, expectedWorldId, signal)
      try {
        return await action(token)
      } catch (error) {
        if (error?.status === 401 && attempt === 0) {
          const session = await this._session()
          this._forgetGrant(session, actorId)
          continue
        }
        throw error
      }
    }
    throw new Error('The controller token could not be refreshed.')
  }

  async worldInfo({ signal } = {}) {
    const response = await this._request('GET', '/api/world', { signal })
    if (!response || !response.world || typeof response.world !== 'object') {
      throw new Error('The Adventure game API returned an invalid world response.')
    }
    return response.world
  }

  async getState({
    actorId,
    width = 21,
    height = 11,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(actorId, expectedWorldId, async (token) => {
      const query = new URLSearchParams({
        center: actorId,
        width: String(width),
        height: String(height),
      })
      return this._request('GET', `/api/world/view?${query.toString()}`, {
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      })
    }, signal)
    return this._state(response)
  }

  async observe({ actorId, radius = 2, waitMs = 4000, sinceRevision, signal } = {}) {
    const query = new URLSearchParams({
      center: actorId,
      radius: String(radius),
    })
    if (Number.isInteger(waitMs) && waitMs > 0) query.set('waitMs', String(waitMs))
    if (Number.isInteger(sinceRevision)) query.set('since', String(sinceRevision))
    const response = await this._request('GET', `/api/world/observe?${query.toString()}`, {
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

  async joinNew({ kind = 'ai', name, spawnNearActorId, signal } = {}) {
    const session = await this._session()
    const body = { kind }
    if (name !== undefined) body.name = name
    if (spawnNearActorId !== undefined) body.spawnNearActorId = spawnNearActorId
    const response = await this._request('POST', '/api/controllers', {
      body,
      signal,
      token: session.token,
    })
    const actor = response.actor
    if (!actor || typeof actor.actorId !== 'string') {
      throw new Error('The Adventure game returned an invalid actor claim.')
    }
    this._rememberGrant(session, actor.actorId, response)
    return {
      controllerId: response.controllerId,
      token: response.token,
      actor,
      created: Boolean(response.created),
      reclaimed: Boolean(response.reclaimed),
      worldId: response.worldId,
      worldName: response.worldName,
    }
  }

  async claimActor({
    actorId,
    kind = 'ai',
    name,
    rename = false,
    force = true,
    expectedWorldId,
    signal,
  } = {}) {
    const session = await this._session()
    const mismatch = this._expectedWorldError(session, expectedWorldId)
    if (mismatch) throw mismatch
    const body = { kind, actorId, force, rename }
    if (name !== undefined) body.name = name
    const response = await this._request('POST', '/api/controllers', {
      body,
      signal,
      token: session.token,
      ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
        ? { expectedWorldId }
        : {}),
    })
    const actor = response.actor
    if (!actor || typeof actor.actorId !== 'string') {
      throw new Error('The Adventure game returned an invalid actor claim.')
    }
    this._rememberGrant(session, actor.actorId, response)
    return {
      controllerId: response.controllerId,
      token: response.token,
      actor,
      created: Boolean(response.created),
      reclaimed: Boolean(response.reclaimed),
      worldId: response.worldId,
      worldName: response.worldName,
    }
  }

  async move({
    actorId,
    dx,
    dy,
    steps,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(actorId, expectedWorldId, (token) => {
      const body = { action: 'move', dx, dy }
      if (steps !== undefined) body.steps = steps
      return this._request('POST', `/api/actors/${encodeURIComponent(actorId)}/commands`, {
        body,
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      })
    }, signal)
    const state = await this.getState({ actorId, expectedWorldId, signal })
    return {
      result: response.result && typeof response.result === 'object'
        ? response.result
        : { moved: 0, blockedBy: null, generated: 0 },
      state,
    }
  }

  async say({ actorId, text, signal, expectedWorldId } = {}) {
    const response = await this._withController(actorId, expectedWorldId, (token) => this._request(
      'POST',
      `/api/actors/${encodeURIComponent(actorId)}/commands`,
      {
        body: { action: 'say', text },
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      },
    ), signal)
    return { text: typeof response.text === 'string' ? response.text : text }
  }

  async interact({ actorId, signal, expectedWorldId } = {}) {
    const response = await this._withController(actorId, expectedWorldId, (token) => this._request(
      'POST',
      `/api/actors/${encodeURIComponent(actorId)}/commands`,
      {
        body: { action: 'interact' },
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      },
    ), signal)
    const result = response.result && typeof response.result === 'object'
      ? response.result
      : { collected: null }
    const inventory = response.inventory && typeof response.inventory === 'object'
      ? response.inventory
      : undefined
    const state = await this.getState({ actorId, expectedWorldId, signal })
    return { result, inventory: inventory ?? state.inventory, state }
  }

  async inventory({ actorId, signal, expectedWorldId } = {}) {
    const response = await this._withController(actorId, expectedWorldId, (token) => this._request(
      'POST',
      `/api/actors/${encodeURIComponent(actorId)}/commands`,
      {
        body: { action: 'inventory' },
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      },
    ), signal)
    if (!response.inventory || typeof response.inventory !== 'object') {
      throw new Error('The Adventure game API returned an invalid inventory response.')
    }
    return { inventory: response.inventory }
  }

  async inventoryMove({
    actorId,
    from,
    fromIndex,
    to,
    toIndex,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(actorId, expectedWorldId, (token) => this._request(
      'POST',
      `/api/actors/${encodeURIComponent(actorId)}/commands`,
      {
        body: { action: 'inventory_move', from, fromIndex, to, toIndex },
        signal,
        token,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      },
    ), signal)
    if (!response.inventory || typeof response.inventory !== 'object') {
      throw new Error('The Adventure game API returned an invalid inventory response.')
    }
    return {
      result: response.result && typeof response.result === 'object'
        ? response.result
        : { moved: false },
      inventory: response.inventory,
    }
  }

  async releaseController({ actorId, signal } = {}) {
    const session = await this._session()
    const key = controllerKey(session.worldId, actorId)
    const cached = this._grants.get(key)
    if (!cached) return
    this._grants.delete(key)
    try {
      await this._request('POST', '/api/controllers/release', {
        body: {},
        signal,
        token: cached.token,
      })
    } catch (error) {
      // The server may already be gone; releasing is best-effort.
    }
  }
}

/**
 * Bind a service adapter to one actor. Tools, the watcher and fixed actions then
 * issue the same operations without repeating actor/world arguments.
 */
export function bindAdventureService(service, binding) {
  if (!service || typeof service.getState !== 'function') {
    throw new TypeError('bindAdventureService requires an AdventureHttpService')
  }
  if (!binding || typeof binding.actorId !== 'string' || typeof binding.worldId !== 'string') {
    throw new TypeError('bindAdventureService requires an actorId and worldId')
  }
  return {
    getState: (options = {}) => service.getState({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    move: (options = {}) => service.move({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    say: (options = {}) => service.say({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    interact: (options = {}) => service.interact({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    inventory: (options = {}) => service.inventory({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    inventoryMove: (options = {}) => service.inventoryMove({
      ...options,
      actorId: binding.actorId,
      expectedWorldId: binding.worldId,
    }),
    observe: (options = {}) => service.observe({
      ...options,
      actorId: binding.actorId,
    }),
  }
}
