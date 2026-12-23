import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { apply } from '../index.js'
import { readBindings } from '../lib/adventure-binding-store.js'
import { readAccountCredential } from '../lib/adventure-account-store.js'
import { WIRE_CONTENT_TYPE } from '../lib/wire.js'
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

class FakeHost {
  constructor() {
    this.tools = new Map()
    this.listeners = new Map()
    this.promptSections = []
    this.agents = new Map()
    this.disposers = []
    this.subagents = undefined
    this.ctx = {
      tools: {
        register: (definition) => {
          this.tools.set(definition.name, definition)
          return () => this.tools.delete(definition.name)
        },
      },
      agents: {
        get: (id) => this.agents.get(id),
        list: () => [...this.agents.values()],
        withoutInitiator: (fn) => fn(),
      },
      systemPrompt: {
        section: (section) => {
          this.promptSections.push(section)
          return () => {
            const index = this.promptSections.indexOf(section)
            if (index >= 0) this.promptSections.splice(index, 1)
          }
        },
      },
      on: (event, listener) => {
        const list = this.listeners.get(event) || []
        list.push(listener)
        this.listeners.set(event, list)
        return () => {
          const remaining = (this.listeners.get(event) || []).filter((item) => item !== listener)
          this.listeners.set(event, remaining)
        }
      },
      effect: (fn) => {
        const dispose = fn()
        if (typeof dispose === 'function') this.disposers.push(dispose)
        return dispose
      },
      get: (name) => (name === 'subagents' ? this.subagents : undefined),
    }
  }

  addAgent(id) {
    const agent = {
      id,
      inbox: {
        nextTurn: [],
        remove(messageId) {
          const index = this.nextTurn.findIndex((message) => message.id === messageId)
          if (index >= 0) this.nextTurn.splice(index, 1)
        },
      },
      followups: [],
      followup(message) {
        this.followups.push(message)
      },
    }
    this.agents.set(id, agent)
    return agent
  }

  emit(event, payload) {
    return Promise.all((this.listeners.get(event) || []).map((listener) => listener(payload)))
  }

  async createAgent(id) {
    const agent = this.addAgent(id)
    await this.emit('agent/created', { agent })
    return agent
  }

  async disposeAgent(id) {
    const agent = this.agents.get(id)
    if (!agent) return
    await this.emit('agent/disposed', { agent })
    this.agents.delete(id)
  }

  callTool(name, args, agentId) {
    const tool = this.tools.get(name)
    if (!tool) throw new Error(`missing tool ${name}`)
    return tool.execute(args, {
      agent: { id: agentId },
      signal: new AbortController().signal,
    })
  }

  promptFor(agentId) {
    const agent = this.agents.get(agentId) || { id: agentId }
    return this.promptSections.at(-1)?.text({ agent }) || ''
  }

  dispose() {
    for (const dispose of [...this.disposers].reverse()) {
      try {
        dispose()
      } catch (error) {
        // The test is already tearing down; keep closing other resources.
      }
    }
  }
}

