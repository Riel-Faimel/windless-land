import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { AdventureHttpService } from '../lib/adventure-http-service.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

function sampleState() {
  return {
    worldId: 'world-3',
    worldName: 'mock world',
    seed: 'mock-seed',
    revision: 3,
    generatedChunks: 2,
    human: { x: 0, y: 0, steps: 1, chunkX: 0, chunkY: 0 },
    companion: { name: 'DeepSeek', x: 1, y: 0, steps: 0, chunkX: 0, chunkY: 0 },
    humanOffset: { dx: -1, dy: 0 },
    view: {
      x0: -9,
      y0: -5,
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

async function writeSession(sessionFile, { port, token = 'test-token', app = 'yam-adventure', apiVersion = 1 }) {
  await writeFile(sessionFile, JSON.stringify({ app, apiVersion, host: '127.0.0.1', port, token }), 'utf8')
}

test('adapter reads the session file and calls the loopback API', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer((request) => {
      if (request.url === '/api/state') {
        return { body: { ok: true, state: sampleState() } }
      }
      if (request.url === '/api/join') {
        return { body: { ok: true, created: true, companion: sampleState().companion, state: sampleState() } }
      }
      if (request.url === '/api/move') {
        return { body: { ok: true, result: { moved: 2, blocked: null }, state: sampleState() } }
      }
      if (request.url === '/api/say') {
        return { body: { ok: true, text: request.body.text } }
      }
      return { status: 404, body: { ok: false, error: { code: 'NOT_FOUND', message: 'unknown' } } }
    })
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })

    const state = await service.getState()
    assert.equal(state.seed, 'mock-seed')

    const joined = await service.join({ name: 'TestAI' })
    assert.equal(joined.created, true)
    assert.equal(joined.state.companion.name, 'DeepSeek')

    const moved = await service.move({ dx: 0, dy: 1, steps: 2 })
    assert.deepEqual(moved.result, { moved: 2, blocked: null })

    const said = await service.say({ text: 'hello' })
    assert.equal(said.text, 'hello')

    assert.deepEqual(server.requests.map((request) => [request.method, request.url]), [
      ['GET', '/api/state'],
      ['POST', '/api/join'],
      ['POST', '/api/move'],
      ['POST', '/api/say'],
    ])
    assert.ok(server.requests.every((request) => request.authorization === 'Bearer test-token'))
    assert.deepEqual(server.requests[1].body, { name: 'TestAI' })
    assert.deepEqual(server.requests[2].body, { dx: 0, dy: 1, steps: 2 })
    assert.deepEqual(server.requests[3].body, { text: 'hello' })
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('world-bound requests carry the expected world header', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer((request) => {
      if (request.url === '/api/state') {
        return { body: { ok: true, state: sampleState() } }
      }
      if (request.url === '/api/move') {
        return { body: { ok: true, result: { moved: 1, blocked: null }, state: sampleState() } }
      }
      if (request.url === '/api/say') {
        return { body: { ok: true, text: request.body.text } }
      }
      return { status: 404, body: { ok: false, error: { code: 'NOT_FOUND', message: 'unknown' } } }
    })
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port, apiVersion: 2 })
    const service = new AdventureHttpService({ sessionFile })

    await service.getState({ expectedWorldId: 'world-3' })
    await service.move({ dx: 1, dy: 0, expectedWorldId: 'world-3' })
    await service.say({ text: 'hi', expectedWorldId: 'world-3' })

    assert.deepEqual(
      server.requests.map((request) => request.worldHeader),
      ['world-3', 'world-3', 'world-3'],
    )
    assert.equal(server.requests[0].worldHeader, 'world-3')
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter preserves WORLD_MISMATCH errors from the server', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer(() => ({
      status: 409,
      body: {
        ok: false,
        error: {
          code: 'WORLD_MISMATCH',
          message: 'This server is running world "B", but the request is bound to world "A". Call adventure_join.',
        },
      },
    }))
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port, apiVersion: 2 })
    const service = new AdventureHttpService({ sessionFile })
    await assert.rejects(
      () => service.move({ dx: 1, dy: 0, expectedWorldId: 'workspace-a' }),
      (error) => {
        assert.equal(error.code, 'WORLD_MISMATCH')
        assert.match(error.message, /adventure_join/)
        return true
      },
    )
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter uses compact long-poll observations on API v2 and falls back on v1', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer((request) => {
      if (request.url.startsWith('/api/observe?')) {
        return {
          body: {
            ok: true,
            changed: true,
            observation: {
              seed: 'mock-seed',
              revision: 4,
              human: { x: 0, y: 0, steps: 2 },
              companion: { name: 'DeepSeek', x: 1, y: 0, steps: 0 },
              radius: 2,
              area: { x0: -1, y0: -2, width: 5, height: 5, tiles: [], walkable: [] },
            },
          },
        }
      }
      if (request.url === '/api/state') {
        return { body: { ok: true, state: sampleState() } }
      }
      return { status: 404, body: { ok: false, error: { code: 'NOT_FOUND', message: 'unknown' } } }
    })
    const sessionFile = join(work.dir, 'session.json')

    await writeSession(sessionFile, { port: server.port, apiVersion: 2 })
    const v2 = new AdventureHttpService({ sessionFile })
    const compact = await v2.observe({ radius: 2, waitMs: 123, sinceRevision: 3 })
    assert.equal(compact.longPoll, true)
    assert.equal(compact.changed, true)
    assert.equal(compact.observation.revision, 4)
    assert.equal(server.requests.at(-1).url, '/api/observe?radius=2&waitMs=123&since=3')

    await writeSession(sessionFile, { port: server.port, apiVersion: 1 })
    const v1 = new AdventureHttpService({ sessionFile })
    const legacy = await v1.observe({ radius: 2, waitMs: 123, sinceRevision: 3 })
    assert.equal(legacy.longPoll, false)
    assert.equal(legacy.observation.seed, 'mock-seed')
    assert.equal(server.requests.at(-1).url, '/api/state')
  } finally {
    if (server) await server.close()
    await work.cleanup()
  }
})

