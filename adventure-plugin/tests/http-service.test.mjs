import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  AdventureHttpService,
  bindAdventureService,
} from '../lib/adventure-http-service.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

function actor(actorId, kind, name, x, y) {
  return { actorId, kind, name, x, y, steps: 0, chunkX: 0, chunkY: 0, speech: null }
}

function sampleState(self = actor('ai-1', 'ai', 'DeepSeek', 1, 0), inventory = null) {
  const human = actor('human-1', 'human', 'Human', 0, 0)
  const actors = [human, self]
  return {
    worldId: 'world-3',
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

function startServer(handler) {
  return new Promise((resolve, reject) => {
    const requests = []
    const server = http.createServer(async (req, res) => {
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      let body = null
      if (chunks.length > 0) {
        try {
          body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
        } catch (error) {
          res.writeHead(400, { 'Content-Type': 'application/json' })
          res.end(JSON.stringify({ ok: false, error: { code: 'INVALID_JSON', message: 'invalid JSON' } }))
          return
        }
      }
      const record = {
        method: req.method,
        url: req.url,
        authorization: req.headers.authorization,
        worldHeader: req.headers['x-adventure-world'],
        body,
      }
      requests.push(record)
      let reply
      try {
        reply = await handler(record)
      } catch (error) {
        res.writeHead(500, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ ok: false, error: { code: 'MOCK_ERROR', message: error.message } }))
        return
      }
      res.writeHead(reply.status ?? 200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify(reply.body))
    })
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      resolve({
        server,
        requests,
        port: server.address().port,
        close: () => new Promise((done) => {
          server.closeAllConnections?.()
          server.close(() => done())
        }),
      })
    })
  })
}

async function makeCase() {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'case-'))
  return { dir, cleanup: () => rm(dir, { recursive: true, force: true }) }
}

const HOST_TOKEN = 'host-token'
const CONTROLLER_TOKEN = 'controller-token'
const WORLD_ID = 'world-3'

async function writeSession(sessionFile, { port, apiVersion = 3 }) {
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

function canonicalInventory(source = {}) {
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

function makeStatefulHandler() {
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

test('adapter joins, views, moves, says and observes with scoped tokens', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler } = makeStatefulHandler()
    server = await startServer(handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })

    const info = await service.worldInfo()
    assert.equal(info.worldId, WORLD_ID)
    const joined = await service.joinNew({ name: 'TestAI' })
    assert.equal(joined.actor.actorId, 'ai-1')
    const bound = bindAdventureService(service, { worldId: WORLD_ID, actorId: 'ai-1' })
    const state = await bound.getState()
    assert.equal(state.self.name, 'DeepSeek')
    const moved = await bound.move({ dx: 0, dy: 1, steps: 2 })
    assert.equal(moved.result.moved, 2)
    assert.equal(moved.state.self.y, 2)
    const said = await bound.say({ text: 'hello' })
    assert.equal(said.text, 'hello')
    const observed = await bound.observe({ radius: 2, waitMs: 0 })
    assert.equal(observed.observation.self.actorId, 'ai-1')

    const viewRequests = server.requests.filter((r) => r.url.startsWith('/api/world/view?'))
    assert.ok(viewRequests.length >= 2)
    assert.ok(viewRequests.every((r) => r.authorization === `Bearer ${CONTROLLER_TOKEN}`))
    assert.equal(viewRequests[0].worldHeader, WORLD_ID)
    const claim = server.requests.find((r) => r.url === '/api/controllers')
    assert.equal(claim.authorization, `Bearer ${HOST_TOKEN}`)
    assert.deepEqual(claim.body, { kind: 'ai', name: 'TestAI' })
    const command = server.requests.find((r) => r.url === '/api/actors/ai-1/commands')
    assert.equal(command.authorization, `Bearer ${CONTROLLER_TOKEN}`)
    assert.deepEqual(command.body, { action: 'move', dx: 0, dy: 1, steps: 2 })
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter refreshes a revoked controller token after a 401', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler, state } = makeStatefulHandler()
    server = await startServer(handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await service.joinNew({ name: 'TestAI' })
    const bound = bindAdventureService(service, { worldId: WORLD_ID, actorId: 'ai-1' })
    await bound.getState()
    state.controllerValid = false
    const stateAfter = await bound.getState()
    assert.equal(stateAfter.self.actorId, 'ai-1')
    const claims = server.requests.filter((r) => r.url === '/api/controllers')
    assert.ok(claims.length >= 2)
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter checks world identity and preserves API errors', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler } = makeStatefulHandler()
    server = await startServer(handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await service.joinNew({ name: 'TestAI' })
    await assert.rejects(
      () => service.getState({ actorId: 'ai-1', expectedWorldId: 'another-world' }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        assert.equal(error.currentWorldId, WORLD_ID)
        assert.match(error.message, /adventure_join/)
        return true
      },
    )
    await assert.rejects(
      () => service.claimActor({ actorId: 'missing-actor', expectedWorldId: WORLD_ID }),
      (error) => {
        assert.equal(error.code, 'ACTOR_NOT_FOUND')
        assert.equal(error.status, 404)
        return true
      },
    )
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter can discover a frozen build session from its fallback path', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler } = makeStatefulHandler()
    server = await startServer(handler)
    const primary = join(work.dir, 'missing-source-session.json')
    const fallback = join(work.dir, 'documents-session.json')
    await writeSession(fallback, { port: server.port })
    const service = new AdventureHttpService({
      sessionFile: primary,
      fallbackSessionFiles: [fallback],
    })
    const info = await service.worldInfo()
    assert.equal(info.worldId, WORLD_ID)
    assert.equal(service.sessionFile, primary)
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('missing or invalid session files produce clear errors', async () => {
  const work = await makeCase()
  try {
    const missing = new AdventureHttpService({ sessionFile: join(work.dir, 'missing.json') })
    await assert.rejects(() => missing.worldInfo(), /No running Adventure game found/)

    const invalidJson = join(work.dir, 'invalid.json')
    await writeFile(invalidJson, '{not json', 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: invalidJson }).worldInfo(),
      /not valid JSON/,
    )

    const wrongApp = join(work.dir, 'wrong-app.json')
    await writeFile(wrongApp, JSON.stringify({
      app: 'other', apiVersion: 3, port: 1, token: 'x', worldId: 'w',
    }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongApp }).worldInfo(),
      /does not belong to the Adventure game/,
    )

    const wrongVersion = join(work.dir, 'wrong-version.json')
    await writeFile(wrongVersion, JSON.stringify({
      app: 'yam-adventure', apiVersion: 99, port: 1, token: 'x', worldId: 'w',
    }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongVersion }).worldInfo(),
      /unsupported API version/,
    )

    const missingWorld = join(work.dir, 'missing-world.json')
    await writeFile(missingWorld, JSON.stringify({
      app: 'yam-adventure', apiVersion: 3, port: 1, token: 'x',
    }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: missingWorld }).worldInfo(),
      /session file is invalid/,
    )
  } finally {
    await work.cleanup()
  }
})