async function waitFor(check, { timeout = 3000, interval = 10 } = {}) {
  const deadline = Date.now() + timeout
  let lastError
  while (Date.now() < deadline) {
    try {
      const value = await check()
      if (value) return value
    } catch (error) {
      lastError = error
    }
    await new Promise((resolve) => setTimeout(resolve, interval))
  }
  throw new Error(`Timed out waiting for condition${lastError ? `: ${lastError.message}` : ''}`)
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function accountFileOf(instance) {
  return join(instance.work.dir, 'account.json')
}

function bindingFileOf(instance) {
  return join(instance.work.dir, 'binding.json')
}

async function setupPlugin({
  heartbeatIntervalMs = 30,
  presenceGraceMs = 5000,
  resumeHook = null,
} = {}) {
  const work = await makeCase()
  const fixture = makeStatefulHandler({ presenceGraceMs, resumeHook })
  const server = await startServer(fixture.handler)
  const paths = {
    sessionFile: join(work.dir, 'session.json'),
    fallbackSessionFiles: [],
    bindingFile: join(work.dir, 'binding.json'),
    policyFile: join(work.dir, 'event-policy.json'),
    accountFile: join(work.dir, 'account.json'),
    eventLogDir: join(work.dir, 'event-log'),
  }
  await writeSession(paths.sessionFile, { port: server.port })
  const host = new FakeHost()
  apply(host.ctx, { ...paths, heartbeatIntervalMs })
  const instance = {
    work, server, state: fixture.state, host, paths,
    closed: false,
    async close() {
      if (instance.closed) return
      instance.closed = true
      host.dispose()
      await server.close()
      await work.cleanup()
    },
  }
  return instance
}

test('unauthenticated tools never create a role; register stores only the resume token and binds one actor', async () => {
  const instance = await setupPlugin()
  const { host, state, server } = instance
  try {
    await host.createAgent('agent-1')
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-1'),
      /adventure_login/,
    )
    assert.equal(state.accounts.size, 0)
    assert.equal(state.actorSeq, 0)
    assert.equal(state.controllerClaimRequests, 0)
    assert.equal(server.requests.length, 0, 'no credentials means no account or controller request')

    const result = await host.callTool('adventure_login', {
      name: 'TestAI',
      password: 'secret-password',
      joinCode: JOIN_CODE,
    }, 'agent-1')
    assert.match(result.text, /^Registered account "TestAI" and created its AI character "TestAI"/)
    assert.match(result.text, /Adventure world "mock world" \[worldId world-3\]/)
    assert.equal(state.accounts.size, 1)
    assert.equal(state.actorSeq, 1)
    assert.equal(state.controllerClaimRequests, 0)
    assert.equal(server.requests.filter((r) => r.url === '/api/controllers').length, 0)

    const account = state.accounts.get('testai')
    assert.equal(account.actor.actorId, 'ai-1')
    const credential = readAccountCredential(accountFileOf(instance))
    assert.equal(credential.resumeToken, account.resumeToken)
    assert.equal(credential.accountName, 'TestAI')
    assert.equal(credential.actorId, 'ai-1')
    assert.equal(credential.worldId, WORLD_ID)
    const credentialText = await readFile(accountFileOf(instance), 'utf8')
    assert.equal(credentialText.includes('secret-password'), false)
    assert.equal(credentialText.includes('password'), false)

    assert.deepEqual(readBindings(bindingFileOf(instance)), {
      'agent-1': { worldId: WORLD_ID, actorId: 'ai-1' },
    })
    assert.match(host.promptFor('agent-1'), /signed in as "TestAI", character "TestAI" in world "mock world"/)
    assert.match(host.promptFor('agent-1'), /heartbeats/)

    const got = await host.callTool('adventure_get_state', {}, 'agent-1')
    assert.match(got.text, /You \(TestAI, ai, id ai-1\)/)
    await waitFor(() => state.heartbeatRequests > 0)
    assert.ok(state.heartbeatRequests > 0)
  } finally {
    await instance.close()
  }
})

