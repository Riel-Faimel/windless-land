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
  HOST_TOKEN,
  JOIN_CODE,
  STARTED_AT,
  WORLD_ID,
  makeCase,
  makeStatefulHandler,
  startServer,
  writeSession,
} from './http-fixtures.mjs'

async function withServer(options, run) {
  const work = await makeCase()
  let server
  try {
    const fixture = makeStatefulHandler(options)
    server = await startServer(fixture.handler)
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await run({ service, server, state: fixture.state, sessionFile, work })
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
}

test('adapter registers an API v6 account and uses its controller for actor commands', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const info = await service.worldInfo()
    assert.equal(info.worldId, WORLD_ID)
    assert.equal(typeof service.joinNew, 'undefined')
    assert.equal(typeof service.claimActor, 'undefined')

    const registered = await service.registerAccount({
      joinCode: JOIN_CODE,
      name: 'TestAI',
      password: 'secret-password',
      owner: 'agent-1',
    })
    assert.equal(registered.apiVersion, 6)
    assert.equal(registered.created, true)
    assert.equal(registered.actor.actorId, 'ai-1')
    assert.equal(registered.resumeToken, 'resume-1')
    assert.equal(registered.resumeRevision, 1)

    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    const initial = await bound.getState()
    assert.equal(initial.self.name, 'TestAI')
    const moved = await bound.move({ dx: 0, dy: 1, steps: 2 })
    assert.equal(moved.result.moved, 2)
    assert.equal(moved.state.self.y, 2)
    const said = await bound.say({ text: 'hello' })
    assert.equal(said.text, 'hello')
    const observed = await bound.observe({ radius: 2, waitMs: 0 })
    assert.equal(observed.observation.self.actorId, 'ai-1')
    const beat = await bound.heartbeat()
    assert.equal(beat.heartbeat, true)
    assert.equal(state.heartbeatRequests, 1)

    const viewRequests = server.requests.filter((r) => r.url.startsWith('/api/world/view?'))
    assert.ok(viewRequests.length >= 2)
    assert.ok(viewRequests.every((r) => r.authorization === `Bearer ${registered.token}`))
    assert.equal(viewRequests[0].worldHeader, WORLD_ID)
    const command = server.requests.find((r) => r.url === '/api/actors/ai-1/commands')
    assert.equal(command.authorization, `Bearer ${registered.token}`)
    assert.deepEqual(command.body, { action: 'move', dx: 0, dy: 1, steps: 2 })
    const registerRequest = server.requests.find((r) => r.url === '/api/accounts/register')
    assert.equal(registerRequest.authorization, undefined, 'register does not send a host token')
    assert.deepEqual(registerRequest.body, {
      joinCode: JOIN_CODE,
      name: 'TestAI',
      password: 'secret-password',
      kind: 'ai',
    })
    assert.equal(registerRequest.worldHeader, undefined)
    assert.equal(state.controllerClaimRequests, 0, 'no host-token /api/controllers claim is made')

    // Every request/response is binary MessagePack, never JSON text.
    assert.ok(server.requests.every((r) => r.accept === WIRE_CONTENT_TYPE))
    assert.ok(server.requests.every((r) => r.contentType === undefined || r.contentType === WIRE_CONTENT_TYPE))
    const withBody = server.requests.filter((r) => r.rawBody.length > 0)
    assert.ok(withBody.length >= 3)
    assert.ok(withBody.every((r) => r.contentType === WIRE_CONTENT_TYPE))
    assert.ok(withBody.every((r) => r.rawBody instanceof Uint8Array))
    assert.ok(server.requests.filter((r) => r.rawBody.length === 0).every((r) => r.contentType === undefined))
    assert.notEqual(registerRequest.rawBody[0], 0x7b, 'a msgpack map must not start with the JSON "{" byte')
    assert.ok(server.replies.length > 0)
    assert.ok(server.replies.every((r) => r.contentType === WIRE_CONTENT_TYPE))
    assert.ok(server.replies.every((r) => r.bytes instanceof Uint8Array))
  })
})

