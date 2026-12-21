import test from 'node:test'
import assert from 'node:assert/strict'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import {
  ADVENTURE_PROMPT_ORDER,
  ADVENTURE_PROMPT_SECTION,
  buildControlPrompt,
} from '../lib/adventure-prompt.js'

test('control prompt documents controls, event levels and standing rules', () => {
  const prompt = buildControlPrompt(defaultPolicy())
  assert.match(prompt, /^## Adventure companion controller/)
  assert.match(prompt, /adventure_join: join the currently running world/)
  assert.match(prompt, /adventure_get_state/)
  assert.match(prompt, /adventure_move/)
  assert.match(prompt, /adventure_say/)
  assert.match(prompt, /adventure_event_policy/)
  assert.match(prompt, /human_entered, human_left, human_moved, terrain_changed/)
  assert.match(prompt, /0 silent, 1 low, 2 normal, 3 high/)
  assert.match(prompt, /worldId and world name/)
  assert.match(prompt, /adventure_join to bind the new world/)
  assert.match(prompt, /Restarting the same worldId reconnects automatically/)
  assert.match(prompt, /Current policy: wakeAt=2;/)
  assert.match(prompt, /self-contained/)
  assert.match(prompt, /do not repeat the event text/)
  assert.equal(ADVENTURE_PROMPT_SECTION, 'yam-adventure.control')
  assert.ok(Number.isFinite(ADVENTURE_PROMPT_ORDER))
})

test('control prompt reflects fixed actions and their current levels', () => {
  const policy = applyPolicyPatch(defaultPolicy(), {
    wakeAt: 1,
    rules: {
      human_entered: { level: 3, action: 'say', text: 'Welcome back' },
      human_left: { action: 'follow' },
    },
  })
  const prompt = buildControlPrompt(policy)
  assert.match(prompt, /Current policy: wakeAt=1;/)
  assert.match(prompt, /human_entered L3 say "Welcome back"/)
  assert.match(prompt, /human_left L3 follow/)
})