test('API errors keep the server code and message', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer(() => ({
      status: 409,
      body: { ok: false, error: { code: 'GAME_ERROR', message: 'The actor is blocked.' } },
    }))
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await assert.rejects(
      () => service.worldInfo(),
      (error) => {
        assert.equal(error.message, 'The actor is blocked.')
        assert.equal(error.code, 'GAME_ERROR')
        assert.equal(error.status, 409)
        return true
      },
    )
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('a closed game produces a connection error', async () => {
  const work = await makeCase()
  const server = await startServer(() => ({ body: { ok: true } }))
  try {
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    await server.close()
    const service = new AdventureHttpService({ sessionFile, timeoutMs: 2000 })
    await assert.rejects(() => service.worldInfo(), /Cannot reach the Adventure game/)
  } finally {
    await work.cleanup()
  }
})

test('adapter sends inventory commands and returns authoritative inventory', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler, state } = makeStatefulHandler()
    server = await startServer(handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await service.joinNew({ name: 'TestAI' })
    const bound = bindAdventureService(service, { worldId: WORLD_ID, actorId: 'ai-1' })

    const before = await bound.inventory()
    assert.equal(before.inventory.hotbar.length, 9)
    assert.equal(before.inventory.backpack.length, 27)

    const harvested = await bound.interact()
    assert.equal(harvested.result.collected.item, 'flower_cluster')
    assert.equal(harvested.inventory.hotbar[0].item, 'flower_cluster')
    assert.equal(harvested.state.inventory.hotbar[0].item, 'flower_cluster')

    const moved = await bound.inventoryMove({
      from: 'hotbar',
      fromIndex: 0,
      to: 'backpack',
      toIndex: 0,
    })
    assert.equal(moved.result.moved, true)
    assert.equal(moved.inventory.hotbar[0], null)
    assert.equal(moved.inventory.backpack[0].item, 'flower_cluster')
    assert.equal(state.inventory.backpack[0].item, 'flower_cluster')

    const commandRequests = server.requests.filter(
      (r) => r.url === '/api/actors/ai-1/commands',
    )
    assert.deepEqual(
      commandRequests.map((r) => r.body.action),
      ['inventory', 'interact', 'inventory_move'],
    )
    assert.deepEqual(commandRequests[2].body, {
      action: 'inventory_move',
      from: 'hotbar',
      fromIndex: 0,
      to: 'backpack',
      toIndex: 0,
    })
    assert.ok(commandRequests.every((r) => r.authorization === `Bearer ${CONTROLLER_TOKEN}`))
    assert.ok(commandRequests.every((r) => r.worldHeader === WORLD_ID))
    const interactRequest = commandRequests[1]
    assert.deepEqual(interactRequest.body, { action: 'interact' })
    // interact refreshes the full view so the watcher baseline follows a harvest.
    const viewRequests = server.requests.filter((r) => r.url.startsWith('/api/world/view?'))
    assert.ok(viewRequests.length >= 1)
    assert.match(viewRequests.at(-1).url, /center=ai-1/)

    await assert.rejects(
      () => service.inventory({ actorId: 'ai-1', expectedWorldId: 'another-world' }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        return true
      },
    )
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})
