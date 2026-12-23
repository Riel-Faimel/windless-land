import { readFile } from 'node:fs/promises'
import { packWire, unpackWire, WIRE_CONTENT_TYPE } from './wire.js'

const DEFAULT_TIMEOUT_MS = 8000
const SUPPORTED_API_VERSIONS = new Set([6])
const REQUIRED_API_VERSION = 6

const ACCOUNT_ERROR_GUIDANCE = {
  INVALID_JOIN_CODE: 'Check the current join code in the game\'s world manager. A join code is only for first-time registration; an existing account signs in with adventure_login without joinCode.',
  ACCOUNT_EXISTS: 'That nickname already has an account in this world. Call adventure_login without joinCode to sign in with its password.',
  INVALID_CREDENTIALS: 'Check the account nickname and password. Accounts are per world; call adventure_login without joinCode for an existing account.',
  INVALID_RESUME_TOKEN: 'The resume credential is no longer valid (it may have been revoked by logout or replaced by a password login). Call adventure_login with the nickname and password.',
  ACCOUNT_OFFLINE: 'The account character is offline. Call adventure_login to sign in again; the plugin heartbeat normally restores it automatically.',
  ACCOUNT_REQUIRED: 'This operation needs an active account controller. Call adventure_login to sign in or register.',
  UNAUTHORIZED: 'The controller token is no longer valid (for example after a game restart or another conversation took control). Call adventure_login to sign in again and retake control.',
  ACTOR_NOT_FOUND: 'The bound character is not present in this world. Call adventure_login to sign in or register; the plugin never creates a new character automatically.',
}

function accountGuidance(code) {
  return ACCOUNT_ERROR_GUIDANCE[code] || ''
}

function controllerKey(owner, worldId, actorId) {
  return `${owner || ''}\u0000${worldId}\u0000${actorId}`
}

function sameServerInstance(grant, session) {
  if (!grant || grant.sessionToken !== session.token) return false
  if (grant.serverStartedAt !== null && grant.serverStartedAt !== undefined
    && session.startedAt !== undefined && session.startedAt !== null
    && grant.serverStartedAt !== session.startedAt) {
    return false
  }
  return true
}

function controllerStaleError() {
  const error = new Error(
    'The Adventure game restarted after this controller was issued, so the old controller token is no longer valid. '
    + 'Call adventure_login to sign in again (a saved account credential may also auto-resume in this conversation).',
  )
  error.code = 'CONTROLLER_STALE'
  error.status = 401
  return error
}

