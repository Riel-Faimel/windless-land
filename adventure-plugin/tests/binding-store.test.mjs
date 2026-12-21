import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readBinding, writeBinding } from '../lib/adventure-binding-store.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

test('binding store round-trips agent and world ids and ignores unusable files', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'binding-'))
  try {
    const file = join(dir, 'binding.json')
    assert.equal(readBinding(file), null)

    writeBinding(file, { agentId: 'agent-one', worldId: 'world-one' })
    assert.deepEqual(readBinding(file), { agentId: 'agent-one', worldId: 'world-one' })

    writeBinding(file, { agentId: 'agent-two', worldId: 'world-two' })
    assert.deepEqual(readBinding(file), { agentId: 'agent-two', worldId: 'world-two' })

    const wrongVersion = join(dir, 'wrong-version.json')
    await writeFile(wrongVersion, JSON.stringify({ version: 99, agentId: 'agent-x', worldId: 'world-x' }), 'utf8')
    assert.equal(readBinding(wrongVersion), null)

    const legacy = join(dir, 'legacy.json')
    await writeFile(legacy, JSON.stringify({ version: 1, agentId: 'agent-x' }), 'utf8')
    assert.equal(readBinding(legacy), null)

    const missingWorld = join(dir, 'missing-world.json')
    await writeFile(missingWorld, JSON.stringify({ version: 2, agentId: 'agent-x' }), 'utf8')
    assert.equal(readBinding(missingWorld), null)

    const empty = join(dir, 'empty.json')
    await writeFile(empty, JSON.stringify({ version: 2, agentId: '', worldId: 'world-x' }), 'utf8')
    assert.equal(readBinding(empty), null)

    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readBinding(corrupt), /not valid JSON/)

    assert.throws(
      () => writeBinding(join(dir, 'invalid.json'), { agentId: '', worldId: 'world-x' }),
      /non-empty agentId/,
    )
    assert.throws(
      () => writeBinding(join(dir, 'invalid.json'), { agentId: 'agent-x', worldId: '' }),
      /non-empty worldId/,
    )
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
