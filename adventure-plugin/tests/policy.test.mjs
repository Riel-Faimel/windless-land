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

test('default policy keeps routine actor movement quiet', () => {
  const policy = defaultPolicy()
  assert.equal(policy.wakeAt, 2)
  assert.deepEqual(Object.keys(policy.events), [...EVENT_TYPES])
  assert.equal(policy.events.actor_entered.level, 2)
  assert.equal(policy.events.actor_left.level, 3)
  assert.equal(policy.events.actor_moved.level, 1)
  assert.equal(policy.events.terrain_changed.level, 2)
  assert.equal(DEFAULT_EVENT_POLICY.version, 2)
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
  assert.deepEqual(planned.map((entry) => entry.mode), ['notify', 'notify'])
  assert.deepEqual(planned.map((entry) => entry.level), [2, 2])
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
