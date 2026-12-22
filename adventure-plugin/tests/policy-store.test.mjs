import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import {
  POLICY_LIBRARY_VERSION,
  readPolicyLibrary,
  writePolicyLibrary,
} from '../lib/adventure-policy-store.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

test('policy store only accepts the current library and policy versions', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'policy-'))
  try {
    const file = join(dir, 'event-policy.json')
    assert.deepEqual(readPolicyLibrary(file), {})

    const changed = applyPolicyPatch(defaultPolicy(), {
      wakeAt: 1,
      rules: { actor_moved: { action: 'follow', cooldownMs: 250 } },
    })
    writePolicyLibrary(file, {
      'world-1/ai-1': changed,
      'world-1/ai-2': defaultPolicy(),
    })
    const raw = JSON.parse(await readFile(file, 'utf8'))
    assert.equal(raw.version, POLICY_LIBRARY_VERSION)
    assert.equal(POLICY_LIBRARY_VERSION, 4)
    assert.equal(raw.policies['world-1/ai-1'].version, 4)
    const loaded = readPolicyLibrary(file)
    assert.equal(loaded['world-1/ai-1'].wakeAt, 1)
    assert.equal(loaded['world-1/ai-1'].events.actor_moved.level, 1)
    assert.deepEqual(loaded['world-1/ai-1'].events.actor_moved.action, { type: 'follow' })
    assert.equal(loaded['world-1/ai-1'].events.actor_moved.cooldownMs, 250)
    assert.equal(loaded['world-1/ai-2'].wakeAt, 2)

    for (const version of [1, 2, 3, 5]) {
      const oldLibrary = join(dir, `library-v${version}.json`)
      await writeFile(oldLibrary, JSON.stringify({
        version,
        policies: { 'world-1/ai-1': defaultPolicy() },
      }), 'utf8')
      assert.throws(() => readPolicyLibrary(oldLibrary), /invalid or unsupported/)
    }

    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readPolicyLibrary(corrupt), /not valid JSON/)

    // In a current-version library, stale/invalid entries are discarded (the
    // binding falls back to defaults) instead of being migrated.
    const stalePolicy = { ...defaultPolicy(), version: 3 }
    const missingVersion = defaultPolicy()
    delete missingVersion.version
    const partiallyInvalid = join(dir, 'invalid.json')
    await writeFile(partiallyInvalid, JSON.stringify({
      version: 4,
      policies: {
        good: defaultPolicy(),
        invalid: { wakeAt: 99 },
        stale: stalePolicy,
        missingVersion,
      },
    }), 'utf8')
    const readBack = readPolicyLibrary(partiallyInvalid)
    assert.ok(readBack.good)
    assert.equal(readBack.invalid, undefined)
    assert.equal(readBack.stale, undefined)
    assert.equal(readBack.missingVersion, undefined)

    assert.throws(
      () => writePolicyLibrary(file, { bad: { wakeAt: 99 } }),
      /unsupported event policy version/,
    )
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('current v4 policies round-trip attention rules and retention', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'policy-v4-'))
  try {
    const file = join(dir, 'event-policy.json')
    const changed = applyPolicyPatch(defaultPolicy(), {
      retentionMaxEvents: 50,
      attentionRules: [{
        id: 'blossom',
        when: { types: ['terrain_changed'], terrainChange: 'appearance' },
        level: 1,
        script: ['interact'],
        cooldownMs: 3000,
      }],
    })
    writePolicyLibrary(file, { 'world-1/ai-1': changed })
    const raw = JSON.parse(await readFile(file, 'utf8'))
    assert.equal(raw.version, POLICY_LIBRARY_VERSION)
    assert.equal(raw.policies['world-1/ai-1'].version, 4)
    assert.equal(raw.policies['world-1/ai-1'].retentionMaxEvents, 50)
    assert.equal(raw.policies['world-1/ai-1'].attentionRules[0].id, 'blossom')
    assert.deepEqual(raw.policies['world-1/ai-1'].attentionRules[0].script, [{ type: 'interact' }])

    const loaded = readPolicyLibrary(file)
    assert.equal(loaded['world-1/ai-1'].retentionMaxEvents, 50)
    assert.equal(loaded['world-1/ai-1'].attentionRules.length, 1)
    assert.equal(loaded['world-1/ai-1'].attentionRules[0].cooldownMs, 3000)
    assert.equal(loaded['world-1/ai-1'].events.terrain_changed.level, 1)
    assert.equal(loaded['world-1/ai-1'].events.actor_said.level, 1)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
