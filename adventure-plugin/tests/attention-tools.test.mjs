import test from 'node:test'
import assert from 'node:assert/strict'
import { AdventureEventLogStore } from '../lib/adventure-event-log.js'
import { defineAdventureTools, ADVENTURE_TOOL_NAMES } from '../lib/adventure-tools.js'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import { buildControlPrompt } from '../lib/adventure-prompt.js'

const BINDING = { worldId: 'world-7', actorId: 'ai-1' }

let fingerprintCounter = 0
function nextFingerprint() {
  fingerprintCounter += 1
  return `fp-${fingerprintCounter}`
}

function seed(store, overrides = {}) {
  return store.append(BINDING, {
    time: 1000,
    revision: 7,
    type: 'actor_entered',
    fingerprint: nextFingerprint(),
    payload: {
      actorId: 'human-1',
      actor: { actorId: 'human-1', kind: 'human', name: 'Human', x: 2, y: 0 },
      from: { x: 5, y: 0 },
      to: { x: 2, y: 0 },
      insideBefore: false,
      insideAfter: true,
      appeared: false,
      disappeared: false,
    },
    self: { actorId: 'ai-1', x: 1, y: 0 },
    level: 2,
    levelSource: 'legacy_rule',
    ruleId: null,
    ruleIndex: null,
    duplicateOf: null,
    handling: 'notify',
    script: null,
    ...overrides,
  })
}

function makeHarness({ withEventLog = true } = {}) {
  const harness = {
    store: new AdventureEventLogStore(),
    policy: defaultPolicy(),
    patches: [],
    controllerOk: true,
    agentId: 'test-agent',
    binding: { ...BINDING },
  }
  harness.boundService = {
    async getState() {
      throw new Error('not used by these tools')
    },
    async move() {
      throw new Error('not used by these tools')
    },
    async say() {
      throw new Error('not used by these tools')
    },
  }
  harness.eventPolicy = {
    getPolicy: () => harness.policy,
    updatePolicy: (_agentId, patch) => {
      harness.patches.push(patch)
      harness.policy = applyPolicyPatch(harness.policy, patch)
      // Mirror index.js: apply the per-binding retention immediately.
      if (harness.binding) {
        harness.store.setRetention(harness.binding, harness.policy.retentionMaxEvents)
      }
      return harness.policy
    },
    isController: () => harness.controllerOk,
  }
  const deps = {
    service: {},
    getServiceFor: () => harness.boundService,
    getBinding: (agentId) => (agentId === harness.agentId ? harness.binding : null),
    joinAgent: async () => ({ created: false, state: {} }),
    observeState: () => {},
    eventPolicy: harness.eventPolicy,
  }
  if (withEventLog) deps.eventLog = harness.store
  harness.tools = new Map(
    defineAdventureTools(deps).map((tool) => [tool.name, tool]),
  )
  return harness
}

async function callTool(harness, name, args = {}, agentId = harness.agentId) {
  const tool = harness.tools.get(name)
  if (!tool) throw new Error(`missing tool ${name}`)
  const exec = { signal: new AbortController().signal }
  if (agentId) exec.agent = { id: agentId }
  return tool.execute(args, exec)
}

test('adventure_events is registered and descriptions/prompt teach the attention model', () => {
  assert.ok(ADVENTURE_TOOL_NAMES.includes('adventure_events'))
  const harness = makeHarness()
  assert.deepEqual([...harness.tools.keys()], [...ADVENTURE_TOOL_NAMES])
  const eventsTool = harness.tools.get('adventure_events')
  assert.match(eventsTool.description, /persistent Adventure event log/)
  assert.match(eventsTool.description, /including low, silent, ignored, cooldown-suppressed and duplicate events/)
  assert.match(eventsTool.description, /before attention filtering/)
  assert.match(eventsTool.description, /setLevel/)
  assert.match(eventsTool.description, /does not replay scripts\/actions or notify again/)
  assert.match(eventsTool.description, /not backfilled while the plugin is not running/)

  const policyTool = harness.tools.get('adventure_event_policy')
  assert.match(policyTool.description, /attentionRules/)
  assert.match(policyTool.description, /4=special/)
  assert.match(policyTool.description, /retentionMaxEvents/)
  assert.match(policyTool.description, /level < wakeAt/)
  assert.match(policyTool.description, /NOT run/)

  const prompt = buildControlPrompt(harness.policy, harness.binding)
  assert.match(prompt, /adventure_events/)
  assert.match(prompt, /EVERY semantic watcher event is written/)
  assert.match(prompt, /attentionRules are checked first/)
  assert.match(prompt, /4 special/)
  assert.match(prompt, /Do not raise every event to high/)
  assert.match(prompt, /timer\/schedule or an explicit adventure_events query/)
  assert.match(prompt, /eventId\+setLevel overrides only that stored record/)
  assert.match(prompt, /Current policy: wakeAt=2;/)
})

