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

test('policy store round-trips a policy map keyed by actor binding', async () => {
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
    const loaded = readPolicyLibrary(file)
    assert.equal(loaded['world-1/ai-1'].wakeAt, 1)
    assert.equal(loaded['world-1/ai-1'].events.actor_moved.level, 1)
    assert.deepEqual(loaded['world-1/ai-1'].events.actor_moved.action, { type: 'follow' })
    assert.equal(loaded['world-1/ai-1'].events.actor_moved.cooldownMs, 250)
    assert.equal(loaded['world-1/ai-2'].wakeAt, 2)

    const oldVersion = join(dir, 'old-version.json')
    await writeFile(oldVersion, JSON.stringify({ version: 1, wakeAt: 2 }), 'utf8')
    assert.throws(() => readPolicyLibrary(oldVersion), /invalid or unsupported/)

    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readPolicyLibrary(corrupt), /not valid JSON/)

    const partiallyInvalid = join(dir, 'invalid.json')
    await writeFile(partiallyInvalid, JSON.stringify({
      version: 2,
      policies: {
        good: defaultPolicy(),
        bad: { wakeAt: 99 },
      },
    }), 'utf8')
    const readBack = readPolicyLibrary(partiallyInvalid)
    assert.ok(readBack.good)
    assert.equal(readBack.bad, undefined)

    assert.throws(
      () => writePolicyLibrary(file, { bad: { wakeAt: 99 } }),
      /wakeAt must be between 0 and 3/,
    )
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('v2 policy libraries migrate on read and v4 writes retain attention rules and retention', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'policy-v2-'))
  try {
    const file = join(dir, 'event-policy.json')
    const v2Policy = {
      version: 2,
      wakeAt: 2,
      events: {
        actor_entered: { level: 2, action: null, cooldownMs: 0 },
        actor_left: { level: 3, action: null, cooldownMs: 0 },
        actor_moved: { level: 1, action: null, cooldownMs: 0 },
        terrain_changed: { level: 2, action: null, cooldownMs: 0 },
      },
    }
    await writeFile(file, JSON.stringify({
      version: 2,
      policies: {
        'world-1/ai-1': v2Policy,
        bad: { version: 2, wakeAt: 99 },
      },
    }), 'utf8')
    const migrated = readPolicyLibrary(file)
    assert.ok(migrated['world-1/ai-1'])
    assert.equal(migrated['world-1/ai-1'].version, 4)
    assert.equal(migrated['world-1/ai-1'].events.terrain_changed.level, 1)
    assert.equal(migrated['world-1/ai-1'].events.actor_said.level, 1)
    assert.equal(migrated['world-1/ai-1'].attentionRules.length, 1)
    assert.equal(migrated['world-1/ai-1'].attentionRules[0].id, 'default-human-dialogue')
    assert.equal(migrated['world-1/ai-1'].retentionMaxEvents, 500)
    assert.equal(migrated.bad, undefined)

    const changed = applyPolicyPatch(migrated['world-1/ai-1'], {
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
    assert.equal(POLICY_LIBRARY_VERSION, 4)
    assert.equal(raw.policies['world-1/ai-1'].version, 4)
    assert.equal(raw.policies['world-1/ai-1'].retentionMaxEvents, 50)
    assert.equal(raw.policies['world-1/ai-1'].attentionRules[0].id, 'blossom')
    assert.deepEqual(raw.policies['world-1/ai-1'].attentionRules[0].script, [{ type: 'interact' }])

    const loaded = readPolicyLibrary(file)
    assert.equal(loaded['world-1/ai-1'].retentionMaxEvents, 50)
    assert.equal(loaded['world-1/ai-1'].attentionRules.length, 1)
    assert.equal(loaded['world-1/ai-1'].attentionRules[0].cooldownMs, 3000)
    assert.equal(loaded['world-1/ai-1'].events.terrain_changed.level, 1)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('v3 policy libraries are accepted and receive the dialogue rule after existing rules', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'policy-v3-'))
  try {
    const file = join(dir, 'event-policy.json')
    await writeFile(file, JSON.stringify({
      version: 3,
      policies: {
        'world-1/ai-1': {
          version: 3,
          wakeAt: 2,
          events: {
            actor_entered: { level: 2, action: null, cooldownMs: 0 },
            actor_left: { level: 3, action: null, cooldownMs: 0 },
            actor_moved: { level: 1, action: null, cooldownMs: 0 },
            terrain_changed: { level: 2, action: null, cooldownMs: 0 },
          },
          attentionRules: [{ id: 'my-rule', when: { types: ['actor_entered'] }, level: 1 }],
          retentionMaxEvents: 75,
        },
      },
    }), 'utf8')
    const loaded = readPolicyLibrary(file)
    const policy = loaded['world-1/ai-1']
    assert.equal(policy.version, 4)
    assert.equal(policy.events.actor_said.level, 1)
    assert.equal(policy.events.terrain_changed.level, 2)
    assert.equal(policy.retentionMaxEvents, 75)
    assert.deepEqual(policy.attentionRules.map((rule) => rule.id), ['my-rule', 'default-human-dialogue'])
    assert.equal(policy.attentionRules[1].level, 2)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