/**
 * Adapter for the loopback HTTP API exposed by the running Python game (API v6).
 *
 * World reads and watcher observations use the host token from the session
 * file. Actor operations need a controller token obtained from an account
 * register/login/resume response. Controller grants are kept per owning
 * DSH agent and never fall back to host-token `/api/controllers` claims: an
 * account character can only be entered through its account.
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
    /** @type {Map<string, object>} */
    this._grants = new Map()
    this._lastSessionInfo = null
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
      throw new Error(`The Adventure game reports an unsupported API version (${info.apiVersion}); this plugin requires API v${REQUIRED_API_VERSION}.`)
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
        const info = this._parseSession(text, file)
        this._lastSessionInfo = {
          file,
          apiVersion: info.apiVersion,
          worldId: info.worldId,
          worldName: info.worldName,
          startedAt: Number.isFinite(info.startedAt) ? info.startedAt : null,
          presenceGraceSeconds: Number.isFinite(info.presenceGraceSeconds)
            ? info.presenceGraceSeconds
            : null,
        }
        return info
      } catch (error) {
        lastError = error
      }
    }
    if (lastError && lastError.code !== 'ENOENT') throw lastError
    throw new Error(`No running Adventure game found (missing session file ${this.sessionFile}). Open the world manager with "python -m adventure" and start a world, then try again.`)
  }

  /** Non-secret session facts, refreshed whenever the session file is read. */
  async sessionInfo() {
    const info = await this._session()
    return {
      apiVersion: info.apiVersion,
      worldId: info.worldId,
      worldName: info.worldName,
      startedAt: Number.isFinite(info.startedAt) ? info.startedAt : null,
      presenceGraceSeconds: Number.isFinite(info.presenceGraceSeconds)
        ? info.presenceGraceSeconds
        : null,
    }
  }

  get lastSessionInfo() {
    return this._lastSessionInfo
  }

  async _request(method, path, {
    body,
    signal,
    timeoutMs = this.timeoutMs,
    token,
    expectedWorldId,
    anonymous = false,
  } = {}) {
    const session = await this._session()
    const timeout = AbortSignal.timeout(Math.max(1000, timeoutMs))
    const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout
    const headers = {
      Accept: WIRE_CONTENT_TYPE,
    }
    if (!anonymous) headers.Authorization = `Bearer ${token || session.token}`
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

  _decorateError(error) {
    if (!error || typeof error !== 'object') return error
    const guidance = accountGuidance(error.code)
    if (guidance && typeof error.message === 'string' && !error.message.includes(guidance)) {
      error.message = `${error.message} ${guidance}`.trim()
    }
    if (error.code === 'WORLD_MISMATCH' && typeof error.message === 'string') {
      error.message = error.message.replace(
        /Call adventure_join to bind the currently running world\./g,
        'Use adventure_login to sign in or register in the currently running world. Account characters are never created automatically.',
      )
      if (error.message.includes('adventure_join')) {
        error.message = error.message.replace(/adventure_join/g, 'adventure_login')
      }
    }
    return error
  }

  // -------------------------------------------------------------- controller grants

  /** @internal */
  _rememberAccountGrant(owner, session, outcome) {
    const ownerKey = owner || ''
    const worldId = outcome.worldId
    const actorId = outcome.actor.actorId
    for (const [key, grant] of [...this._grants]) {
      if (grant.owner === ownerKey
        || (grant.worldId === worldId && grant.actorId === actorId)) {
        this._grants.delete(key)
      }
    }
    this._grants.set(controllerKey(ownerKey, worldId, actorId), {
      owner: ownerKey,
      worldId,
      actorId,
      token: outcome.token,
      controllerId: outcome.controllerId,
      actorName: typeof outcome.actor.name === 'string' ? outcome.actor.name : '',
      resumeRevision: outcome.resumeRevision,
      sessionToken: session.token,
      serverStartedAt: Number.isFinite(session.startedAt) ? session.startedAt : null,
    })
  }

  _normalizeAccountOutcome(response, session) {
    if (!response || response.ok !== true) {
      throw new Error('The Adventure game returned an invalid account response.')
    }
    if (response.apiVersion !== REQUIRED_API_VERSION) {
      throw new Error(`The Adventure game returned an unexpected account API version (${response.apiVersion}).`)
    }
    const actor = response.actor
    if (!actor || typeof actor !== 'object' || typeof actor.actorId !== 'string' || actor.actorId === '') {
      throw new Error('The Adventure game returned an invalid account actor.')
    }
    if (typeof response.token !== 'string' || response.token === ''
      || typeof response.controllerId !== 'string' || response.controllerId === ''
      || typeof response.resumeToken !== 'string' || response.resumeToken === ''
      || !Number.isInteger(response.resumeRevision) || response.resumeRevision < 0) {
      throw new Error('The Adventure game returned an invalid account credential response.')
    }
    const worldId = typeof response.worldId === 'string' && response.worldId !== ''
      ? response.worldId
      : session.worldId
    return {
      apiVersion: response.apiVersion,
      token: response.token,
      controllerId: response.controllerId,
      resumeToken: response.resumeToken,
      resumeRevision: response.resumeRevision,
      actor,
      created: Boolean(response.created),
      reclaimed: Boolean(response.reclaimed),
      worldId,
      worldName: typeof response.worldName === 'string' && response.worldName !== ''
        ? response.worldName
        : session.worldName,
      generator: response.generator,
      seed: response.seed,
      revision: response.revision,
    }
  }

  async _accountRequest(path, body, {
    owner = '',
    signal,
    expectedWorldId,
  } = {}) {
    let response
    try {
      response = await this._request('POST', path, {
        body,
        signal,
        anonymous: true,
        ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
          ? { expectedWorldId }
          : {}),
      })
    } catch (error) {
      throw this._decorateError(error)
    }
    const session = await this._session()
    const outcome = this._normalizeAccountOutcome(response, session)
    this._rememberAccountGrant(owner, session, outcome)
    return outcome
  }

  /** Register the account and its sole AI character in this world. */
  async registerAccount({
    joinCode,
    name,
    password,
    kind = 'ai',
    owner = '',
    signal,
    expectedWorldId,
  } = {}) {
    return this._accountRequest('/api/accounts/register', {
      joinCode,
      name,
      password,
      kind,
    }, { owner, signal, expectedWorldId })
  }

  /** Password login: the server rotates and returns the new resume token. */
  async loginAccount({ name, password, owner = '', signal, expectedWorldId } = {}) {
    return this._accountRequest('/api/accounts/login', { name, password }, {
      owner,
      signal,
      expectedWorldId,
    })
  }

  /** Resume with the saved token. The server keeps the token and replaces the controller. */
  async resumeAccount({ resumeToken, owner = '', signal, expectedWorldId } = {}) {
    return this._accountRequest('/api/accounts/resume', { resumeToken }, {
      owner,
      signal,
      expectedWorldId,
    })
  }

  _findOwnGrant(owner, actorId, worldId = null) {
    const ownerKey = owner || ''
    for (const grant of this._grants.values()) {
      if (actorId && grant.actorId !== actorId) continue
      if (worldId && grant.worldId !== worldId) continue
      if (grant.owner === ownerKey) return grant
    }
    return null
  }

  _requireGrant(owner, actorId, worldId = null) {
    const grant = this._findOwnGrant(owner, actorId, worldId)
    if (!grant) {
      const error = new Error('No active Adventure account controller is available for this operation. '
        + 'Call adventure_login with the account nickname and password to sign in or register.')
      error.code = 'ACCOUNT_REQUIRED'
      error.status = 403
      throw this._decorateError(error)
    }
    return grant
  }

  /**
   * Public view of this service's controller grants. Used by the plugin to
   * decide one-conversation ownership and to detect server restarts.
   */
  getControllerGrant(owner, actorId = null) {
    const grant = this._findOwnGrant(owner, actorId)
    if (!grant) return null
    return { ...grant }
  }

  controllerOwnersFor(worldId, actorId) {
    const owners = []
    for (const grant of this._grants.values()) {
      if (grant.worldId === worldId && grant.actorId === actorId) owners.push(grant.owner || '')
    }
    return owners
  }

  forgetControllerGrant(owner) {
    const ownerKey = owner || ''
    for (const [key, grant] of [...this._grants]) {
      if (grant.owner === ownerKey) this._grants.delete(key)
    }
  }

  forgetControllerGrantsForActor(worldId, actorId) {
    for (const [key, grant] of [...this._grants]) {
      if (grant.worldId === worldId && grant.actorId === actorId) this._grants.delete(key)
    }
  }

  /**
   * Whether this owner's controller was issued by the currently running game
   * instance (same session file and server start). A false result can mean a
   * game restart, a different world, or no grant.
   */
  async controllerIsCurrent({ owner = '', actorId, expectedWorldId } = {}) {
    const grant = this.getControllerGrant(owner, actorId)
    if (!grant) return false
    const session = await this._session()
    if (expectedWorldId && session.worldId !== expectedWorldId) return false
    if (grant.worldId !== session.worldId) return false
    return sameServerInstance(grant, session)
  }

  /**
   * Whether the game server changed behind this owner's existing controller
   * (same world, new server start/host session). This is deliberately false
   * when the running world is different: a world switch is not an automatic
   * resume situation.
   */
  async controllerServerChanged({ owner = '', actorId } = {}) {
    const grant = this.getControllerGrant(owner, actorId)
    if (!grant) return false
    const session = await this._session()
    if (grant.worldId !== session.worldId) return false
    return !sameServerInstance(grant, session)
  }

  _expectedWorldError(session, expectedWorldId) {
    if (typeof expectedWorldId !== 'string' || expectedWorldId === '') return null
    if (session.worldId === expectedWorldId) return null
    const failure = new Error(
      `The running world is ${session.worldName || session.worldId} (${session.worldId}), `
      + `but this conversation's Adventure account/binding belongs to world ${expectedWorldId}. `
      + 'Use adventure_login to sign in or register in the current world; the plugin never creates a character automatically.',
    )
    failure.code = 'WORLD_MISMATCH'
    failure.currentWorldId = session.worldId
    failure.currentWorldName = session.worldName
    return failure
  }

  async _sendHeartbeat(grant, session, signal) {
    let response
    try {
      response = await this._request('POST', '/api/accounts/heartbeat', {
        body: {},
        signal,
        token: grant.token,
        ...(grant.worldId ? { expectedWorldId: grant.worldId } : {}),
      })
    } catch (error) {
      throw this._decorateError(error)
    }
    if (!response || response.ok !== true || response.heartbeat !== true) {
      throw new Error('The Adventure game returned an invalid account heartbeat response.')
    }
    if (Number.isInteger(response.resumeRevision)) {
      grant.resumeRevision = response.resumeRevision
    }
    return response
  }

  async heartbeatAccount({
    owner = '',
    actorId,
    expectedWorldId,
    signal,
  } = {}) {
    const grant = this._requireGrant(owner, actorId)
    const session = await this._session()
    const mismatch = this._expectedWorldError(session, expectedWorldId)
    if (mismatch) throw mismatch
    if (grant.worldId !== session.worldId || !sameServerInstance(grant, session)) {
      throw controllerStaleError()
    }
    const response = await this._sendHeartbeat(grant, session, signal)
    return {
      heartbeat: true,
      actorId: response.actorId || grant.actorId,
      actor: response.actor,
      restored: Boolean(response.restored),
      generated: Number.isInteger(response.generated) ? response.generated : 0,
      resumeRevision: response.resumeRevision,
      revision: response.revision,
    }
  }

  /**
   * Explicit logout: hide the character now, revoke its controller and resume
   * token. When this conversation does not own the controller, another local
   * conversation's controller for the same actor is used.
   */
  async logoutAccount({ owner = '', actorId, expectedWorldId, signal } = {}) {
    const session = await this._session()
    const mismatch = this._expectedWorldError(session, expectedWorldId)
    if (mismatch) throw mismatch
    let grant = null
    for (const candidate of this._grants.values()) {
      if (actorId && candidate.actorId !== actorId) continue
      if (candidate.worldId !== session.worldId) continue
      if (!sameServerInstance(candidate, session)) continue
      if ((candidate.owner || '') === (owner || '')) {
        grant = candidate
        break
      }
      if (!grant) grant = candidate
    }
    if (!grant) {
      const error = new Error('No active Adventure account controller is available to log out. '
        + 'Call adventure_login to sign in first, or the saved credential is already gone.')
      error.code = 'ACCOUNT_REQUIRED'
      error.status = 403
      throw this._decorateError(error)
    }
    let response
    try {
      response = await this._request('POST', '/api/accounts/logout', {
        body: {},
        signal,
        token: grant.token,
        ...(grant.worldId ? { expectedWorldId: grant.worldId } : {}),
      })
    } catch (error) {
      throw this._decorateError(error)
    }
    if (!response || response.ok !== true || response.loggedOut !== true) {
      throw new Error('The Adventure game returned an invalid account logout response.')
    }
    this.forgetControllerGrantsForActor(session.worldId, grant.actorId)
    return {
      loggedOut: true,
      actorId: response.actorId || grant.actorId,
      resumeRevision: response.resumeRevision,
      worldId: session.worldId,
    }
  }

  async worldInfo({ signal } = {}) {
    const response = await this._request('GET', '/api/world', { signal })
    if (!response || !response.world || typeof response.world !== 'object') {
      throw new Error('The Adventure game API returned an invalid world response.')
    }
    return response.world
  }

  async _withController(actorId, expectedWorldId, controllerOwner, action, signal) {
    let heartbeatTried = false
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const grant = this._requireGrant(controllerOwner, actorId)
      const session = await this._session()
      const mismatch = this._expectedWorldError(session, expectedWorldId)
      if (mismatch) throw mismatch
      if (grant.worldId !== session.worldId || !sameServerInstance(grant, session)) {
        throw controllerStaleError()
      }
      try {
        return await action(grant.token)
      } catch (error) {
        if (error?.status === 409 && error.code === 'ACCOUNT_OFFLINE' && !heartbeatTried) {
          heartbeatTried = true
          await this._sendHeartbeat(grant, session, signal)
          continue
        }
        throw this._decorateError(error)
      }
    }
    throw new Error('The Adventure controller could not complete the request after restoring presence.')
  }

  async getState({
    actorId,
    controllerOwner = '',
    width = 21,
    height = 11,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(actorId, expectedWorldId, controllerOwner, async (token) => {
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

  async move({
    actorId,
    controllerOwner = '',
    dx,
    dy,
    steps,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(actorId, expectedWorldId, controllerOwner, (token) => {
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
    const state = await this.getState({ actorId, controllerOwner, expectedWorldId, signal })
    return {
      result: response.result && typeof response.result === 'object'
        ? response.result
        : { moved: 0, blockedBy: null, generated: 0 },
      state,
    }
  }

  async say({ actorId, controllerOwner = '', text, signal, expectedWorldId } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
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
      ),
      signal,
    )
    return { text: typeof response.text === 'string' ? response.text : text }
  }

  async interact({ actorId, controllerOwner = '', signal, expectedWorldId } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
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
      ),
      signal,
    )
    const result = response.result && typeof response.result === 'object'
      ? response.result
      : { collected: null }
    const inventory = response.inventory && typeof response.inventory === 'object'
      ? response.inventory
      : undefined
    const state = await this.getState({ actorId, controllerOwner, expectedWorldId, signal })
    return { result, inventory: inventory ?? state.inventory, state }
  }

  async useItem({
    actorId,
    controllerOwner = '',
    hand,
    slotIndex,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
        'POST',
        `/api/actors/${encodeURIComponent(actorId)}/commands`,
        {
          body: { action: 'use_item', hand, slot: slotIndex },
          signal,
          token,
          ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
            ? { expectedWorldId }
            : {}),
        },
      ),
      signal,
    )
    const result = response.result && typeof response.result === 'object'
      ? response.result
      : { used: false }
    const inventory = response.inventory && typeof response.inventory === 'object'
      ? response.inventory
      : undefined
    const state = await this.getState({ actorId, controllerOwner, expectedWorldId, signal })
    return { result, inventory: inventory ?? state.inventory, state }
  }

  async rest({ actorId, controllerOwner = '', resting, signal, expectedWorldId } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
        'POST',
        `/api/actors/${encodeURIComponent(actorId)}/commands`,
        {
          body: { action: 'rest', resting },
          signal,
          token,
          ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
            ? { expectedWorldId }
            : {}),
        },
      ),
      signal,
    )
    const result = response.result && typeof response.result === 'object'
      ? response.result
      : { resting: false }
    const state = await this.getState({ actorId, controllerOwner, expectedWorldId, signal })
    return { result, state }
  }

  async sleep({ actorId, controllerOwner = '', sleeping, signal, expectedWorldId } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
        'POST',
        `/api/actors/${encodeURIComponent(actorId)}/commands`,
        {
          body: { action: 'sleep', sleeping },
          signal,
          token,
          ...(typeof expectedWorldId === 'string' && expectedWorldId !== ''
            ? { expectedWorldId }
            : {}),
        },
      ),
      signal,
    )
    const result = response.result && typeof response.result === 'object'
      ? response.result
      : { sleeping: false }
    const state = await this.getState({ actorId, controllerOwner, expectedWorldId, signal })
    return { result, state }
  }

  async inventory({ actorId, controllerOwner = '', signal, expectedWorldId } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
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
      ),
      signal,
    )
    if (!response.inventory || typeof response.inventory !== 'object') {
      throw new Error('The Adventure game API returned an invalid inventory response.')
    }
    return { inventory: response.inventory }
  }

  async inventoryMove({
    actorId,
    controllerOwner = '',
    from,
    fromIndex,
    to,
    toIndex,
    signal,
    expectedWorldId,
  } = {}) {
    const response = await this._withController(
      actorId, expectedWorldId, controllerOwner,
      (token) => this._request(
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
      ),
      signal,
    )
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
}