test('password login rotates the resume token; resume keeps it and takes over the controller', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE,
      name: 'TestAI',
      password: 'secret-password',
      owner: 'agent-1',
    })
    const originalResume = registered.resumeToken
    const firstController = registered.token
    const firstBound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    await firstBound.getState()

    const loggedIn = await service.loginAccount({
      name: 'TestAI',
      password: 'secret-password',
      owner: 'agent-2',
    })
    assert.notEqual(loggedIn.resumeToken, originalResume, 'password login rotates the resume token')
    assert.equal(loggedIn.resumeRevision, 2)
    assert.notEqual(loggedIn.token, firstController, 'controller takeover issues a new controller')
    assert.equal(loggedIn.reclaimed, true)
    assert.equal(loggedIn.actor.actorId, registered.actor.actorId)

    await assert.rejects(
      () => firstBound.getState(),
      (error) => {
        assert.equal(error.code, 'ACCOUNT_REQUIRED')
        assert.match(error.message, /adventure_login/)
        return true
      },
      'the old conversation controller is revoked',
    )

    const secondBound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: loggedIn.actor.actorId,
    }, { controllerOwner: 'agent-2' })
    await assert.rejects(
      () => service.resumeAccount({ resumeToken: originalResume, owner: 'agent-2' }),
      (error) => {
        assert.equal(error.code, 'INVALID_RESUME_TOKEN')
        assert.match(error.message, /adventure_login/)
        return true
      },
    )
    const resumed = await service.resumeAccount({
      resumeToken: loggedIn.resumeToken,
      owner: 'agent-3',
    })
    assert.equal(resumed.resumeToken, loggedIn.resumeToken, 'resume does not rotate the resume token')
    assert.equal(resumed.resumeRevision, 2)
    assert.notEqual(resumed.token, loggedIn.token)
    assert.equal(resumed.reclaimed, true)
    assert.equal(resumed.actor.actorId, registered.actor.actorId)
    await assert.rejects(() => secondBound.getState(), /adventure_login/)
    const thirdBound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: resumed.actor.actorId,
    }, { controllerOwner: 'agent-3' })
    assert.equal((await thirdBound.getState()).self.actorId, 'ai-1')
    assert.equal(state.actorSeq, 1, 'login and resume do not create new characters')
    assert.equal(state.controllerClaimRequests, 0)
    assert.equal(server.requests.filter((r) => r.url === '/api/controllers').length, 0)
  })
})

test('account failures keep stable codes and login guidance', async () => {
  await withServer({}, async ({ service }) => {
    await assert.rejects(
      () => service.registerAccount({
        joinCode: 'wrong-code', name: 'TestAI', password: 'secret-password', owner: 'agent-1',
      }),
      (error) => {
        assert.equal(error.code, 'INVALID_JOIN_CODE')
        assert.equal(error.status, 403)
        assert.match(error.message, /adventure_login/)
        return true
      },
    )
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    await assert.rejects(
      () => service.registerAccount({
        joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
      }),
      (error) => {
        assert.equal(error.code, 'ACCOUNT_EXISTS')
        assert.match(error.message, /without joinCode/)
        return true
      },
    )
    await assert.rejects(
      () => service.loginAccount({ name: 'TestAI', password: 'wrong', owner: 'agent-1' }),
      (error) => {
        assert.equal(error.code, 'INVALID_CREDENTIALS')
        assert.equal(error.status, 401)
        assert.match(error.message, /adventure_login/)
        return true
      },
    )
    await assert.rejects(
      () => service.resumeAccount({ resumeToken: 'not-a-token', owner: 'agent-1' }),
      (error) => {
        assert.equal(error.code, 'INVALID_RESUME_TOKEN')
        assert.match(error.message, /adventure_login/)
        return true
      },
    )
    // A failed credential attempt left the working controller in place.
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    assert.equal((await bound.getState()).self.actorId, 'ai-1')
  })
})

