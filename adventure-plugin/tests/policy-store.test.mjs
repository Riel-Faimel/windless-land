import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import { readPolicy, writePolicy } from '../lib/adventure-policy-store.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

test('policy store round-trips, fills defaults and rejects corrupt policies', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'policy-'))
  try {
    const file = join(dir, 'event-policy.json')
    assert.equal(readPolicy(file), null)

    const changed = applyPolicyPatch(defaultPolicy(), {
      wakeAt: 1,
      rules: { human_moved: { action: 'follow', cooldownMs: 250 } },
    })
    writePolicy(file, changed)
    const loaded = readPolicy(file)
    assert.equal(loaded.wakeAt, 1)
    assert.equal(loaded.events.human_moved.level, 1)
    assert.deepEqual(loaded.events.human_moved.action, { type: 'follow' })
    assert.equal(loaded.events.human_moved.cooldownMs, 250)

    const partial = join(dir, 'partial.json')
    await writeFile(partial, JSON.stringify({ events: { human_entered: { level: 3 } } }), 'utf8')
    assert.equal(readPolicy(partial).events.human_entered.level, 3)
    assert.equal(readPolicy(partial).events.human_left.level, 3)

    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readPolicy(corrupt), /not valid JSON/)

    const invalid = join(dir, 'invalid.json')
    await writeFile(invalid, JSON.stringify({ wakeAt: 99 }), 'utf8')
    assert.throws(() => readPolicy(invalid), /invalid: wakeAt must be between 0 and 3/)

    assert.throws(() => writePolicy(file, { wakeAt: 99 }), /wakeAt must be between 0 and 3/)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