/**
 * Bind a service adapter to one actor and one owning DSH agent. Tools, the
 * watcher and fixed actions then issue the same operations without repeating
 * actor/world arguments. Every controller operation is scoped to
 * controllerOwner so one conversation's grant is not silently reused by
 * another conversation after a takeover.
 */
export function bindAdventureService(service, binding, { controllerOwner = '' } = {}) {
  if (!service || typeof service.getState !== 'function') {
    throw new TypeError('bindAdventureService requires an AdventureHttpService')
  }
  if (!binding || typeof binding.actorId !== 'string' || typeof binding.worldId !== 'string') {
    throw new TypeError('bindAdventureService requires an actorId and worldId')
  }
  const actorId = binding.actorId
  const expectedWorldId = binding.worldId
  return {
    getState: (options = {}) => service.getState({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    move: (options = {}) => service.move({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    say: (options = {}) => service.say({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    interact: (options = {}) => service.interact({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    useItem: (options = {}) => service.useItem({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    rest: (options = {}) => service.rest({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    sleep: (options = {}) => service.sleep({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    inventory: (options = {}) => service.inventory({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    inventoryMove: (options = {}) => service.inventoryMove({
      ...options,
      actorId,
      expectedWorldId,
      controllerOwner,
    }),
    observe: (options = {}) => service.observe({
      ...options,
      actorId,
    }),
    heartbeat: (options = {}) => service.heartbeatAccount({
      ...options,
      actorId,
      expectedWorldId,
      owner: controllerOwner,
    }),
  }
}
