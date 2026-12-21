import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_EVENT_POLICY,
  EVENT_TYPES,
  applyPolicyPatch,
  defaultPolicy,
  describePolicy,
  normalizeAction,
  normalizePolicy,
  planEventHandling,
  planNeighborhoodEvent,
  summarizePolicy,
} from '../lib/adventure-policy.js'

test('default v3 policy keeps routine movement and appearance terrain low while logging them', () => {
  const policy = defaultPolicy()
  assert.equal(policy.version, 3)
  assert.equal(policy.wakeAt, 2)
  assert.deepEqual(Object.keys(policy.events), [...EVENT_TYPES])
  assert.equal(policy.events.actor_entered.level, 2)
  assert.equal(policy.events.actor_left.level, 3)
  assert.equal(policy.events.actor_moved.level, 1)
  assert.equal(policy.events.terrain_changed.level, 1)
  assert.deepEqual(policy.attentionRules, [])
  assert.equal(policy.retentionMaxEvents, 500)
  assert.equal(DEFAULT_EVENT_POLICY.version, 3)
  assert.equal(DEFAULT_EVENT_POLICY.retentionMaxEvents, 500)
  policy.events.actor_entered.level = 0
  assert.equal(defaultPolicy().events.actor_entered.level, 2)
})

test('policy validation rejects invalid levels, actions, events and versions', () => {
  assert.throws(() => normalizePolicy({ wakeAt: 4 }), /wakeAt must be between 0 and 3/)
  assert.throws(() => normalizePolicy({ events: { actor_moved: { level: -1 } } }), /actor_moved.level/)
  assert.throws(() => normalizePolicy({ events: { nope: { level: 1 } } }), /unknown event type/)
  assert.throws(() => normalizePolicy({ version: 1 }), /unsupported event policy version/)
  assert.throws(() => normalizeAction({ type: 'dance' }), /unsupported action/)
  assert.throws(() => normalizeAction({ type: 'say', text: ' ' }), /must not be empty/)
  assert.throws(() => normalizeAction({ type: 'say', text: 'x'.repeat(161) }), /at most 160/)
})

test('partial rule patches preserve existing levels and handlers', () => {
  let policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 1,
    rules: {
      actor_entered: { level: 3, action: 'notify' },
      actor_moved: { level: 2, action: 'say', text: '  hello  ', cooldownMs: 5000 },
    },
  })
  assert.equal(policy.wakeAt, 1)
  assert.equal(policy.events.actor_entered.level, 3)
  assert.equal(policy.events.actor_entered.action, 'notify')
  assert.deepEqual(policy.events.actor_moved.action, { type: 'say', text: 'hello' })
  assert.equal(policy.events.actor_moved.cooldownMs, 5000)

  policy = applyPolicyPatch(policy, { rules: { actor_moved: { level: 3 } } })
  assert.deepEqual(policy.events.actor_moved.action, { type: 'say', text: 'hello' })
  assert.equal(policy.events.actor_moved.level, 3)

  policy = applyPolicyPatch(policy, { rules: { actor_moved: { action: 'follow' } } })
  assert.deepEqual(policy.events.actor_moved.action, { type: 'follow' })
  policy = applyPolicyPatch(policy, { rules: { actor_moved: { action: 'default' } } })
  assert.equal(policy.events.actor_moved.action, null)
})

test('policy patch validates say text and reset returns to defaults', () => {
  assert.throws(() => applyPolicyPatch(defaultPolicy(), {
    rules: { actor_entered: { action: 'say' } },
  }), /say text must be a string/)
  assert.throws(() => applyPolicyPatch(defaultPolicy(), {
    rules: { actor_entered: { text: 'hello' } },
  }), /requires action "say"/)
  const changed = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 0,
    rules: { actor_moved: { action: 'follow' } },
  })
  assert.equal(applyPolicyPatch(changed, { reset: true }).wakeAt, 2)
})

test('event planning applies thresholds, fixed handlers, explicit notify and cooldowns', () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    rules: {
      actor_entered: { action: 'say', text: '欢迎回来', cooldownMs: 1000 },
      actor_left: { level: 0, action: 'notify' },
      actor_moved: { action: 'follow' },
      terrain_changed: { level: 1 },
    },
  })
  const components = [
    { type: 'actor_entered' },
    { type: 'actor_left' },
    { type: 'actor_moved' },
    { type: 'terrain_changed' },
  ]
  const planned = planEventHandling(policy, components)
  assert.equal(planned[0].mode, 'say')
  assert.equal(planned[0].cooldownMs, 1000)
  assert.equal(planned[1].mode, 'notify')
  assert.equal(planned[2].mode, 'follow')
  assert.equal(planned[3].mode, 'ignore')
})