test('adapter checks world identity and preserves API error details', async () => {
  await withServer({}, async ({ service }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    await assert.rejects(
      () => service.getState({
        actorId: 'ai-1',
        controllerOwner: 'agent-1',
        expectedWorldId: 'another-world',
      }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        assert.equal(error.currentWorldId, WORLD_ID)
        assert.match(error.message, /adventure_login/)
        assert.doesNotMatch(error.message, /adventure_join/)
        return true
      },
    )
    await assert.rejects(
      () => service.heartbeatAccount({
        owner: 'agent-1', actorId: registered.actor.actorId, expectedWorldId: 'another-world',
      }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        return true
      },
    )
  })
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

test('missing or invalid session files produce clear errors and API v5 is rejected', async () => {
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
      app: 'other', apiVersion: 6, port: 1, token: 'x', worldId: 'w', worldName: 'w',
    }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongApp }).worldInfo(),
      /does not belong to the Adventure game/,
    )

    const wrongVersion = join(work.dir, 'wrong-version.json')
    await writeFile(wrongVersion, JSON.stringify({
      app: 'yam-adventure', apiVersion: 99, port: 1, token: 'x', worldId: 'w', worldName: 'w',
    }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongVersion }).worldInfo(),
      /unsupported API version/,
    )

    // The previous API v5 session file is deliberately no longer accepted.
    const oldVersion = join(work.dir, 'old-version.json')
    await writeSession(oldVersion, { port: 1, apiVersion: 5 })
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: oldVersion }).worldInfo(),
      /unsupported API version \(5\)/,
    )

    const missingWorld = join(work.dir, 'missing-world.json')
    await writeFile(missingWorld, JSON.stringify({
      app: 'yam-adventure', apiVersion: 6, port: 1, token: 'x',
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
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })

    const before = await bound.inventory()
    assert.equal(before.inventory.right_hand.length, 3)
    assert.equal(before.inventory.left_hand.length, 3)
    assert.equal(before.inventory.backpack.length, 27)

    const harvested = await bound.interact()
    assert.equal(harvested.result.collected.item, 'flower_cluster')
    assert.equal(harvested.inventory.right_hand[0].item, 'flower_cluster')
    assert.equal(harvested.state.inventory.right_hand[0].item, 'flower_cluster')

    const moved = await bound.inventoryMove({
      from: 'right_hand',
      fromIndex: 0,
      to: 'left_hand',
      toIndex: 1,
    })
    assert.equal(moved.result.moved, true)
    assert.equal(moved.inventory.right_hand[0], null)
    assert.equal(moved.inventory.left_hand[1].item, 'flower_cluster')
    assert.equal(state.inventory.left_hand[1].item, 'flower_cluster')

    const commandRequests = server.requests.filter(
      (r) => r.url === '/api/actors/ai-1/commands',
    )
    assert.deepEqual(
      commandRequests.map((r) => r.body.action),
      ['inventory', 'interact', 'inventory_move'],
    )
    assert.deepEqual(commandRequests[2].body, {
      action: 'inventory_move',
      from: 'right_hand',
      fromIndex: 0,
      to: 'left_hand',
      toIndex: 1,
    })
    assert.ok(commandRequests.every((r) => r.authorization === `Bearer ${registered.token}`))
    assert.ok(commandRequests.every((r) => r.worldHeader === WORLD_ID))
    const interactRequest = commandRequests[1]
    assert.deepEqual(interactRequest.body, { action: 'interact' })
    // interact refreshes the full view so the watcher baseline follows a harvest.
    const viewRequests = server.requests.filter((r) => r.url.startsWith('/api/world/view?'))
    assert.ok(viewRequests.length >= 1)
    assert.match(viewRequests.at(-1).url, /center=ai-1/)

    await assert.rejects(
      () => service.inventory({
        actorId: 'ai-1', controllerOwner: 'agent-1', expectedWorldId: 'another-world',
      }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        return true
      },
    )
  })
})

test('adapter sends use_item and rest commands and returns refreshed state', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })

    state.inventory.right_hand[1] = { item: 'raspberry', count: 2 }
    const used = await bound.useItem({ hand: 'right', slotIndex: 1 })
    assert.equal(used.result.used, true)
    assert.equal(used.result.item, 'raspberry')
    assert.deepEqual(used.result.effects, { nutrition: 8, hydration: 4 })
    assert.equal(used.inventory.right_hand[1].count, 1)
    assert.equal(used.state.inventory.right_hand[1].count, 1)
    assert.equal(used.state.body.needs.hydration, 80)

    const noCampfire = await bound.rest({ resting: true })
    assert.deepEqual(noCampfire.result, { resting: false, reason: 'campfire_required' })
    assert.equal(noCampfire.state.resting, false)

    state.campfires = [{ id: 'campfire:1', x: 2, y: 0, expiresAt: 9999 }]
    const resting = await bound.rest({ resting: true })
    assert.equal(resting.result.resting, true)
    assert.equal(resting.result.campfireId, 'campfire:1')
    assert.equal(resting.state.resting, true)

    const stopped = await bound.rest({ resting: false })
    assert.equal(stopped.result.resting, false)
    assert.equal(stopped.state.resting, false)

    const commands = server.requests.filter((r) => r.url === '/api/actors/ai-1/commands')
    assert.deepEqual(
      commands.map((r) => r.body),
      [
        { action: 'use_item', hand: 'right', slot: 1 },
        { action: 'rest', resting: true },
        { action: 'rest', resting: true },
        { action: 'rest', resting: false },
      ],
    )
    assert.ok(commands.every((r) => r.authorization === `Bearer ${registered.token}`))
    assert.ok(commands.every((r) => r.worldHeader === WORLD_ID))
  })
})

