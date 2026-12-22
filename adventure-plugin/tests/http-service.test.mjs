import test from 'node:test'
import assert from 'node:assert/strict'
import { join } from 'node:path'
import { writeFile } from 'node:fs/promises'
import {
  AdventureHttpService,
  bindAdventureService,
} from '../lib/adventure-http-service.js'
import { packWire, WIRE_CONTENT_TYPE } from '../lib/wire.js'
import {
  CONTROLLER_TOKEN,
  HOST_TOKEN,
  WORLD_ID,
  makeCase,
  makeStatefulHandler,
  startServer,
  writeSession,
} from './http-fixtures.mjs'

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

    // Every request/response is binary MessagePack, never JSON text.
    assert.ok(server.requests.every((r) => r.accept === WIRE_CONTENT_TYPE))
    assert.ok(server.requests.every((r) => r.contentType === undefined || r.contentType === WIRE_CONTENT_TYPE))
    const withBody = server.requests.filter((r) => r.rawBody.length > 0)
    assert.ok(withBody.length >= 3)
    assert.ok(withBody.every((r) => r.contentType === WIRE_CONTENT_TYPE))
    assert.ok(withBody.every((r) => r.rawBody instanceof Uint8Array))
    assert.ok(server.requests.filter((r) => r.rawBody.length === 0).every((r) => r.contentType === undefined))
    assert.notEqual(claim.rawBody[0], 0x7b, 'a msgpack map must not start with the JSON "{" byte')
    assert.ok(server.replies.length > 0)
    assert.ok(server.replies.every((r) => r.contentType === WIRE_CONTENT_TYPE))
    assert.ok(server.replies.every((r) => r.bytes instanceof Uint8Array))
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
      app: 'other', apiVersion: 4, port: 1, token: 'x', worldId: 'w',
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

    // API v3 (the old JSON wire) is deliberately no longer accepted.
    const oldVersion = join(work.dir, 'old-version.json')
    await writeSession(oldVersion, { port: 1, apiVersion: 3 })
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: oldVersion }).worldInfo(),
      /unsupported API version \(3\)/,
    )

    const missingWorld = join(work.dir, 'missing-world.json')
    await writeFile(missingWorld, JSON.stringify({
      app: 'yam-adventure', apiVersion: 4, port: 1, token: 'x',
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
    const errorBody = {
      ok: false,
      error: {
        code: 'GAME_ERROR',
        message: 'The actor is blocked.',
        currentWorldId: 'world-4',
        currentWorldName: 'other world',
      },
    }
    server = await startServer(() => ({ status: 409, body: errorBody }))
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await assert.rejects(
      () => service.worldInfo(),
      (error) => {
        assert.equal(error.message, 'The actor is blocked.')
        assert.equal(error.code, 'GAME_ERROR')
        assert.equal(error.status, 409)
        assert.equal(error.currentWorldId, 'world-4')
        assert.equal(error.currentWorldName, 'other world')
        return true
      },
    )
    // Error responses use the same binary MessagePack envelope as successes.
    assert.equal(server.requests[0].accept, WIRE_CONTENT_TYPE)
    assert.equal(server.replies[0].contentType, WIRE_CONTENT_TYPE)
    assert.ok(server.replies[0].bytes instanceof Uint8Array)
    assert.deepEqual(server.replies[0].body, errorBody)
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

test('controller claim and release use binary MessagePack request bodies', async () => {
  const work = await makeCase()
  let server
  try {
    const { handler } = makeStatefulHandler()
    server = await startServer(handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    const joined = await service.joinNew({ name: 'TestAI' })
    assert.equal(joined.actor.actorId, 'ai-1')
    const claimed = await service.claimActor({ actorId: 'ai-1', name: 'Renamed', rename: true })
    assert.equal(claimed.actor.actorId, 'ai-1')
    assert.equal(claimed.reclaimed, true)
    await service.releaseController({ actorId: 'ai-1' })

    const claims = server.requests.filter((r) => r.url === '/api/controllers' && r.method === 'POST')
    assert.equal(claims.length, 2)
    assert.deepEqual(claims[0].body, { kind: 'ai', name: 'TestAI' })
    assert.deepEqual(claims[1].body, {
      kind: 'ai',
      actorId: 'ai-1',
      force: true,
      rename: true,
      name: 'Renamed',
    })
    assert.ok(claims.every((r) => r.contentType === WIRE_CONTENT_TYPE))
    assert.ok(claims.every((r) => r.accept === WIRE_CONTENT_TYPE))
    const release = server.requests.find((r) => r.url === '/api/controllers/release')
    assert.ok(release)
    assert.equal(release.method, 'POST')
    assert.equal(release.authorization, `Bearer ${CONTROLLER_TOKEN}`)
    assert.equal(release.contentType, WIRE_CONTENT_TYPE)
    assert.equal(release.accept, WIRE_CONTENT_TYPE)
    assert.deepEqual(release.body, {})
    assert.deepEqual(release.rawBody, Buffer.from(packWire({})))
    assert.equal(server.replies.at(-1).contentType, WIRE_CONTENT_TYPE)
    assert.deepEqual(server.replies.at(-1).body, { ok: true, released: true })
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})