test('planNeighborhoodEvent turns a watcher delta into typed actions', () => {
  const event = {
    radius: 2,
    actorChanges: [{
      actorId: 'human-1',
      actor: { actorId: 'human-1', kind: 'human', name: 'Human' },
      from: { x: 5, y: 0 },
      to: { x: 2, y: 0 },
      insideBefore: false,
      insideAfter: true,
    }],
    terrainChanges: [{ x: 2, y: 1, from: {}, to: {} }],
  }
  const planned = planNeighborhoodEvent(defaultPolicy(), event)
  assert.deepEqual(planned.map((entry) => entry.type), ['actor_entered', 'terrain_changed'])
  // terrain_changed defaults to L1 now: it is logged, not notified.
  assert.deepEqual(planned.map((entry) => entry.mode), ['notify', 'ignore'])
  assert.deepEqual(planned.map((entry) => entry.level), [2, 1])
})

test('policy descriptions expose levels and handlers for prompts and tools', () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    rules: { actor_entered: { action: 'say', text: 'hi' } },
  })
  const description = describePolicy(policy)
  assert.match(description, /wakeAt=2 \(0=silent, 1=low, 2=normal, 3=high\)/)
  assert.match(description, /actor_moved: level=1, action=default/)
  assert.match(description, /actor_entered: level=2, action=say "hi"/)
  assert.match(summarizePolicy(policy), /actor_entered L2 say "hi"/)
})

test('v2 policies migrate attention fields and only lower the untouched terrain default', () => {
  const v2Default = {
    version: 2,
    wakeAt: 2,
    events: {
      actor_entered: { level: 2, action: null, cooldownMs: 0 },
      actor_left: { level: 3, action: null, cooldownMs: 0 },
      actor_moved: { level: 1, action: null, cooldownMs: 0 },
      terrain_changed: { level: 2, action: null, cooldownMs: 0 },
    },
  }
  const migrated = normalizePolicy(v2Default)
  assert.equal(migrated.version, 3)
  assert.deepEqual(migrated.attentionRules, [])
  assert.equal(migrated.retentionMaxEvents, 500)
  assert.equal(migrated.events.terrain_changed.level, 1)
  assert.equal(migrated.events.actor_entered.level, 2)
  assert.equal(migrated.events.actor_left.level, 3)

  // Missing terrain rule means the old default too, so it lowers to L1.
  assert.equal(normalizePolicy({ version: 2, wakeAt: 2 }).events.terrain_changed.level, 1)
  // An explicit v3 L2 terrain rule is preserved.
  assert.equal(
    normalizePolicy({ version: 3, events: { terrain_changed: { level: 2 } } }).events.terrain_changed.level,
    2,
  )
  // Any customized v2 terrain rule keeps its own level.
  for (const customized of [
    { level: 2, action: 'notify', cooldownMs: 0 },
    { level: 3, action: null, cooldownMs: 0 },
    { level: 2, action: { type: 'say', text: 'flowers' }, cooldownMs: 0 },
    { level: 2, action: null, cooldownMs: 1000 },
  ]) {
    const policy = normalizePolicy({
      ...v2Default,
      events: { ...v2Default.events, terrain_changed: customized },
    })
    assert.equal(policy.events.terrain_changed.level, customized.level)
    assert.deepEqual(policy.events.terrain_changed.action, customized.action)
    assert.equal(policy.events.terrain_changed.cooldownMs, customized.cooldownMs)
  }
})

