import http from 'node:http'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { packWire, unpackWire, WIRE_CONTENT_TYPE } from '../lib/wire.js'

export const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')
export const HOST_TOKEN = 'host-token'
export const CONTROLLER_TOKEN = 'controller-token'
export const WORLD_ID = 'world-3'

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

export async function writeSession(sessionFile, { port, apiVersion = 4 }) {
  await writeFile(sessionFile, JSON.stringify({
    app: 'yam-adventure',
    apiVersion,
    host: '127.0.0.1',
    port,
    token: HOST_TOKEN,
    worldId: WORLD_ID,
    worldName: 'mock world',
  }), 'utf8')
}

export function canonicalInventory(source = {}) {
  const copy = (slots, size) => (Array.isArray(slots)
    ? Array.from({ length: size }, (_, index) => (slots[index] ? { ...slots[index] } : null))
    : Array.from({ length: size }, () => null))
  return { hotbar: copy(source.hotbar, 9), backpack: copy(source.backpack, 27) }
}

function addMockItem(inventory, item, count = 1) {
  const next = canonicalInventory(inventory)
  for (const key of ['hotbar', 'backpack']) {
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

export function makeStatefulHandler() {
  const state = {
    controllerValid: true,
    self: actor('ai-1', 'ai', 'DeepSeek', 1, 0),
    inventory: canonicalInventory(),
  }
  const handler = (request) => {
    const parsed = new URL(request.url, 'http://127.0.0.1')
    if (parsed.pathname === '/api/world') {
      if (request.authorization !== `Bearer ${HOST_TOKEN}`) {
        return { status: 401, body: { ok: false, error: { code: 'UNAUTHORIZED', message: 'bad host token' } } }
      }
      return { body: { ok: true, world: { worldId: WORLD_ID, worldName: 'mock world', actors: sampleState(state.self).actors } } }
    }
    if (parsed.pathname === '/api/controllers' && request.method === 'POST') {
      if (request.authorization !== `Bearer ${HOST_TOKEN}`) {
        return { status: 401, body: { ok: false, error: { code: 'UNAUTHORIZED', message: 'bad host token' } } }
      }
      if (request.body.actorId && request.body.actorId !== 'ai-1') {
        return { status: 404, body: { ok: false, error: { code: 'ACTOR_NOT_FOUND', message: 'missing actor' } } }
      }
      state.controllerValid = true
      return {
        body: {
          ok: true,
          controllerId: 'ctrl-1',
          token: CONTROLLER_TOKEN,
          actor: state.self,
          created: !request.body.actorId,
          reclaimed: Boolean(request.body.actorId),
          worldId: WORLD_ID,
          worldName: 'mock world',
        },
      }
    }
    const controller = request.authorization === `Bearer ${CONTROLLER_TOKEN}`
    if (parsed.pathname === '/api/world/view') {
      if (!controller || !state.controllerValid) {
        return { status: 401, body: { ok: false, error: { code: 'UNAUTHORIZED', message: 'bad controller' } } }
      }
      if (request.worldHeader && request.worldHeader !== WORLD_ID) {
        return { status: 409, body: { ok: false, error: { code: 'WORLD_MISMATCH', message: 'wrong world' } } }
      }
      return { body: { ok: true, state: sampleState(state.self, state.inventory) } }
    }
    if (parsed.pathname === '/api/world/observe') {
      return { body: { ok: true, changed: true, observation: sampleState(state.self, state.inventory) } }
    }
    if (parsed.pathname.startsWith('/api/actors/') && parsed.pathname.endsWith('/commands')) {
      if (!controller || !state.controllerValid) {
        return { status: 401, body: { ok: false, error: { code: 'UNAUTHORIZED', message: 'bad controller' } } }
      }
      if (request.worldHeader && request.worldHeader !== WORLD_ID) {
        return { status: 409, body: { ok: false, error: { code: 'WORLD_MISMATCH', message: 'wrong world' } } }
      }
      if (request.body.action === 'move') {
        state.self = {
          ...state.self,
          x: state.self.x + request.body.dx * (request.body.steps || 1),
          y: state.self.y + request.body.dy * (request.body.steps || 1),
        }
        return {
          body: {
            ok: true,
            actorId: 'ai-1',
            action: 'move',
            result: { moved: request.body.steps || 1, blockedBy: null, generated: 0 },
            actor: state.self,
          },
        }
      }
      if (request.body.action === 'say') {
        state.self = { ...state.self, speech: request.body.text }
        return { body: { ok: true, actorId: 'ai-1', action: 'say', text: request.body.text } }
      }
      if (request.body.action === 'interact') {
        state.inventory = addMockItem(state.inventory, 'flower_cluster', 1)
        return {
          body: {
            ok: true,
            actorId: 'ai-1',
            action: 'interact',
            result: {
              collected: {
                item: 'flower_cluster',
                count: 1,
                source: { kind: 'flower', x: state.self.x, y: state.self.y },
              },
            },
            revision: 4,
            inventory: state.inventory,
          },
        }
      }
      if (request.body.action === 'inventory') {
        return {
          body: {
            ok: true,
            actorId: 'ai-1',
            action: 'inventory',
            revision: 4,
            inventory: state.inventory,
          },
        }
      }
      if (request.body.action === 'inventory_move') {
        const outcome = moveMockStack(state.inventory, request.body)
        state.inventory = outcome.inventory
        return {
          body: {
            ok: true,
            actorId: 'ai-1',
            action: 'inventory_move',
            result: { moved: outcome.moved },
            revision: 5,
            inventory: state.inventory,
          },
        }
      }
    }
    if (parsed.pathname === '/api/controllers/release') {
      return { body: { ok: true, released: true } }
    }
    return { status: 404, body: { ok: false, error: { code: 'NOT_FOUND', message: 'unknown' } } }
  }
  return { handler, state }
}