test('password login rotates the stored token; a new conversation auto-resumes once and the old one does not fight back', async () => {
  const instance = await setupPlugin()
  const { host, state, server } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const firstToken = readAccountCredential(accountFileOf(instance)).resumeToken
    assert.equal(firstToken, state.accounts.get('testai').resumeToken)

    const login = await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password',
    }, 'agent-1')
    assert.match(login.text, /^Logged in as account "TestAI"/)
    const secondToken = readAccountCredential(accountFileOf(instance)).resumeToken
    assert.notEqual(secondToken, firstToken)
    assert.equal(secondToken, state.accounts.get('testai').resumeToken)
    assert.equal(state.accounts.get('testai').resumeRevision, 2)
    assert.equal(state.actorSeq, 1)

    const resumesBefore = state.resumeRequests
    await host.createAgent('agent-2')
    await waitFor(() => readBindings(bindingFileOf(instance))['agent-2'])
    await waitFor(() => state.resumeRequests > resumesBefore)
    assert.equal(state.accounts.get('testai').resumeToken, secondToken, 'resume keeps the resume token')
    assert.equal(readAccountCredential(accountFileOf(instance)).resumeToken, secondToken)
    assert.equal(state.actorSeq, 1)
    assert.equal(state.accounts.size, 1)
    assert.deepEqual(readBindings(bindingFileOf(instance))['agent-2'], {
      worldId: WORLD_ID, actorId: 'ai-1',
    })
    assert.match(host.promptFor('agent-2'), /signed in as "TestAI"/)

    const live = await host.callTool('adventure_get_state', {}, 'agent-2')
    assert.match(live.text, /You \(TestAI, ai, id ai-1\)/)

    const resumesAfterTakeover = state.resumeRequests
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-1'),
      /Another DSH conversation|adventure_login/,
    )
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-1'),
      /Another DSH conversation|adventure_login/,
    )
    await sleep(150)
    assert.equal(
      state.resumeRequests,
      resumesAfterTakeover,
      'the old conversation does not automatically steal the controller back',
    )
    assert.match(host.promptFor('agent-1'), /Another DSH conversation/)

    // Once the new conversation is disposed, an explicit tool call in the old
    // conversation may resume again. That is a single recovery, not a fight loop.
    await host.disposeAgent('agent-2')
    const recovered = await host.callTool('adventure_get_state', {}, 'agent-1')
    assert.match(recovered.text, /You \(TestAI, ai, id ai-1\)/)
    assert.equal(state.resumeRequests, resumesAfterTakeover + 1)
    assert.equal(state.actorSeq, 1)
    assert.equal(server.requests.filter((r) => r.url === '/api/controllers').length, 0)
  } finally {
    await instance.close()
  }
})

test('a heartbeat overtaken by a deliberate takeover is not left blocked after the new conversation closes', async () => {
  let releaseResume
  let resumeEnteredResolve
  let holdResume = true
  const resumeEntered = new Promise((resolve) => {
    resumeEnteredResolve = resolve
  })
  const resumeGate = new Promise((resolve) => {
    releaseResume = resolve
  })
  const instance = await setupPlugin({
    heartbeatIntervalMs: 20,
    resumeHook: async () => {
      if (!holdResume) return
      holdResume = false
      resumeEnteredResolve()
      await resumeGate
    },
  })
  const { host, state } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const resumesBefore = state.resumeRequests
    await host.createAgent('agent-2')
    await resumeEntered

    // The server has already rotated the controller, but the new
    // conversation's resume response is still being held. The old
    // conversation's next heartbeat must observe the 401 during this window,
    // before retireOtherControllers() runs.
    const beatsAfterRotate = state.heartbeatRequests
    await waitFor(() => state.heartbeatRequests >= beatsAfterRotate + 1)
    await sleep(80)
    releaseResume()
    await waitFor(() => readBindings(bindingFileOf(instance))['agent-2'])

    await host.disposeAgent('agent-2')
    const recovered = await host.callTool('adventure_get_state', {}, 'agent-1')
    assert.match(recovered.text, /You \(TestAI, ai, id ai-1\)/)
    assert.equal(state.resumeRequests, resumesBefore + 2)
  } finally {
    releaseResume?.()
    await instance.close()
  }
})

