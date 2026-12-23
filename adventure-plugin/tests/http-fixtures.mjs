import http from 'node:http'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { packWire, unpackWire, WIRE_CONTENT_TYPE } from '../lib/wire.js'

export const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')
export const HOST_TOKEN = 'host-token'
export const CONTROLLER_TOKEN = 'controller-token'
export const WORLD_ID = 'world-3'
export const JOIN_CODE = 'join-code'
export const STARTED_AT = 1000

export function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

export function sampleState(self = actor('ai-1', 'ai', 'DeepSeek', 1, 0), inventory = null) {
  const human = actor('human-1', 'human', 'Human', 0, 0)
  const actors = [human, self]
  return {
    worldId: WORLD_ID,
    worldName: 'mock world',
    seed: 'mock-seed',
    revision: 3,
    generatedChunks: 2,
    selfActorId: self.actorId,
    self,
    actors,
    ...(inventory ? { inventory } : {}),
    radius: 2,
    area: {
      x0: self.x - 2,
      y0: self.y - 2,
      width: 5,
      height: 5,
      tiles: Array.from({ length: 5 }, () => Array(5).fill(0)),
      walkable: Array.from({ length: 5 }, () => Array(5).fill(true)),
    },
    view: {
      x0: self.x - 10,
      y0: self.y - 5,
      width: 21,
      height: 11,
      tiles: Array.from({ length: 11 }, () => Array(21).fill(0)),
      walkable: Array.from({ length: 11 }, () => Array(21).fill(true)),
    },
  }
}

/**
 * Minimal binary MessagePack HTTP server: request bodies must be msgpack with
 * application/x-msgpack; every response (including mock errors) is packed.
 */
export function startServer(handler) {
  return new Promise((resolve, reject) => {
    const requests = []
    const replies = []
    const send = (res, status, body) => {
      const bytes = packWire(body)
      replies.push({ status, body, bytes, contentType: WIRE_CONTENT_TYPE })
      res.writeHead(status, { 'Content-Type': WIRE_CONTENT_TYPE })
      res.end(Buffer.from(bytes))
    }
    const server = http.createServer(async (req, res) => {
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      const rawBody = Buffer.concat(chunks)
      let body = null
      if (rawBody.length > 0) {
        if (req.headers['content-type'] !== WIRE_CONTENT_TYPE) {
          send(res, 415, { ok: false, error: { code: 'UNSUPPORTED_MEDIA_TYPE', message: 'expected application/x-msgpack' } })
          return
        }
        try {
          body = unpackWire(new Uint8Array(rawBody))
        } catch (error) {
          send(res, 400, { ok: false, error: { code: 'INVALID_MSGPACK', message: 'invalid MessagePack' } })
          return
        }
      }
      const record = {
        method: req.method,
        url: req.url,
        authorization: req.headers.authorization,
        worldHeader: req.headers['x-adventure-world'],
        accept: req.headers.accept,
        contentType: req.headers['content-type'],
        rawBody,
        body,
      }
      requests.push(record)
      let reply
      try {
        reply = await handler(record)
      } catch (error) {
        send(res, 500, { ok: false, error: { code: 'MOCK_ERROR', message: error.message } })
        return
      }
      send(res, reply.status ?? 200, reply.body)
    })
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      resolve({
        server,
        requests,
        replies,
        port: server.address().port,
        close: () => new Promise((done) => {
          server.closeAllConnections?.()
          server.close(() => done())
        }),
      })
    })
  })
}

export async function makeCase() {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'case-'))
  return { dir, cleanup: () => rm(dir, { recursive: true, force: true }) }
}

export async function writeSession(sessionFile, {
  port,
  apiVersion = 6,
  startedAt = STARTED_AT,
  token = HOST_TOKEN,
  worldId = WORLD_ID,
  worldName = 'mock world',
} = {}) {
  await writeFile(sessionFile, JSON.stringify({
    app: 'yam-adventure',
    apiVersion,
    host: '127.0.0.1',
    port,
    token,
    pid: 4242,
    startedAt,
    worldId,
    worldName,
    generator: 'mock-gen',
    seed: 'mock-seed',
    joinCode: JOIN_CODE,
    presenceGraceSeconds: 30,
  }), 'utf8')
}

export function canonicalInventory(source = {}) {
  const copy = (slots, size) => (Array.isArray(slots)
    ? Array.from({ length: size }, (_, index) => (slots[index] ? { ...slots[index] } : null))
    : Array.from({ length: size }, () => null))
  return {
    right_hand: copy(source.right_hand, 3),
    left_hand: copy(source.left_hand, 3),
    backpack: copy(source.backpack, 27),
  }
}

