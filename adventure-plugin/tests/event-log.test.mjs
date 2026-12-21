import test from 'node:test'
import assert from 'node:assert/strict'
import {
  mkdir, mkdtemp, readFile, rm, writeFile,
} from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  AdventureEventLogStore,
  eventLogBindingKey,
  formatEventLogRecord,
} from '../lib/adventure-event-log.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')
const BINDING = { worldId: 'world-7', actorId: 'ai-1' }

async function withDir(prefix, run) {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, prefix))
  try {
    await run(dir)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
}

function input(overrides = {}) {
  return {
    time: 1000,
    revision: 7,
    type: 'actor_entered',
    fingerprint: 'fp-1',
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
    self: { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0 },
    level: 2,
    levelSource: 'legacy_rule',
    ruleId: null,
    ruleIndex: null,
    duplicateOf: null,
    handling: 'notify',
    script: null,
    ...overrides,
  }
}

function terrainInput(overrides = {}) {
  return input({
    type: 'terrain_changed',
    fingerprint: 'fp-terrain',
    payload: {
      terrainChanges: [
        { x: 2, y: 1, from: { x: 2, y: 1, tile: 1, walkable: true }, to: { x: 2, y: 1, tile: 2, walkable: true } },
      ],
    },
    level: 1,
    ...overrides,
  })
}

test('event log persists per binding, reloads eventIds and survives a restart', async () => {
  await withDir('event-log-', async (dir) => {
    const first = new AdventureEventLogStore({ directory: dir })
    const one = first.append(BINDING, input())
    const two = first.append(BINDING, input({ type: 'actor_moved', fingerprint: 'fp-2', level: 1, handling: 'ignore' }))
    const three = first.append(BINDING, input({ duplicateOf: two.eventId, fingerprint: 'fp-2', type: 'actor_moved', handling: 'duplicate' }))
    assert.equal(one.eventId, 1)
    assert.equal(two.eventId, 2)
    assert.equal(three.eventId, 3)
    assert.equal(one.time, 1000)
    assert.equal(one.revision, 7)
    assert.equal(one.payload.actorId, 'human-1')
    assert.deepEqual(one.self, { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0 })
    assert.equal(three.duplicateOf, 2)

    // Binding key is the encoded worldId/actorId pair and files are separate.
    assert.equal(eventLogBindingKey(BINDING), 'world-7/ai-1')
    assert.equal(eventLogBindingKey({ worldId: 'a/b', actorId: 'c d' }), 'a%2Fb/c%20d')
    const file = join(dir, 'world-7', 'ai-1.jsonl')
    const lines = (await readFile(file, 'utf8')).trim().split('\n')
    assert.equal(lines.length, 3)
    const raw = JSON.parse(lines[0])
    assert.equal(raw.eventId, 1)
    assert.equal(raw.fingerprint, 'fp-1')
    assert.equal(raw.levelSource, 'legacy_rule')

    // Another world or actor has its own eventId sequence and records.
    const otherActor = first.append({ worldId: 'world-7', actorId: 'ai-2' }, input({ fingerprint: 'other' }))
    const otherWorld = first.append({ worldId: 'world-8', actorId: 'ai-1' }, input({ fingerprint: 'other-world' }))
    assert.equal(otherActor.eventId, 1)
    assert.equal(otherWorld.eventId, 1)
    assert.equal(first.query(BINDING).total, 3)
    assert.equal(first.query({ worldId: 'world-7', actorId: 'ai-2' }).total, 1)

    // A new store instance reloads the first binding's log and continues its ids.
    const restarted = new AdventureEventLogStore({ directory: dir })
    const loaded = restarted.query(BINDING, { limit: 100 })
    assert.deepEqual(loaded.events.map((event) => event.eventId), [3, 2, 1])
    assert.equal(loaded.totalInLog, 3)
    assert.equal(loaded.events[0].duplicateOf, 2)
    const four = restarted.append(BINDING, input({ type: 'actor_left', fingerprint: 'fp-3' }))
    assert.equal(four.eventId, 4)
    assert.equal(restarted.query(BINDING).events[0].eventId, 4)
  })
})