test('adventure_events lists all levels newest-first with filters and paging', async () => {
  const harness = makeHarness()
  const store = harness.store
  seed(store, { type: 'actor_entered', level: 2, time: 1001 }) // 1
  seed(store, { type: 'actor_moved', level: 1, handling: 'ignore', time: 1002 }) // 2
  seed(store, {
    type: 'actor_moved', level: 1, duplicateOf: 2, handling: 'duplicate', time: 1003,
  }) // 3
  seed(store, {
    type: 'terrain_changed', level: 4, levelSource: 'attention_rule', ruleId: 'special',
    ruleIndex: 0, handling: 'notify', time: 1004,
    payload: {
      terrainChanges: [
        { x: 2, y: 1, from: { tile: 1, walkable: true }, to: { tile: 2, walkable: true } },
      ],
    },
  }) // 4
  seed(store, {
    type: 'actor_left', level: 0, handling: 'ignore', time: 1005,
    script: { ran: true, actions: [{ type: 'say', ok: false, error: 'boom' }] },
  }) // 5

  const all = await callTool(harness, 'adventure_events')
  assert.match(all.text, /showing 5 of 5 matching events \(newest first; 5 stored; limit 20\)/)
  const allLines = all.text.split('\n').filter((line) => line.startsWith('- '))
  assert.equal(allLines.length, 5)
  assert.match(allLines[0], /^\- eventId=5 type=actor_left level=0 \(silent\)/)
  assert.match(allLines[1], /^\- eventId=4 type=terrain_changed level=4 \(special\) source=attention_rule/)
  assert.match(allLines[2], /duplicateOf=#2/)
  assert.match(allLines[2], /level=1 \(low\)/)
  assert.match(allLines[3], /eventId=2 type=actor_moved level=1 \(low\) .*handling=ignore/)
  assert.match(allLines[3], /eventId=2 type=actor_moved level=1 \(low\)/)
  assert.match(allLines[4], /eventId=1 type=actor_entered level=2 \(normal\)/)
  assert.match(allLines[0], /script=\[say=FAILED\(boom\)\]/)
  assert.match(all.text, /All attention levels are included/)
  assert.match(all.text, /ignored, cooldown-suppressed and duplicate/)

  const page = await callTool(harness, 'adventure_events', { limit: 2 })
  assert.match(page.text, /showing 2 of 5 matching events/)
  const pageLines = page.text.split('\n').filter((line) => line.startsWith('- '))
  assert.deepEqual(pageLines.map((line) => line.match(/eventId=(\d+)/)[1]), ['5', '4'])
  assert.match(page.text, /pass beforeId=4 to page to older records/)

  const before = await callTool(harness, 'adventure_events', { beforeId: 4 })
  assert.deepEqual(
    before.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['3', '2', '1'],
  )
  const after = await callTool(harness, 'adventure_events', { afterId: 3 })
  assert.deepEqual(
    after.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['5', '4'],
  )
  const moved = await callTool(harness, 'adventure_events', { type: 'actor_moved' })
  assert.deepEqual(
    moved.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['3', '2'],
  )
  const noDuplicates = await callTool(harness, 'adventure_events', {
    type: 'actor_moved', includeDuplicates: false,
  })
  assert.deepEqual(
    noDuplicates.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['2'],
  )
  const levels = await callTool(harness, 'adventure_events', { minLevel: 2, maxLevel: 3 })
  assert.deepEqual(
    levels.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['1'],
  )
  const special = await callTool(harness, 'adventure_events', { minLevel: 4 })
  assert.deepEqual(
    special.text.split('\n').filter((line) => line.startsWith('- ')).map((line) => line.match(/eventId=(\d+)/)[1]),
    ['4'],
  )
  const none = await callTool(harness, 'adventure_events', { type: 'actor_entered', minLevel: 4 })
  assert.match(none.text, /\(no events matched\)/)
  const one = await callTool(harness, 'adventure_events', { eventId: 2 })
  assert.match(one.text, /^\- eventId=2 type=actor_moved level=1 \(low\)/)
})

test('adventure_events validates arguments and binding/controller constraints', async () => {
  const harness = makeHarness()
  seed(harness.store, {})
  const invalid = [
    [{ limit: 0 }, /limit must be between 1 and 100/],
    [{ limit: 101 }, /limit must be between 1 and 100/],
    [{ limit: 1.5 }, /limit must be an integer/],
    [{ beforeId: 0 }, /beforeId must be between/],
    [{ afterId: -1 }, /afterId must be between/],
    [{ minLevel: 5 }, /minLevel must be between 0 and 4/],
    [{ maxLevel: 5 }, /maxLevel must be between 0 and 4/],
    [{ minLevel: 3, maxLevel: 2 }, /minLevel must not be greater than maxLevel/],
    [{ type: 'bogus' }, /type must be one of/],
    [{ includeDuplicates: 'yes' }, /includeDuplicates must be a boolean/],
    [{ bogus: 1 }, /unknown parameter "bogus"/],
    [{ setLevel: 2 }, /setLevel requires eventId/],
    [{ eventId: 1, setLevel: 5 }, /setLevel must be between 0 and 4/],
    [{ eventId: 1, limit: 5 }, /eventId cannot be combined with query filters: limit/],
  ]
  for (const [args, pattern] of invalid) {
    await assert.rejects(() => callTool(harness, 'adventure_events', args), pattern)
  }
  await assert.rejects(
    () => callTool(harness, 'adventure_events', { eventId: 999 }),
    /Event #999 was not found/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_events', { eventId: 999, setLevel: 2 }),
    /Event #999 was not found/,
  )

  harness.binding = null
  await assert.rejects(() => callTool(harness, 'adventure_events'), /not bound to an actor/)
  harness.binding = { ...BINDING }
  harness.controllerOk = false
  await assert.rejects(() => callTool(harness, 'adventure_events'), /not in the running world/)
  harness.controllerOk = true

  const withoutLog = makeHarness({ withEventLog: false })
  await assert.rejects(
    () => callTool(withoutLog, 'adventure_events'),
    /event log is not available/i,
  )
})

test('adventure_events setLevel overrides only that log record and reports no replay/wake', async () => {
  const harness = makeHarness()
  seed(harness.store) // 1: entered L2
  seed(harness.store, { type: 'actor_moved', level: 1 }) // 2
  const before = harness.store.query(BINDING, { limit: 100 }).events
  const targetBefore = before.find((event) => event.eventId === 2)
  const otherBefore = before.find((event) => event.eventId === 1)

  const result = await callTool(harness, 'adventure_events', { eventId: 2, setLevel: 4 })
  assert.match(result.text, /Overrode the log record for eventId=2 to level 4 \(special\), source=override/)
  assert.match(result.text, /only changed that log record: no script\/action was replayed and no new notification was sent/)
  assert.match(result.text, /add or edit an attentionRule/)
  assert.match(result.text, /eventId=2 type=actor_moved level=4 \(special\) source=override/)
  const updated = harness.store.get(BINDING, 2)
  assert.equal(updated.level, 4)
  assert.equal(updated.levelSource, 'override')
  assert.equal(updated.originalLevel, 1)
  assert.equal(updated.originalLevelSource, 'legacy_rule')
  assert.deepEqual(updated.script, targetBefore.script)
  assert.deepEqual(updated.payload, targetBefore.payload)
  assert.deepEqual(harness.store.get(BINDING, 1), otherBefore)
  assert.equal(harness.store.get(BINDING, 1).level, 2)

  // The override did not run through policy updates or the policy tool.
  assert.equal(harness.patches.length, 0)
  const again = await callTool(harness, 'adventure_events', { eventId: 2, setLevel: 1 })
  assert.match(again.text, /to level 1 \(low\)/)
  assert.equal(harness.store.get(BINDING, 2).level, 1)
  assert.equal(harness.store.get(BINDING, 2).originalLevel, 1)
  const queried = await callTool(harness, 'adventure_events', { minLevel: 4 })
  assert.match(queried.text, /\(no events matched\)/)
})

test('adventure_event_policy sets attentionRules/retention and still supports legacy patches/reset', async () => {
  const harness = makeHarness()
  const updated = await callTool(harness, 'adventure_event_policy', {
    retentionMaxEvents: 75,
    attentionRules: [
      {
        id: 'blossom',
        when: { types: ['terrain_changed'], terrainChange: 'appearance' },
        level: 1,
        script: ['interact'],
        cooldownMs: 2000,
      },
    ],
  })
  assert.match(updated.text, /^Updated the Adventure event policy\./)
  assert.match(updated.text, /retentionMaxEvents=75 \(50-5000\)/)
  assert.match(updated.text, /attentionRules \(1; evaluated first, first match wins\):/)
  assert.match(updated.text, /attention\[0\] id=blossom: when types=terrain_changed & terrainChange=appearance -> level=1, script=\[interact\], cooldownMs=2000/)
  assert.equal(harness.policy.retentionMaxEvents, 75)
  assert.equal(harness.policy.attentionRules.length, 1)
  const lastPatch = harness.patches.at(-1)
  assert.equal(lastPatch.retentionMaxEvents, 75)
  assert.equal(lastPatch.attentionRules.length, 1)
  assert.equal(lastPatch.attentionRules[0].id, 'blossom')
  assert.equal(harness.policy.events.terrain_changed.level, 1)

  const read = await callTool(harness, 'adventure_event_policy')
  assert.match(read.text, /^Adventure event policy:/)
  assert.match(read.text, /attention levels: 0=silent, 1=low, 2=normal, 3=high, 4=special/)
  assert.match(read.text, /attentionRules \(1;/)

  // Legacy partial patches still work alongside attention fields.
  const legacy = await callTool(harness, 'adventure_event_policy', {
    wakeAt: 1,
    rules: { actor_entered: { level: 3, action: 'notify' } },
  })
  assert.match(legacy.text, /wakeAt=1/)
  assert.match(legacy.text, /actor_entered: level=3, action=notify/)
  assert.equal(harness.policy.attentionRules.length, 1, 'legacy rules patch must not clear attentionRules')

  const reset = await callTool(harness, 'adventure_event_policy', { reset: true })
  assert.match(reset.text, /wakeAt=2/)
  assert.match(reset.text, /retentionMaxEvents=500/)
  assert.match(reset.text, /attentionRules \(1;/)
  assert.match(reset.text, /id=default-human-dialogue: when types=actor_said & actorKinds=human -> level=2/)
  assert.match(reset.text, /actor_said: level=1, action=default/)
  assert.equal(harness.policy.attentionRules.length, 1)
  assert.equal(harness.policy.attentionRules[0].id, 'default-human-dialogue')
  assert.equal(harness.policy.retentionMaxEvents, 500)
  assert.equal(harness.policy.events.terrain_changed.level, 1)
  assert.equal(harness.policy.events.actor_said.level, 1)

  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { attentionRules: {} }),
    /attentionRules must be an array/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { retentionMaxEvents: 49 }),
    /between 50 and 5000/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { attentionRules: [{ when: {}, level: 4, script: ['dance'] }] }),
    /must be one of/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy', { bogus: true }),
    /unknown parameter "bogus"/,
  )
  harness.binding = null
  await assert.rejects(
    () => callTool(harness, 'adventure_event_policy'),
    /not bound to an actor/,
  )
})