test('attentionRules are validated strictly and replace the whole list', () => {
  const created = applyPolicyPatch(defaultPolicy(), {
    retentionMaxEvents: 100,
    attentionRules: [{
      id: 'harvest',
      when: { types: ['terrain_changed'], terrainChange: 'appearance' },
      level: 1,
      script: ['ignore', { type: 'say', text: '  blossom  ' }, 'follow', 'interact'],
      cooldownMs: 5000,
    }],
  })
  assert.equal(created.attentionRules.length, 1)
  assert.equal(created.attentionRules[0].id, 'harvest')
  assert.deepEqual(created.attentionRules[0].when, {
    types: ['terrain_changed'],
    terrainChange: 'appearance',
  })
  assert.equal(created.attentionRules[0].level, 1)
  assert.equal(created.attentionRules[0].cooldownMs, 5000)
  assert.deepEqual(created.attentionRules[0].script, [
    { type: 'ignore' },
    { type: 'say', text: 'blossom' },
    { type: 'follow' },
    { type: 'interact' },
  ])
  assert.equal(created.retentionMaxEvents, 100)

  const two = applyPolicyPatch(created, {
    attentionRules: [
      { when: { types: ['actor_entered'] }, level: 4 },
      { when: { actorKinds: ['human'] }, level: 0 },
    ],
  })
  assert.equal(two.attentionRules.length, 2)
  assert.equal(two.retentionMaxEvents, 100)
  const replaced = applyPolicyPatch(two, {
    attentionRules: [{ when: { actorIds: ['human-1'] }, level: 2 }],
  })
  assert.equal(replaced.attentionRules.length, 1)
  assert.deepEqual(replaced.attentionRules[0].when, { actorIds: ['human-1'] })
  assert.deepEqual(applyPolicyPatch(replaced, { attentionRules: [] }).attentionRules, [])

  const invalid = [
    [{ attentionRules: {} }, /attentionRules must be an array/],
    [{ attentionRules: [{ level: 1 }] }, /when is required/],
    [{ attentionRules: [{ when: {} }] }, /level is required/],
    [{ attentionRules: [{ when: {}, level: 5 }] }, /attentionRules\[0\]\.level must be between 0 and 4/],
    [{ attentionRules: [{ when: {}, level: -1 }] }, /attentionRules\[0\]\.level must be between 0 and 4/],
    [{ attentionRules: [{ when: {}, level: 1.5 }] }, /must be an integer/],
    [{ attentionRules: [{ when: {}, level: 1, script: ['ignore', 'ignore', 'ignore', 'ignore', 'ignore'] }] }, /at most 4 actions/],
    [{ attentionRules: [{ when: {}, level: 1, script: ['dance'] }] }, /must be one of/],
    [{ attentionRules: [{ when: {}, level: 1, script: [{ type: 'say', text: ' ' }] }] }, /say text must not be empty/],
    [{ attentionRules: [{ when: {}, level: 1, script: [{ type: 'say', text: 'x'.repeat(161) }] }] }, /at most 160/],
    [{ attentionRules: [{ when: {}, level: 1, note: 'nope' }] }, /unknown field "note"/],
    [{ attentionRules: [{ when: { bogus: true }, level: 1 }] }, /unknown when field/],
    [{ attentionRules: [{ when: { types: [] }, level: 1 }] }, /must not be empty/],
    [{ attentionRules: [{ when: { types: ['nope'] }, level: 1 }] }, /unknown value/],
    [{ attentionRules: [{ when: { terrainChange: 'sound' }, level: 1 }] }, /terrainChange must be one of/],
    [{ attentionRules: [{ when: {}, level: 1, cooldownMs: 300001 }] }, /between 0 and 300000/],
    [{ attentionRules: [{ when: {}, level: 1, id: '' }] }, /id must not be empty/],
    [{ retentionMaxEvents: 49 }, /between 50 and 5000/],
    [{ retentionMaxEvents: 5001 }, /between 50 and 5000/],
    [{ retentionMaxEvents: 500.5 }, /retentionMaxEvents must be an integer/],
    // Legacy per-type rules keep their old 0-3 level range.
    [{ rules: { actor_moved: { level: 4 } } }, /actor_moved\.level must be between 0 and 3/],
    // The 300s cooldown ceiling applies to legacy rules too.
    [{ rules: { actor_moved: { cooldownMs: 300001 } } }, /between 0 and 300000/],
  ]
  for (const [patch, pattern] of invalid) {
    assert.throws(() => applyPolicyPatch(defaultPolicy(), patch), pattern)
  }
  // 300000 ms is allowed for both legacy and attention rules.
  assert.equal(
    applyPolicyPatch(defaultPolicy(), { rules: { actor_moved: { cooldownMs: 300000 } } })
      .events.actor_moved.cooldownMs,
    300000,
  )
  assert.equal(
    applyPolicyPatch(defaultPolicy(), {
      attentionRules: [{ when: {}, level: 1, cooldownMs: 300000 }],
    }).attentionRules[0].cooldownMs,
    300000,
  )
})