test('bad log lines and a torn tail are ignored without losing valid events', async () => {
  await withDir('event-log-bad-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    store.append(BINDING, input())
    store.append(BINDING, input({ type: 'actor_left', fingerprint: 'fp-2' }))
    const file = join(dir, 'world-7', 'ai-1.jsonl')
    const valid = (await readFile(file, 'utf8')).trim()
    await writeFile(
      file,
      `${valid}\nnot-json\n{"eventId":"bad","type":"actor_moved"}\n`
      + '{"eventId":2,"type":"actor_moved"}\n'
      + '{"eventId":99,"type":"actor_moved","truncated":',
      'utf8',
    )
    const logs = []
    const restarted = new AdventureEventLogStore({
      directory: dir,
      log: (...args) => logs.push(args.join(' ')),
    })
    const loaded = restarted.query(BINDING, { limit: 100 })
    assert.deepEqual(loaded.events.map((event) => event.eventId), [2, 1])
    assert.equal(loaded.totalInLog, 2)
    assert.ok(logs.some((line) => /ignored \d+ invalid line/.test(line)))
    // The torn tail is ignored; the next id follows the valid maximum/meta.
    const next = restarted.append(BINDING, input({ type: 'actor_moved', fingerprint: 'fp-3' }))
    assert.ok(next.eventId > 2)
    assert.equal(restarted.query(BINDING, { limit: 100 }).events.length, 3)
  })
})

test('event log default retention is 500 and lowers immediately on setRetention', async () => {
  await withDir('event-log-retention-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    for (let index = 1; index <= 505; index += 1) {
      const record = store.append(BINDING, input({
        type: 'actor_moved',
        fingerprint: `fp-${index}`,
        time: 1000 + index,
      }))
      assert.equal(record.eventId, index)
    }
    let result = store.query(BINDING, { limit: 1000 })
    assert.equal(result.totalInLog, 500)
    assert.equal(result.events.length, 500)
    assert.equal(result.events[0].eventId, 505)
    assert.equal(result.events[499].eventId, 6)
    const restarted = new AdventureEventLogStore({ directory: dir })
    assert.equal(restarted.query(BINDING).totalInLog, 500)

    const trimmed = restarted.setRetention(BINDING, 50)
    assert.equal(trimmed.retentionMaxEvents, 50)
    assert.equal(trimmed.retained, 50)
    assert.equal(trimmed.removed, 450)
    result = restarted.query(BINDING, { limit: 1000 })
    assert.equal(result.totalInLog, 50)
    assert.equal(result.events[0].eventId, 505)
    assert.equal(result.events[49].eventId, 456)
    assert.equal((await readFile(join(dir, 'world-7', 'ai-1.jsonl'), 'utf8')).trim().split('\n').length, 50)

    // Appending after the trim keeps only the newest 50 and continues ids.
    restarted.append(BINDING, input({ type: 'actor_left', fingerprint: 'after-trim' }))
    assert.equal(restarted.query(BINDING, { limit: 1000 }).events[0].eventId, 506)
    assert.equal(restarted.query(BINDING, { limit: 1000 }).totalInLog, 50)
    const reopened = new AdventureEventLogStore({ directory: dir })
    reopened.setRetention(BINDING, 50)
    assert.equal(reopened.query(BINDING, { limit: 1000 }).totalInLog, 50)
    assert.throws(() => reopened.setRetention(BINDING, 49), /between 50 and 5000/)
    assert.throws(() => reopened.setRetention(BINDING, 5001), /between 50 and 5000/)
  })
})