test('adapter sends sleep commands and passes sleep progress through views, observations and results', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })

    const started = await bound.sleep({ sleeping: true })
    assert.equal(started.result.sleeping, true)
    assert.equal(started.result.sleepElapsed, 0)
    assert.equal(started.result.sleepCanWake, false)
    assert.equal(started.result.sleepQuality, 0.72)
    assert.equal(started.state.sleeping, true)
    assert.equal(started.state.sleepElapsed, 0)
    assert.equal(started.state.sleepCanWake, false)
    assert.equal(started.state.sleepQuality, 0.72)

    // Before the minimum both waking and physical actions fail, keeping the actor asleep.
    await assert.rejects(
      () => bound.sleep({ sleeping: false }),
      (error) => {
        assert.equal(error.code, 'GAME_ERROR')
        assert.equal(error.status, 409)
        assert.match(error.message, /睡眠至少需要 4\.0 游戏小时，还差 4\.0 游戏小时/)
        return true
      },
    )
    assert.equal(state.sleeping, true)
    await assert.rejects(
      () => bound.move({ dx: 0, dy: 1 }),
      /睡眠至少需要 4\.0 游戏小时/,
    )
    assert.equal(state.sleeping, true)

    state.sleepElapsed = 1.5
    state.sleepCanWake = false
    const view = await bound.getState()
    assert.equal(view.sleeping, true)
    assert.equal(view.sleepElapsed, 1.5)
    assert.equal(view.sleepCanWake, false)
    assert.equal(view.sleepQuality, 0.72)
    const observed = await bound.observe({ radius: 2, waitMs: 0 })
    assert.equal(observed.observation.sleepElapsed, 1.5)
    assert.equal(observed.observation.sleepCanWake, false)
    assert.equal(observed.observation.sleepQuality, 0.72)

    state.sleepElapsed = 4.5
    state.sleepCanWake = true
    const ready = await bound.getState()
    assert.equal(ready.sleepElapsed, 4.5)
    assert.equal(ready.sleepCanWake, true)
    const stopped = await bound.sleep({ sleeping: false })
    assert.equal(stopped.result.sleeping, false)
    assert.equal(stopped.result.sleepElapsed, 0)
    assert.equal(stopped.result.sleepCanWake, false)
    assert.equal(stopped.result.sleepQuality, undefined)
    assert.equal(stopped.state.sleeping, false)
    assert.equal(stopped.state.sleepElapsed, 0)
    assert.equal(stopped.state.sleepCanWake, false)
    assert.equal(stopped.state.sleepQuality, null)

    // After the minimum, ordinary physical actions wake the actor first and then run.
    await bound.sleep({ sleeping: true })
    state.sleepElapsed = 4.0
    state.sleepCanWake = true
    const moved = await bound.move({ dx: 0, dy: 1 })
    assert.equal(moved.state.sleeping, false)
    assert.equal(moved.state.sleepElapsed, 0)
    assert.equal(moved.state.sleepCanWake, false)
    assert.equal(moved.state.sleepQuality, null)

    const commands = server.requests.filter((r) => r.url === '/api/actors/ai-1/commands')
    assert.deepEqual(
      commands.map((r) => r.body),
      [
        { action: 'sleep', sleeping: true },
        { action: 'sleep', sleeping: false },
        { action: 'move', dx: 0, dy: 1 },
        { action: 'sleep', sleeping: false },
        { action: 'sleep', sleeping: true },
        { action: 'move', dx: 0, dy: 1 },
      ],
    )
    assert.ok(commands.every((r) => r.authorization === `Bearer ${registered.token}`))
    assert.ok(commands.every((r) => r.worldHeader === WORLD_ID))
    assert.equal(state.sleeping, false)
  })
})