function addMockItem(inventory, item, count = 1) {
  const next = canonicalInventory(inventory)
  for (const key of ['right_hand', 'left_hand', 'backpack']) {
    const index = next[key].findIndex((stack) => stack === null)
    if (index !== -1) {
      next[key][index] = { item, count }
      return next
    }
  }
  return next
}

function moveMockStack(inventory, { from, fromIndex, to, toIndex }) {
  const next = canonicalInventory(inventory)
  const source = next[from]?.[fromIndex]
  if (!source) return { moved: false, inventory: next }
  const target = next[to]?.[toIndex]
  if (!target) {
    next[to][toIndex] = source
    next[from][fromIndex] = null
    return { moved: true, inventory: next }
  }
  if (target.item === source.item) {
    target.count += source.count
    next[from][fromIndex] = null
    return { moved: true, inventory: next }
  }
  next[to][toIndex] = source
  next[from][fromIndex] = target
  return { moved: true, inventory: next }
}

/**
 * In-memory API v6 world with per-world accounts, a single AI character per
 * account, rotating resume tokens, controllers and presence expiry. Account
 * characters are never available through host-token `/api/controllers`.
 */
export function makeStatefulHandler({ presenceGraceMs = 30_000, resumeHook = null } = {}) {
  const state = {
    worldId: WORLD_ID,
    joinCode: JOIN_CODE,
    inventory: canonicalInventory(),
    body: {
      needs: { hydration: 80, nutrition: 75, bodyTemperatureC: 36.5, energy: 70, morale: 85 },
      conditions: [],
      symptoms: [],
    },
    resting: false,
    sleeping: false,
    sleepElapsed: 0,
    sleepCanWake: false,
    campfires: [],
    accounts: new Map(),
    actorSeq: 0,
    controllerSeq: 0,
    resumeSeq: 0,
    self: actor('ai-1', 'ai', 'DeepSeek', 1, 0),
    joinCodeAttempts: 0,
    heartbeatRequests: 0,
    resumeRequests: 0,
    controllerClaimRequests: 0,
  }

  function issueController(account) {
    state.controllerSeq += 1
    const reclaimed = Boolean(account.controllerToken)
    const token = state.controllerSeq === 1
      ? CONTROLLER_TOKEN
      : `controller-token-${state.controllerSeq}`
    account.controllerToken = token
    account.controllerId = `ctrl-${state.controllerSeq}`
    account.reclaimedLast = reclaimed
    return token
  }

  function accountResponse(account, { created = false } = {}) {
    return {
      ok: true,
      apiVersion: 6,
      token: account.controllerToken,
      controllerId: account.controllerId,
      resumeToken: account.resumeToken,
      resumeRevision: account.resumeRevision,
      actor: account.actor,
      created,
      reclaimed: Boolean(account.reclaimedLast),
      worldId: WORLD_ID,
      worldName: 'mock world',
      generator: 'mock-gen',
      seed: 'mock-seed',
      revision: 3,
    }
  }

  function accountForToken(authorization) {
    if (typeof authorization !== 'string' || !authorization.startsWith('Bearer ')) return null
    const token = authorization.slice('Bearer '.length)
    for (const account of state.accounts.values()) {
      if (account.controllerToken && account.controllerToken === token) return account
    }
    return null
  }

  function accountForName(name) {
    return typeof name === 'string' ? state.accounts.get(name.trim().toLowerCase()) : undefined
  }

  function expirePresence() {
    if (!Number.isFinite(presenceGraceMs) || presenceGraceMs < 0) return
    const now = Date.now()
    for (const account of state.accounts.values()) {
      if (!account.online) continue
      if (account.lastSeen !== null && now - account.lastSeen >= presenceGraceMs) {
        account.online = false
        account.lastSeen = null
      }
    }
  }

  function touchPresence(account) {
    if (!account.online) return
    account.lastSeen = Date.now()
  }

  function visibleActors() {
    const actors = [actor('human-1', 'human', 'Human', 0, 0)]
    for (const account of state.accounts.values()) {
      if (account.online) actors.push(account.actor)
    }
    return actors
  }

  function stateFor(account) {
    const next = sampleState(account.actor, state.inventory)
    next.actors = visibleActors()
    next.body = state.body
    next.resting = state.resting
    next.sleeping = state.sleeping
    next.sleepElapsed = state.sleeping ? state.sleepElapsed : 0
    next.sleepCanWake = state.sleeping ? state.sleepCanWake : false
    next.sleepQuality = state.sleeping ? 0.72 : null
    next.campfires = state.campfires
    return next
  }

  function setSelf(account) {
    state.self = account.actor
  }

  function error(status, code, message) {
    return { status, body: { ok: false, error: { code, message } } }
  }

  const handler = async (request) => {
    expirePresence()
    const parsed = new URL(request.url, 'http://127.0.0.1')
    const path = parsed.pathname
    const body = request.body || {}
    const isHost = request.authorization === `Bearer ${HOST_TOKEN}`

    if (path === '/api/accounts/register' && request.method === 'POST') {
      const allowed = ['joinCode', 'name', 'password', 'kind']
      if (!allowed.every((key) => key in body)) {
        return error(400, 'INVALID_REQUEST', `account fields missing: ${allowed.filter((key) => !(key in body)).join(', ')}`)
      }
      state.joinCodeAttempts += 1
      if (body.joinCode !== state.joinCode) {
        return error(403, 'INVALID_JOIN_CODE', 'The join code is invalid for this server.')
      }
      if (typeof body.name !== 'string' || body.name.trim() === ''
        || typeof body.password !== 'string' || body.password.length < 4) {
        return error(400, 'INVALID_REQUEST', 'name and password are required.')
      }
      if (accountForName(body.name)) {
        return error(409, 'ACCOUNT_EXISTS', `Account '${body.name.trim()}' already exists.`)
      }
      state.actorSeq += 1
      const account = {
        name: body.name.trim(),
        password: body.password,
        actor: actor(`ai-${state.actorSeq}`, 'ai', body.name.trim(), 1, 0),
        resumeToken: null,
        resumeRevision: 1,
        controllerToken: null,
        controllerId: null,
        online: false,
        lastSeen: null,
        kind: body.kind || 'ai',
      }
      state.resumeSeq += 1
      account.resumeToken = `resume-${state.resumeSeq}`
      issueController(account)
      account.online = true
      account.lastSeen = Date.now()
      state.accounts.set(account.name.toLowerCase(), account)
      setSelf(account)
      return { status: 201, body: accountResponse(account, { created: true }) }
    }

    if (path === '/api/accounts/login' && request.method === 'POST') {
      const account = accountForName(body.name)
      if (!account || body.password !== account.password) {
        return error(401, 'INVALID_CREDENTIALS', 'Invalid account name or password.')
      }
      state.resumeSeq += 1
      account.resumeToken = `resume-${state.resumeSeq}`
      account.resumeRevision += 1
      issueController(account)
      account.online = true
      account.lastSeen = Date.now()
      setSelf(account)
      return { body: accountResponse(account) }
    }

    if (path === '/api/accounts/resume' && request.method === 'POST') {
      state.resumeRequests += 1
      let account = null
      for (const candidate of state.accounts.values()) {
        if (candidate.resumeToken && candidate.resumeToken === body.resumeToken) account = candidate
      }
      if (!account) {
        return error(401, 'INVALID_RESUME_TOKEN', 'Resume token is invalid or has been revoked.')
      }
      issueController(account)
      if (typeof resumeHook === 'function') await resumeHook(state, account)
      account.online = true
      account.lastSeen = Date.now()
      setSelf(account)
      return { body: accountResponse(account) }
    }

    if (path === '/api/accounts/heartbeat' && request.method === 'POST') {
      state.heartbeatRequests += 1
      if (isHost) return error(403, 'FORBIDDEN', 'This route requires a controller token.')
      const account = accountForToken(request.authorization)
      if (!account) return error(401, 'UNAUTHORIZED', 'Missing or invalid token.')
      const restored = !account.online
      account.online = true
      account.lastSeen = Date.now()
      return {
        body: {
          ok: true,
          heartbeat: true,
          actorId: account.actor.actorId,
          actor: account.actor,
          restored,
          generated: 0,
          resumeRevision: account.resumeRevision,
          revision: 3,
        },
      }
    }

    if (path === '/api/accounts/logout' && request.method === 'POST') {
      if (isHost) return error(403, 'FORBIDDEN', 'This route requires a controller token.')
      const account = accountForToken(request.authorization)
      if (!account) return error(401, 'UNAUTHORIZED', 'Missing or invalid token.')
      account.online = false
      account.lastSeen = null
      account.controllerToken = null
      account.controllerId = null
      account.resumeToken = null
      account.resumeRevision += 1
      return {
        body: {
          ok: true,
          loggedOut: true,
          actorId: account.actor.actorId,
          resumeRevision: account.resumeRevision,
        },
      }
    }

    if (path === '/api/controllers') {
      state.controllerClaimRequests += 1
      return error(403, 'ACCOUNT_REQUIRED', 'Account actors must use account login.')
    }

    if (path === '/api/world' && request.method === 'GET') {
      if (!isHost) return error(401, 'UNAUTHORIZED', 'bad host token')
      return {
        body: {
          ok: true,
          world: {
            worldId: WORLD_ID,
            worldName: 'mock world',
            actors: visibleActors(),
          },
        },
      }
    }

    if (path === '/api/world/view' && request.method === 'GET') {
      if (isHost) return error(403, 'FORBIDDEN', 'This route requires a controller token.')
      const account = accountForToken(request.authorization)
      if (!account) return error(401, 'UNAUTHORIZED', 'Missing or invalid token.')
      if (request.worldHeader && request.worldHeader !== WORLD_ID) {
        return error(409, 'WORLD_MISMATCH', 'wrong world')
      }
      if (!account.online) {
        return error(409, 'ACCOUNT_OFFLINE', 'Account actor is offline; login, resume, or heartbeat first.')
      }
      const center = parsed.searchParams.get('center')
      if (center !== account.actor.actorId) {
        return error(403, 'FORBIDDEN', 'A controller may view only its own actor.')
      }
      touchPresence(account)
      return { body: { ok: true, state: stateFor(account) } }
    }

    if (path === '/api/world/observe' && request.method === 'GET') {
      const waitMs = Number(parsed.searchParams.get('waitMs') || 0)
      if (Number.isFinite(waitMs) && waitMs > 0) {
        // Mimic the server's long poll (shortened) so the watcher does not spin.
        await new Promise((resolve) => setTimeout(resolve, Math.min(waitMs, 50)))
      }
      const center = parsed.searchParams.get('center')
      const account = Array.from(state.accounts.values()).find((candidate) => candidate.actor.actorId === center)
      if (!account || !account.online) {
        return {
          body: {
            ok: true,
            changed: true,
            observation: {
              worldId: WORLD_ID,
              worldName: 'mock world',
              seed: 'mock-seed',
              revision: 3,
              generatedChunks: 2,
              selfActorId: null,
              self: null,
              actors: visibleActors(),
              chat: [],
              inventory: null,
              entities: [],
              creatures: [],
              radius: 2,
              area: null,
            },
          },
        }
      }
      return { body: { ok: true, changed: true, observation: stateFor(account) } }
    }

    if (path.startsWith('/api/actors/') && path.endsWith('/commands') && request.method === 'POST') {
      if (isHost) return error(403, 'FORBIDDEN', 'This route requires a controller token.')
      const account = accountForToken(request.authorization)
      if (!account) return error(401, 'UNAUTHORIZED', 'Missing or invalid token.')
      if (request.worldHeader && request.worldHeader !== WORLD_ID) {
        return error(409, 'WORLD_MISMATCH', 'wrong world')
      }
      if (!account.online) {
        return error(409, 'ACCOUNT_OFFLINE', 'Account actor is offline; login, resume, or heartbeat first.')
      }
      touchPresence(account)
      const updateActor = (patch) => {
        account.actor = { ...account.actor, ...patch }
        if (state.self.actorId === account.actor.actorId) state.self = account.actor
      }
      // Sleep is committed for at least 4.0 game hours: physical actions are
      // refused before the minimum and wake the actor before running after it.
      if (['move', 'interact', 'use_item', 'rest'].includes(body.action) && state.sleeping) {
        if (!state.sleepCanWake) {
          const remaining = Math.max(0, 4.0 - state.sleepElapsed)
          return error(
            409,
            'GAME_ERROR',
            `睡眠至少需要 4.0 游戏小时，还差 ${remaining.toFixed(1)} 游戏小时`,
          )
        }
        state.sleeping = false
        state.sleepElapsed = 0
        state.sleepCanWake = false
      }
      if (body.action === 'move') {
        updateActor({
          x: account.actor.x + body.dx * (body.steps || 1),
          y: account.actor.y + body.dy * (body.steps || 1),
        })
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'move',
            result: { moved: body.steps || 1, blockedBy: null, generated: 0 },
            actor: account.actor,
          },
        }
      }
      if (body.action === 'say') {
        updateActor({ speech: body.text })
        return { body: { ok: true, actorId: account.actor.actorId, action: 'say', text: body.text } }
      }
      if (body.action === 'interact') {
        state.inventory = addMockItem(state.inventory, 'flower_cluster', 1)
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'interact',
            result: {
              collected: {
                item: 'flower_cluster',
                count: 1,
                source: { kind: 'flower', x: account.actor.x, y: account.actor.y },
              },
            },
            revision: 4,
            inventory: state.inventory,
          },
        }
      }
      if (body.action === 'use_item') {
        const container = body.hand === 'left'
          ? 'left_hand'
          : body.hand === 'right' ? 'right_hand' : null
        const slot = body.slot
        if (!container || !Number.isInteger(slot) || slot < 0 || slot > 2) {
          return error(400, 'INVALID_REQUEST', 'use_item.hand or use_item.slot is invalid.')
        }
        const stack = state.inventory[container][slot]
        let result
        if (!stack) {
          result = { used: false, reason: 'empty_slot' }
        } else if (stack.item === 'twig') {
          const containers = ['right_hand', 'left_hand', 'backpack']
          const total = containers.reduce(
            (sum, key) => sum + state.inventory[key].reduce(
              (containerSum, entry) => containerSum + (entry?.item === 'twig' ? entry.count : 0),
              0,
            ),
            0,
          )
          if (total < 3) {
            result = { used: false, item: 'twig', reason: 'not_enough_twigs' }
          } else {
            let remaining = 3
            for (const key of [container, ...containers.filter((name) => name !== container)]) {
              const slots = state.inventory[key]
              for (let index = 0; index < slots.length && remaining > 0; index += 1) {
                const entry = slots[index]
                if (!entry || entry.item !== 'twig') continue
                const taken = Math.min(entry.count, remaining)
                remaining -= taken
                entry.count -= taken
                if (entry.count === 0) slots[index] = null
              }
            }
            result = {
              used: true,
              item: 'twig',
              consumed: 3,
              campfire: {
                id: 'campfire:1',
                x: account.actor.x + 1,
                y: account.actor.y,
                expiresAt: 9999,
              },
            }
          }
        } else if (stack.item === 'raspberry' || stack.item === 'flower_cluster') {
          const item = stack.item
          stack.count -= 1
          if (stack.count <= 0) state.inventory[container][slot] = null
          result = {
            used: true,
            item,
            consumed: 1,
            effects: item === 'raspberry'
              ? { nutrition: 8, hydration: 4 }
              : { morale: 5 },
          }
        } else {
          result = { used: false, item: stack.item, reason: 'not_usable' }
        }
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'use_item',
            result,
            revision: 6,
            inventory: state.inventory,
          },
        }
      }
      if (body.action === 'rest') {
        if (typeof body.resting !== 'boolean') {
          return error(400, 'INVALID_REQUEST', 'rest.resting must be a boolean.')
        }
        let result
        if (body.resting) {
          if (state.campfires.length === 0) {
            result = { resting: false, reason: 'campfire_required' }
          } else {
            state.resting = true
            result = { resting: true, campfireId: state.campfires[0].id }
          }
        } else {
          state.resting = false
          result = { resting: false }
        }
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'rest',
            result,
            revision: 6,
          },
        }
      }
      if (body.action === 'sleep') {
        if (typeof body.sleeping !== 'boolean') {
          return error(400, 'INVALID_REQUEST', 'sleep.sleeping must be a boolean.')
        }
        if (body.sleeping) {
          state.resting = false
          if (!state.sleeping) {
            state.sleeping = true
            state.sleepElapsed = 0
            state.sleepCanWake = false
          }
        } else if (state.sleeping) {
          if (!state.sleepCanWake) {
            const remaining = Math.max(0, 4.0 - state.sleepElapsed)
            return error(
              409,
              'GAME_ERROR',
              `睡眠至少需要 4.0 游戏小时，还差 ${remaining.toFixed(1)} 游戏小时`,
            )
          }
          state.sleeping = false
          state.sleepElapsed = 0
          state.sleepCanWake = false
        }
        const result = {
          sleeping: state.sleeping,
          sleepElapsed: state.sleeping ? state.sleepElapsed : 0,
          sleepCanWake: state.sleeping ? state.sleepCanWake : false,
        }
        if (state.sleeping) result.sleepQuality = 0.72
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'sleep',
            result,
            revision: 7,
          },
        }
      }
      if (body.action === 'inventory') {
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'inventory',
            revision: 4,
            inventory: state.inventory,
          },
        }
      }
      if (body.action === 'inventory_move') {
        const outcome = moveMockStack(state.inventory, body)
        state.inventory = outcome.inventory
        return {
          body: {
            ok: true,
            actorId: account.actor.actorId,
            action: 'inventory_move',
            result: { moved: outcome.moved },
            revision: 5,
            inventory: state.inventory,
          },
        }
      }
    }

    return error(404, 'NOT_FOUND', 'unknown')
  }
  return { handler, state }
}