test('query filters, paging, ordering and duplicate inclusion work together', async () => {
  await withDir('event-log-query-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    store.append(BINDING, input({ type: 'actor_entered', level: 2, fingerprint: 'a' })) // 1
    store.append(BINDING, input({ type: 'actor_moved', level: 1, fingerprint: 'b' })) // 2
    store.append(BINDING, input({ type: 'actor_moved', level: 1, fingerprint: 'b', duplicateOf: 2, handling: 'duplicate' })) // 3
    store.append(BINDING, input({ type: 'terrain_changed', level: 4, fingerprint: 'c', levelSource: 'attention_rule', ruleId: 'special', ruleIndex: 0 })) // 4
    store.append(BINDING, input({ type: 'actor_left', level: 0, fingerprint: 'd' })) // 5

    let result = store.query(BINDING)
    assert.equal(result.total, 5)
    assert.equal(result.totalInLog, 5)
    assert.deepEqual(result.events.map((event) => event.eventId), [5, 4, 3, 2, 1])
    assert.equal(result.limit, 20)

    result = store.query(BINDING, { limit: 2 })
    assert.deepEqual(result.events.map((event) => event.eventId), [5, 4])
    assert.equal(result.total, 5)
    assert.equal(result.totalInLog, 5)

    result = store.query(BINDING, { beforeId: 4 })
    assert.deepEqual(result.events.map((event) => event.eventId), [3, 2, 1])
    result = store.query(BINDING, { afterId: 2 })
    assert.deepEqual(result.events.map((event) => event.eventId), [5, 4, 3])
    result = store.query(BINDING, { beforeId: 5, afterId: 1 })
    assert.deepEqual(result.events.map((event) => event.eventId), [4, 3, 2])
    result = store.query(BINDING, { type: 'actor_moved' })
    assert.deepEqual(result.events.map((event) => event.eventId), [3, 2])
    result = store.query(BINDING, { minLevel: 2 })
    assert.deepEqual(result.events.map((event) => event.eventId), [4, 1])
    result = store.query(BINDING, { maxLevel: 1 })
    assert.deepEqual(result.events.map((event) => event.eventId), [5, 3, 2])
    result = store.query(BINDING, { minLevel: 1, maxLevel: 1 })
    assert.deepEqual(result.events.map((event) => event.eventId), [3, 2])
    result = store.query(BINDING, { includeDuplicates: false })
    assert.deepEqual(result.events.map((event) => event.eventId), [5, 4, 2, 1])
    result = store.query(BINDING, { type: 'actor_moved', includeDuplicates: false, limit: 1 })
    assert.deepEqual(result.events.map((event) => event.eventId), [2])
    assert.equal(result.total, 1)
    assert.equal(store.query(BINDING, { type: 'actor_entered' }).events[0].type, 'actor_entered')
    assert.equal(store.query(BINDING, { beforeId: 1 }).events.length, 0)
  })
})

test('a single-event level override persists without changing other records', async () => {
  await withDir('event-log-override-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    store.append(BINDING, input({ type: 'actor_entered', level: 2, fingerprint: 'a' }))
    store.append(BINDING, terrainInput({ level: 1, fingerprint: 't' }))
    store.append(BINDING, input({ type: 'actor_left', level: 3, fingerprint: 'b' }))
    const updated = store.overrideLevel(BINDING, 2, 4, 9999)
    assert.equal(updated.eventId, 2)
    assert.equal(updated.level, 4)
    assert.equal(updated.levelSource, 'override')
    assert.equal(updated.originalLevel, 1)
    assert.equal(updated.originalLevelSource, 'legacy_rule')
    assert.equal(updated.overrideAt, 9999)
    // No script replay/action fields were invented and other records stay as-is.
    assert.equal(updated.script, null)
    assert.equal(store.get(BINDING, 1).level, 2)
    assert.equal(store.get(BINDING, 3).level, 3)

    const restarted = new AdventureEventLogStore({ directory: dir })
    const reloaded = restarted.get(BINDING, 2)
    assert.equal(reloaded.level, 4)
    assert.equal(reloaded.levelSource, 'override')
    assert.equal(reloaded.originalLevel, 1)
    assert.equal(restarted.query(BINDING, { minLevel: 4 }).events[0].eventId, 2)
    assert.equal(restarted.query(BINDING, { maxLevel: 3 }).total, 2)

    // A second override keeps the original level from the first override.
    const again = restarted.overrideLevel(BINDING, 2, 1, 10000)
    assert.equal(again.level, 1)
    assert.equal(again.levelSource, 'override')
    assert.equal(again.originalLevel, 1)
    assert.equal(again.overrideAt, 10000)

    assert.equal(restarted.overrideLevel(BINDING, 999, 2), null)
    assert.throws(() => restarted.overrideLevel(BINDING, 2, 5), /between 0 and 4/)
    assert.throws(() => restarted.overrideLevel(BINDING, 2, 1.5), /between 0 and 4/)
  })
})

