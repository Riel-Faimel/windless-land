import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readBindings, writeBindings } from '../lib/adventure-binding-store.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

test('binding store round-trips a map of agent to world and actor ids', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'binding-'))
  try {
    const file = join(dir, 'binding.json')
    assert.deepEqual(readBindings(file), {})

    writeBindings(file, {
      'agent-one': { worldId: 'world-one', actorId: 'actor-one' },
      'agent-two': { worldId: 'world-one', actorId: 'actor-two' },
    })
    assert.deepEqual(readBindings(file), {
      'agent-one': { worldId: 'world-one', actorId: 'actor-one' },
      'agent-two': { worldId: 'world-one', actorId: 'actor-two' },
    })

    writeBindings(file, { 'agent-one': { worldId: 'world-two', actorId: 'actor-three' } })
    assert.deepEqual(readBindings(file), {
      'agent-one': { worldId: 'world-two', actorId: 'actor-three' },
    })

    const wrongVersion = join(dir, 'wrong-version.json')
    await writeFile(wrongVersion, JSON.stringify({
      version: 99,
      bindings: { 'agent-x': { worldId: 'world-x', actorId: 'actor-x' } },
    }), 'utf8')
    assert.throws(() => readBindings(wrongVersion), /invalid or unsupported/)

    const oldShape = join(dir, 'old-shape.json')
    await writeFile(oldShape, JSON.stringify({ version: 3, bindings: ['agent-x'] }), 'utf8')
    assert.throws(() => readBindings(oldShape), /invalid or unsupported/)

    const missingActor = join(dir, 'missing-actor.json')
    await writeFile(missingActor, JSON.stringify({
      version: 3,
      bindings: {
        good: { worldId: 'world-1', actorId: 'actor-1' },
        bad: { worldId: 'world-1' },
      },
    }), 'utf8')
    assert.deepEqual(readBindings(missingActor), {
      good: { worldId: 'world-1', actorId: 'actor-1' },
    })

    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readBindings(corrupt), /not valid JSON/)

    assert.throws(
      () => writeBindings(join(dir, 'invalid.json'), { '': { worldId: 'w', actorId: 'a' } }),
      /non-empty agent ids/,
    )
    assert.throws(
      () => writeBindings(join(dir, 'invalid.json'), { a: { worldId: 'w', actorId: '' } }),
      /non-empty worldId and actorId/,
    )
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