test('adventure_event_policy retentionMaxEvents trims this binding log immediately', async () => {
  const harness = makeHarness()
  for (let index = 0; index < 80; index += 1) seed(harness.store)
  assert.equal(harness.store.query(BINDING, { limit: 100 }).totalInLog, 80)
  const result = await callTool(harness, 'adventure_event_policy', { retentionMaxEvents: 50 })
  assert.match(result.text, /retentionMaxEvents=50/)
  const after = harness.store.query(BINDING, { limit: 100 })
  assert.equal(after.totalInLog, 50)
  assert.equal(after.events[0].eventId, 80)
  assert.equal(after.events[49].eventId, 31)
  // A log for another binding is untouched.
  harness.store.append({ worldId: 'world-7', actorId: 'ai-2' }, {
    time: 1, revision: 1, type: 'actor_entered', fingerprint: 'other', payload: {},
    self: { actorId: 'ai-2', x: 0, y: 0 }, level: 2, levelSource: 'legacy_rule',
  })
  await callTool(harness, 'adventure_event_policy', { retentionMaxEvents: 50 })
  assert.equal(harness.store.query({ worldId: 'world-7', actorId: 'ai-2' }).totalInLog, 1)
})

test('adventure_get_state shows recent chat, actor_said is filterable, and tool descriptions explain dialogue', async () => {
  const harness = makeHarness()
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0, steps: 0 }
  const human = { actorId: 'human-1', kind: 'human', name: 'Human', x: 0, y: 0, steps: 0 }
  harness.boundService.getState = async () => ({
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'seed',
    revision: 8,
    generatedChunks: 1,
    selfActorId: 'ai-1',
    self,
    actors: [self, human],
    chat: [
      { id: 70, at: 1000, actorId: 'human-1', name: 'Human', kind: 'human', text: 'hello AI', x: 0, y: 0 },
      { id: 71, at: 1001, actorId: 'ai-1', name: 'DeepSeek', kind: 'ai', text: 'hi Human', x: 1, y: 0 },
    ],
  })
  const state = await callTool(harness, 'adventure_get_state')
  assert.match(state.text, /Recent public chat \(2 messages, oldest first\):/)
  assert.ok(state.text.includes('- [msg:70] Human (human, id human-1) at (0, 0): "hello AI"'))
  assert.ok(state.text.includes('- [msg:71] DeepSeek (ai, id ai-1) at (1, 0): "hi Human"'))
  assert.ok(state.text.indexOf('hello AI') < state.text.indexOf('hi Human'))

  assert.match(harness.tools.get('adventure_get_state').description, /recent public chat context/)
  assert.match(harness.tools.get('adventure_say').description, /actor_said events/)
  assert.match(harness.tools.get('adventure_say').description, /never produces an actor_said event for you/)
  assert.match(harness.tools.get('adventure_events').description, /actor_said dialogue events/)
  assert.match(harness.tools.get('adventure_event_policy').description, /actor_said/)
  assert.match(harness.tools.get('adventure_event_policy').description, /default-human-dialogue/)

  seed(harness.store, {
    type: 'actor_said',
    level: 2,
    levelSource: 'attention_rule',
    ruleId: 'default-human-dialogue',
    ruleIndex: 0,
    handling: 'notify',
    time: 1006,
    payload: {
      messageId: 72,
      actorId: 'human-1',
      actor: { actorId: 'human-1', kind: 'human', name: 'Human', x: 2, y: 0 },
      name: 'Human',
      kind: 'human',
      x: 2,
      y: 0,
      text: 'hello from chat',
      at: 1006,
    },
  })
  const filtered = await callTool(harness, 'adventure_events', { type: 'actor_said' })
  assert.match(filtered.text, /1 matching events|1 matching event/)
  assert.match(filtered.text, /eventId=1 type=actor_said level=2 \(normal\)/)
  assert.match(filtered.text, /Human \(human, id human-1\) said at \(2, 0\) \[msg:72\]: "hello from chat"/)
})