test('delegated subagents never auto-resume or use the root conversation account', async () => {
  const instance = await setupPlugin({ heartbeatIntervalMs: 30 })
  const { host, state } = instance
  try {
    await host.createAgent('agent-root')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-root')
    const account = state.accounts.get('testai')
    const rootAgent = host.agents.get('agent-root')
    host.subagents = {
      rootOf(agent) {
        if (agent.id === 'agent-root') return rootAgent
        if (agent.id === 'agent-sub-unauthorized') {
          throw Object.assign(new Error('not a root'), { code: 'UNAUTHORIZED' })
        }
        if (agent.id === 'agent-sub-returned-root') return rootAgent
        return agent
      },
    }
    const resumeRequests = state.resumeRequests
    const controllerToken = account.controllerToken
    const resumeToken = account.resumeToken
    const actorSeq = state.actorSeq
    const claims = state.controllerClaimRequests

    await host.createAgent('agent-sub-unauthorized')
    await host.createAgent('agent-sub-returned-root')
    await sleep(150)

    for (const subagentId of ['agent-sub-unauthorized', 'agent-sub-returned-root']) {
      assert.equal(readBindings(bindingFileOf(instance))[subagentId], undefined)
      await assert.rejects(
        host.callTool('adventure_get_state', {}, subagentId),
        /top-level conversation|delegated agent/,
      )
      await assert.rejects(
        host.callTool('adventure_login', { name: 'TestAI', password: 'secret-password' }, subagentId),
        /top-level conversation|delegated agent/,
      )
      await assert.rejects(
        host.callTool('adventure_logout', {}, subagentId),
        /top-level conversation|delegated agent/,
      )
      assert.match(host.promptFor(subagentId), /Adventure account \(main conversation only\)/)
      assert.match(host.promptFor(subagentId), /must not call adventure_login, adventure_logout/)
    }

    await sleep(100)
    assert.equal(state.resumeRequests, resumeRequests, 'subagent creation does not resume the saved account')
    assert.equal(account.controllerToken, controllerToken, 'the root controller is not replaced')
    assert.equal(account.resumeToken, resumeToken, 'subagent login attempts do not rotate the token')
    assert.equal(account.online, true)
    assert.equal(state.actorSeq, actorSeq)
    assert.equal(state.controllerClaimRequests, claims)
    assert.equal(readBindings(bindingFileOf(instance))['agent-sub-unauthorized'], undefined)
    assert.equal(readBindings(bindingFileOf(instance))['agent-sub-returned-root'], undefined)

    const root = await host.callTool('adventure_get_state', {}, 'agent-root')
    assert.match(root.text, /You \(TestAI, ai, id ai-1\)/)
    await waitFor(() => state.heartbeatRequests > 0)
  } finally {
    await instance.close()
  }
})

test('heartbeat stops on agent dispose, the server hides after grace, and a new conversation resumes the same actor', async () => {
  const instance = await setupPlugin({ presenceGraceMs: 150, heartbeatIntervalMs: 30 })
  const { host, state, server } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const account = state.accounts.get('testai')
    await waitFor(() => state.heartbeatRequests > 0)
    assert.equal(account.online, true)
    const beatsBefore = state.heartbeatRequests
    await sleep(120)
    assert.ok(state.heartbeatRequests > beatsBefore, 'heartbeats run while the watcher is alive')

    await host.disposeAgent('agent-1')
    // Let a request that was already in flight when dispose ran settle; no new
    // request should be dispatched after that.
    await sleep(80)
    const beatsAtDispose = state.heartbeatRequests
    await sleep(320)
    assert.equal(state.heartbeatRequests, beatsAtDispose, 'no timer or request survives agent disposal')
    // Any API request expires presence; host reads do not refresh an account.
    await fetch(`http://127.0.0.1:${server.port}/api/world`, {
      headers: { Authorization: `Bearer ${HOST_TOKEN}`, Accept: WIRE_CONTENT_TYPE },
    })
    assert.equal(account.online, false, 'the server hides the character after the grace period')
    assert.equal(readAccountCredential(accountFileOf(instance)).resumeToken, account.resumeToken)
    assert.deepEqual(readBindings(bindingFileOf(instance))['agent-1'], {
      worldId: WORLD_ID, actorId: 'ai-1',
    })

    const resumesBefore = state.resumeRequests
    await host.createAgent('agent-2')
    await waitFor(() => state.resumeRequests > resumesBefore)
    await waitFor(() => account.online === true)
    assert.equal(account.actor.actorId, 'ai-1')
    assert.equal(state.actorSeq, 1)
    const after = await host.callTool('adventure_get_state', {}, 'agent-2')
    assert.match(after.text, /You \(TestAI, ai, id ai-1\)/)
  } finally {
    await instance.close()
  }
})

