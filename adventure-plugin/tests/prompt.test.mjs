import test from 'node:test'
import assert from 'node:assert/strict'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import {
  ADVENTURE_PROMPT_ORDER,
  ADVENTURE_PROMPT_SECTION,
  buildControlPrompt,
} from '../lib/adventure-prompt.js'

test('control prompt documents generic actors, controls, events and standing rules', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /^## Adventure actor controller/)
  assert.match(prompt, /several human players and several AI controllers/)
  assert.match(prompt, /adventure_join: create or reclaim your own AI actor/)
  assert.match(prompt, /adventure_get_state/)
  assert.match(prompt, /adventure_move/)
  assert.match(prompt, /adventure_say/)
  assert.match(prompt, /adventure_event_policy/)
  assert.match(prompt, /actor_entered, actor_left, actor_moved, terrain_changed/)
  assert.match(prompt, /0 silent, 1 low, 2 normal, 3 high/)
  assert.match(prompt, /worldId world-7, actorId ai-1/)
  assert.match(prompt, /You may command only your bound actor/)
  assert.match(prompt, /Restarting the same worldId reconnects/)
  assert.match(prompt, /Other agents may each have their own AI actor/)
  assert.match(prompt, /Current policy: wakeAt=2;/)
  assert.equal(ADVENTURE_PROMPT_SECTION, 'yam-adventure.control')
  assert.ok(Number.isFinite(ADVENTURE_PROMPT_ORDER))
})

test('control prompt reflects fixed actions and per-actor policy levels', () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 1,
    rules: {
      actor_entered: { level: 3, action: 'say', text: 'Welcome back' },
      actor_left: { action: 'follow' },
    },
  })
  const prompt = buildControlPrompt(policy)
  assert.match(prompt, /Current policy: wakeAt=1;/)
  assert.match(prompt, /actor_entered L3 say "Welcome back"/)
  assert.match(prompt, /actor_left L3 follow/)
  assert.match(prompt, /You are not currently bound to an actor/)
})