test('logout and heartbeat use the account controller token and binary request bodies', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    const beat = await bound.heartbeat()
    assert.equal(beat.heartbeat, true)
    const heartbeat = server.requests.find((r) => r.url === '/api/accounts/heartbeat')
    assert.equal(heartbeat.authorization, `Bearer ${registered.token}`)
    assert.equal(heartbeat.contentType, WIRE_CONTENT_TYPE)
    assert.equal(heartbeat.accept, WIRE_CONTENT_TYPE)
    assert.deepEqual(heartbeat.body, {})
    assert.deepEqual(heartbeat.rawBody, Buffer.from(packWire({})))

    const loggedOut = await service.logoutAccount({
      owner: 'agent-1', actorId: 'ai-1', expectedWorldId: WORLD_ID,
    })
    assert.deepEqual(loggedOut, {
      loggedOut: true,
      actorId: 'ai-1',
      resumeRevision: 2,
      worldId: WORLD_ID,
    })
    const logout = server.requests.find((r) => r.url === '/api/accounts/logout')
    assert.equal(logout.method, 'POST')
    assert.equal(logout.authorization, `Bearer ${registered.token}`)
    assert.equal(logout.contentType, WIRE_CONTENT_TYPE)
    assert.equal(logout.accept, WIRE_CONTENT_TYPE)
    assert.deepEqual(logout.body, {})
    assert.deepEqual(logout.rawBody, Buffer.from(packWire({})))
    assert.equal(server.replies.at(-1).contentType, WIRE_CONTENT_TYPE)
    assert.equal(server.replies.at(-1).body.loggedOut, true)
    assert.equal(state.accounts.get('testai').online, false)
    assert.equal(state.accounts.get('testai').resumeToken, null)
    await assert.rejects(
      () => service.resumeAccount({ resumeToken: registered.resumeToken, owner: 'agent-1' }),
      /adventure_login/,
    )
    await assert.rejects(() => bound.getState(), /adventure_login|account controller/)
    assert.equal(state.controllerClaimRequests, 0)
  })
})

test('a hidden account character gets one heartbeat restoration attempt before retry', async () => {
  await withServer({}, async ({ service, server, state }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    const account = state.accounts.get('testai')
    account.online = false
    account.lastSeen = null
    state.heartbeatRequests = 0
    const restored = await bound.getState()
    assert.equal(restored.self.actorId, 'ai-1')
    assert.equal(account.online, true)
    assert.equal(state.heartbeatRequests, 1)
    const viewRequests = server.requests.filter((r) => r.url.startsWith('/api/world/view?'))
    assert.ok(viewRequests.length >= 2, 'the original request is retried after the heartbeat')
  })
})

test('a server restart invalidates the controller but resume keeps the same character', async () => {
  await withServer({}, async ({ service, state, sessionFile, server }) => {
    const registered = await service.registerAccount({
      joinCode: JOIN_CODE, name: 'TestAI', password: 'secret-password', owner: 'agent-1',
    })
    const bound = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: registered.actor.actorId,
    }, { controllerOwner: 'agent-1' })
    await bound.getState()

    // Simulate the server restarting in the same world: controllers disappear,
    // account characters start hidden, the resume token and actor survive, and
    // the session file reports a new server start time.
    for (const account of state.accounts.values()) {
      account.controllerToken = null
      account.controllerId = null
      account.online = false
      account.lastSeen = null
    }
    await writeSession(sessionFile, { port: server.port, startedAt: STARTED_AT + 1 })
    await assert.rejects(
      () => bound.getState(),
      (error) => {
        assert.equal(error.code, 'CONTROLLER_STALE')
        assert.match(error.message, /adventure_login/)
        return true
      },
    )
    const resumed = await service.resumeAccount({
      resumeToken: registered.resumeToken,
      owner: 'agent-1',
      expectedWorldId: WORLD_ID,
    })
    assert.equal(resumed.actor.actorId, 'ai-1')
    assert.equal(resumed.resumeToken, registered.resumeToken)
    const after = bindAdventureService(service, {
      worldId: WORLD_ID,
      actorId: 'ai-1',
    }, { controllerOwner: 'agent-1' })
    assert.equal((await after.getState()).self.actorId, 'ai-1')
    assert.equal(state.actorSeq, 1)
  })
})