test('a controller revoked without a server restart stops the heartbeat and does not auto-resume', async () => {
  const instance = await setupPlugin({ heartbeatIntervalMs: 30 })
  const { host, state } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const account = state.accounts.get('testai')
    await waitFor(() => state.heartbeatRequests > 0)
    const resumesBefore = state.resumeRequests
    // The server no longer accepts our controller token, but the game process
    // did not restart and this plugin has no other live holder to defer to.
    account.controllerToken = 'revoked-controller-token'
    await waitFor(() => /heartbeat failed/i.test(host.promptFor('agent-1')))
    const heartbeatsAtFailure = state.heartbeatRequests
    await sleep(200)
    assert.equal(state.heartbeatRequests, heartbeatsAtFailure, 'the failed heartbeat loop stops')
    assert.equal(state.resumeRequests, resumesBefore, 'no automatic resume without a restart or new conversation')
    assert.match(host.promptFor('agent-1'), /adventure_login/)
    assert.equal(state.actorSeq, 1)

    const relogin = await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password',
    }, 'agent-1')
    assert.match(relogin.text, /^Logged in as account "TestAI"/)
    const afterLogin = await host.callTool('adventure_get_state', {}, 'agent-1')
    assert.match(afterLogin.text, /You \(TestAI, ai, id ai-1\)/)
  } finally {
    await instance.close()
  }
})

test('adventure_logout clears the credential immediately and a later conversation creates no role', async () => {
  const instance = await setupPlugin()
  const { host, state, server } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const account = state.accounts.get('testai')
    const oldToken = account.resumeToken

    const result = await host.callTool('adventure_logout', {}, 'agent-1')
    assert.match(result.text, /Logged out of Adventure/)
    assert.equal(readAccountCredential(accountFileOf(instance)), null)
    assert.equal(account.online, false)
    assert.equal(account.resumeToken, null)
    assert.equal(account.controllerToken, null)
    assert.notEqual(account.resumeToken, oldToken)
    assert.match(host.promptFor('agent-1'), /old actor binding/)
    assert.match(host.promptFor('agent-1'), /logged out/)
    const again = await host.callTool('adventure_logout', {}, 'agent-1')
    assert.match(again.text, /nothing to log out/)

    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-1'),
      /adventure_login/,
    )
    const resumesBefore = state.resumeRequests
    const claimsBefore = state.controllerClaimRequests
    await host.createAgent('agent-2')
    await sleep(150)
    assert.equal(state.resumeRequests, resumesBefore)
    assert.equal(state.controllerClaimRequests, claimsBefore)
    assert.equal(state.actorSeq, 1)
    assert.equal(state.accounts.size, 1)
    assert.equal(server.requests.filter((r) => r.url === '/api/controllers').length, 0)
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-2'),
      /adventure_login/,
    )
  } finally {
    await instance.close()
  }
})