test('a write failure is logged and does not throw or stop in-memory logging', async () => {
  await withDir('event-log-broken-', async (dir) => {
    const blockingFile = join(dir, 'not-a-directory')
    await writeFile(blockingFile, 'x', 'utf8')
    const errors = []
    const store = new AdventureEventLogStore({
      directory: join(blockingFile, 'event-log'),
      log: (...args) => errors.push(args.join(' ')),
    })
    const one = store.append(BINDING, input())
    const two = store.append(BINDING, input({ type: 'actor_moved', fingerprint: 'fp-2' }))
    assert.equal(one.eventId, 1)
    assert.equal(two.eventId, 2)
    assert.equal(store.query(BINDING).totalInLog, 2)
    assert.ok(errors.length > 0)
    assert.ok(errors.some((line) => /write failed|rewrite failed/.test(line)))
    // An explicit tool override reports persistence failure instead of lying.
    assert.throws(
      () => store.overrideLevel(BINDING, 1, 4),
      /Could not persist the event override/,
    )
  })
})

test('formatEventLogRecord includes ids, level source, coordinates, flags and script results', () => {
  const line = formatEventLogRecord({
    eventId: 12,
    time: 1234,
    revision: 8,
    type: 'actor_entered',
    level: 2,
    levelSource: 'attention_rule',
    ruleId: 'greet',
    ruleIndex: 0,
    fingerprint: 'fp',
    duplicateOf: 11,
    self: { actorId: 'ai-1', x: 1, y: 0 },
    payload: {
      actorId: 'human-1',
      actor: { actorId: 'human-1', kind: 'human', name: 'Human' },
      from: { x: 5, y: 0 },
      to: { x: 2, y: 0 },
    },
    script: {
      ran: true,
      actions: [
        { type: 'say', ok: true, text: 'hi' },
        { type: 'interact', ok: false, error: 'boom' },
      ],
    },
  })
  assert.match(line, /^\- eventId=12 type=actor_entered level=2 \(normal\) source=attention_rule/)
  assert.match(line, /rule=greet/)
  assert.match(line, /revision=8/)
  assert.match(line, /time=1234/)
  assert.match(line, /duplicateOf=#11/)
  assert.match(line, /self=\(1, 0\)/)
  assert.match(line, /Human \(human, id human-1\) entered watch area: \(5, 0\) -> \(2, 0\)/)
  assert.match(line, /script=\[say=ok, interact=FAILED\(boom\)\]/)

  const override = formatEventLogRecord({
    eventId: 2,
    time: 5,
    revision: 2,
    type: 'terrain_changed',
    level: 4,
    levelSource: 'override',
    originalLevel: 1,
    duplicateOf: null,
    self: { actorId: 'ai-1', x: 0, y: 0 },
    payload: {
      terrainChanges: [
        { x: 1, y: 1, from: { tile: 1, walkable: true }, to: { tile: 2, walkable: true } },
      ],
    },
    script: null,
  })
  assert.match(override, /level=4 \(special\) source=override .*override=manual wasLevel=1/)
  assert.match(override, /terrain changed: 1 cell: \(1, 1\) tile 1 walkable -> tile 2 walkable/)
})

test('script results and errors are persisted through updateScript', async () => {
  await withDir('event-log-script-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    const record = store.append(BINDING, input())
    const script = {
      ran: true,
      actions: [
        { type: 'say', ok: true, text: 'hi' },
        { type: 'interact', ok: false, error: 'boom' },
      ],
    }
    const updated = store.updateScript(BINDING, record.eventId, script)
    assert.deepEqual(updated.script, script)
    const restarted = new AdventureEventLogStore({ directory: dir })
    assert.deepEqual(restarted.get(BINDING, record.eventId).script, script)
    assert.equal(store.updateScript(BINDING, 999, script), null)
  })
})

test('the event log stores even low/ignored events and duplicate pointers', async () => {
  await withDir('event-log-low-', async (dir) => {
    const store = new AdventureEventLogStore({ directory: dir })
    store.append(BINDING, input({ level: 0, levelSource: 'attention_rule', handling: 'ignore', fingerprint: 'low' }))
    store.append(BINDING, input({ level: 1, levelSource: 'attention_rule', handling: 'script', fingerprint: 'low', duplicateOf: 1 }))
    const result = store.query(BINDING)
    assert.deepEqual(result.events.map((event) => event.level), [1, 0])
    assert.equal(result.events[0].duplicateOf, 1)
    assert.equal(result.events[0].handling, 'script')
    assert.equal(result.events[1].handling, 'ignore')
  })
})