test('attentionRules match conditions with AND, first match wins, with legacy fallback', () => {
  const base = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    attentionRules: [
      {
        id: 'first-entered',
        when: { types: ['actor_entered'], actorKinds: ['human'] },
        level: 3,
      },
      {
        id: 'entered-script',
        when: { types: ['actor_entered'] },
        level: 1,
        script: ['interact'],
      },
      {
        id: 'appearance-harvest',
        when: { types: ['terrain_changed'], terrainChange: 'appearance' },
        level: 1,
        script: ['interact'],
      },
      {
        id: 'walkability-high',
        when: { types: ['terrain_changed'], terrainChange: 'walkability' },
        level: 2,
      },
      {
        id: 'human-2-special',
        when: { types: ['actor_moved'], actorIds: ['human-2'], actorKinds: ['human'] },
        level: 4,
      },
    ],
  })
  const components = [
    { type: 'actor_entered', actorId: 'human-1', actor: { actorId: 'human-1', kind: 'human' } },
    { type: 'actor_entered', actorId: 'ai-2', actor: { actorId: 'ai-2', kind: 'ai' } },
    { type: 'actor_moved', actorId: 'human-1', actor: { actorId: 'human-1', kind: 'human' } },
    { type: 'actor_moved', actorId: 'human-2', actor: { actorId: 'human-2', kind: 'human' } },
    {
      type: 'terrain_changed',
      terrainChanges: [
        { x: 1, y: 1, from: { tile: 1, walkable: true }, to: { tile: 2, walkable: true } },
      ],
    },
    {
      type: 'terrain_changed',
      terrainChanges: [
        { x: 2, y: 1, from: { tile: 2, walkable: true }, to: { tile: 16, walkable: false } },
      ],
    },
    {
      type: 'terrain_changed',
      terrainChanges: [
        { x: 1, y: 1, from: { tile: 1, walkable: true }, to: { tile: 2, walkable: true } },
        { x: 2, y: 1, from: { tile: 2, walkable: true }, to: { tile: 16, walkable: false } },
      ],
    },
  ]
  const planned = planEventHandling(base, components)
  // First matching rule wins even though a later rule also matches entered events.
  assert.equal(planned[0].ruleId, 'first-entered')
  assert.equal(planned[0].level, 3)
  assert.equal(planned[0].mode, 'notify')
  assert.equal(planned[0].source, 'attention')
  // actorKinds condition excludes the AI actor; falls through to the second (script) rule.
  assert.equal(planned[1].ruleId, 'entered-script')
  assert.equal(planned[1].level, 1)
  assert.equal(planned[1].mode, 'script')
  assert.deepEqual(planned[1].script, [{ type: 'interact' }])
  // actorIds + actorKinds are ANDed: human-1 does not match human-2 rule -> legacy fallback.
  assert.equal(planned[2].source, 'legacy')
  assert.equal(planned[2].mode, 'ignore')
  assert.equal(planned[2].level, 1)
  assert.equal(planned[3].ruleId, 'human-2-special')
  assert.equal(planned[3].level, 4)
  assert.equal(planned[3].mode, 'notify')
  // Appearance-only terrain matches the script rule; pure walkability matches L2 notify.
  assert.equal(planned[4].ruleId, 'appearance-harvest')
  assert.equal(planned[4].mode, 'script')
  assert.equal(planned[5].ruleId, 'walkability-high')
  assert.equal(planned[5].mode, 'notify')
  // Mixed appearance+walkability counts as walkability, not appearance.
  assert.equal(planned[6].ruleId, 'walkability-high')
})

test('attention rule threshold controls script vs notify and descriptions include rules/retention', () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 2,
    retentionMaxEvents: 321,
    attentionRules: [
      { id: 'quiet-script', when: { types: ['actor_moved'] }, level: 1, script: ['interact'] },
      { id: 'low-no-script', when: { types: ['actor_left'] }, level: 0 },
      { id: 'at-threshold', when: { types: ['actor_entered'] }, level: 2, script: ['interact'] },
    ],
  })
  const planned = planEventHandling(policy, [
    { type: 'actor_moved' },
    { type: 'actor_left' },
    { type: 'actor_entered' },
  ])
  assert.equal(planned[0].mode, 'script')
  assert.equal(planned[1].mode, 'ignore')
  assert.equal(planned[2].mode, 'notify')
  // At/above the threshold the script is present on the plan but does not run.
  assert.equal(planned[2].script.length, 1)

  const description = describePolicy(policy)
  assert.match(description, /retentionMaxEvents=321 \(50-5000\)/)
  assert.match(description, /attention levels: 0=silent, 1=low, 2=normal, 3=high, 4=special/)
  assert.match(description, /attentionRules \(3; evaluated first, first match wins\):/)
  assert.match(description, /attention\[0\] id=quiet-script: when types=actor_moved -> level=1, script=\[interact\]/)
  assert.match(description, /attention\[2\] id=at-threshold: when types=actor_entered -> level=2, script=\[interact\]/)
  const summary = summarizePolicy(policy)
  assert.match(summary, /^wakeAt=2; /)
  assert.match(summary, /attentionRules=3; retentionMaxEvents=321/)
})