test('an invalid saved resume token is cleared without creating a character or retrying forever', async () => {
  const instance = await setupPlugin()
  const { host, state } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const resumesBefore = state.resumeRequests
    // The token was revoked/replaced outside this plugin (password login or logout).
    state.accounts.get('testai').resumeToken = 'rotated-elsewhere'

    await host.createAgent('agent-2')
    await waitFor(() => readAccountCredential(accountFileOf(instance)) === null)
    await waitFor(() => state.resumeRequests > resumesBefore)
    const resumesAfterFailure = state.resumeRequests
    await sleep(150)
    assert.equal(state.resumeRequests, resumesAfterFailure, 'an invalid token is not retried in a loop')
    assert.equal(readBindings(bindingFileOf(instance))['agent-2'], undefined)
    assert.equal(state.actorSeq, 1)
    assert.equal(state.accounts.size, 1)
    assert.match(host.promptFor('agent-2'), /INVALID_RESUME_TOKEN|adventure_login/)
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-2'),
      /INVALID_RESUME_TOKEN|adventure_login/,
    )
    assert.equal(state.resumeRequests, resumesAfterFailure)
  } finally {
    await instance.close()
  }
})

test('the same world restart auto-resumes the saved account once and keeps the same actor', async () => {
  const instance = await setupPlugin({ heartbeatIntervalMs: 200, presenceGraceMs: 5000 })
  const { host, state, paths, server } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const account = state.accounts.get('testai')
    const token = account.resumeToken
    const resumesBefore = state.resumeRequests

    // Restart: controller tokens disappear, account characters start hidden,
    // the saved resume token/actor survive, and the session reports a new start.
    account.controllerToken = null
    account.controllerId = null
    account.online = false
    account.lastSeen = null
    await writeSession(paths.sessionFile, { port: server.port, startedAt: STARTED_AT + 1 })

    await waitFor(() => state.resumeRequests > resumesBefore, { timeout: 3000 })
    await waitFor(() => account.online === true)
    assert.equal(state.resumeRequests, resumesBefore + 1)
    assert.equal(account.resumeToken, token, 'restart resume keeps the same resume token')
    assert.equal(readAccountCredential(accountFileOf(instance)).resumeToken, token)
    assert.equal(state.actorSeq, 1)
    assert.equal(state.accounts.size, 1)
    assert.equal(account.actor.actorId, 'ai-1')
    assert.deepEqual(readBindings(bindingFileOf(instance))['agent-1'], {
      worldId: WORLD_ID, actorId: 'ai-1',
    })
    const got = await host.callTool('adventure_get_state', {}, 'agent-1')
    assert.match(got.text, /You \(TestAI, ai, id ai-1\)/)
    await sleep(350)
    assert.equal(state.resumeRequests, resumesBefore + 1, 'restart recovery is one-shot, not a loop')
  } finally {
    await instance.close()
  }
})

test('a saved credential for another world is reported and never creates or resumes a new actor there', async () => {
  const instance = await setupPlugin({ heartbeatIntervalMs: 1000 })
  const { host, state, paths } = instance
  try {
    await host.createAgent('agent-1')
    await host.callTool('adventure_login', {
      name: 'TestAI', password: 'secret-password', joinCode: JOIN_CODE,
    }, 'agent-1')
    const account = state.accounts.get('testai')
    const token = account.resumeToken
    const resumesBefore = state.resumeRequests
    const claimsBefore = state.controllerClaimRequests

    await writeSession(paths.sessionFile, {
      port: instance.server.port,
      startedAt: STARTED_AT + 1,
      worldId: 'world-other',
      worldName: 'Other World',
    })
    await host.createAgent('agent-2')
    await sleep(150)
    assert.equal(state.resumeRequests, resumesBefore, 'the other-world credential is not sent to resume')
    assert.equal(state.controllerClaimRequests, claimsBefore)
    assert.equal(state.actorSeq, 1)
    assert.equal(readAccountCredential(accountFileOf(instance)).resumeToken, token)
    assert.match(host.promptFor('agent-2'), /belongs to world "mock world" \(world-3\)/)
    assert.match(host.promptFor('agent-2'), /running world is "Other World" \(world-other\)/)
    await assert.rejects(
      host.callTool('adventure_get_state', {}, 'agent-2'),
      /belongs to world|adventure_login/,
    )
  } finally {
    await instance.close()
  }
})