test('adapter can discover a frozen build session from its fallback path', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer((request) => {
      if (request.url === '/api/state') {
        return { body: { ok: true, state: sampleState() } }
      }
      return { status: 404, body: { ok: false, error: { code: 'NOT_FOUND', message: 'unknown' } } }
    })
    const primary = join(work.dir, 'missing-source-session.json')
    const fallback = join(work.dir, 'documents-session.json')
    await writeSession(fallback, { port: server.port, apiVersion: 2 })
    const service = new AdventureHttpService({
      sessionFile: primary,
      fallbackSessionFiles: [fallback],
    })
    const state = await service.getState()
    assert.equal(state.worldId, 'world-3')
    assert.equal(server.requests[0].url, '/api/state')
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
    await assert.rejects(() => missing.getState(), /No running Adventure game found/)

    const invalidJson = join(work.dir, 'invalid.json')
    await writeFile(invalidJson, '{not json', 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: invalidJson }).getState(),
      /not valid JSON/,
    )

    const wrongApp = join(work.dir, 'wrong-app.json')
    await writeFile(wrongApp, JSON.stringify({ app: 'other', apiVersion: 1, port: 1, token: 'x' }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongApp }).getState(),
      /does not belong to the Adventure game/,
    )

    const wrongVersion = join(work.dir, 'wrong-version.json')
    await writeFile(wrongVersion, JSON.stringify({ app: 'yam-adventure', apiVersion: 99, port: 1, token: 'x' }), 'utf8')
    await assert.rejects(
      () => new AdventureHttpService({ sessionFile: wrongVersion }).getState(),
      /unsupported API version/,
    )
  } finally {
    await work.cleanup()
  }
})

test('API error responses keep the server message and status', async () => {
  const work = await makeCase()
  let server
  try {
    server = await startServer(() => ({
      status: 409,
      body: { ok: false, error: { code: 'GAME_ERROR', message: 'The AI companion has not joined yet.' } },
    }))
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    const service = new AdventureHttpService({ sessionFile })
    await assert.rejects(
      () => service.getState(),
      (error) => {
        assert.equal(error.message, 'The AI companion has not joined yet.')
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
  const server = await startServer(() => ({ body: { ok: true, state: sampleState() } }))
  try {
    const sessionFile = join(work.dir, 'session.json')
    await writeSession(sessionFile, { port: server.port })
    await server.close()
    const service = new AdventureHttpService({ sessionFile, timeoutMs: 2000 })
    await assert.rejects(() => service.getState(), /Cannot reach the Adventure game/)
  } finally {
    await work.cleanup()
  }
})
