import test from 'node:test'
import assert from 'node:assert/strict'
import { applyPolicyPatch, defaultPolicy } from '../lib/adventure-policy.js'
import {
  ADVENTURE_PROMPT_ORDER,
  ADVENTURE_PROMPT_SECTION,
  buildAccountPrompt,
  buildControlPrompt,
  buildDelegatedPrompt,
} from '../lib/adventure-prompt.js'

test('control prompt documents generic actors, controls, events and standing rules', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /^## Adventure actor controller/)
  assert.match(prompt, /several human players and several AI controllers/)
  assert.match(prompt, /adventure_login: sign in with the account nickname and password/)
  assert.match(prompt, /adventure_logout: hide your character immediately/)
  assert.match(prompt, /There is no adventure_join/)
  assert.doesNotMatch(prompt, /adventure_join: create/)
  assert.match(prompt, /adventure_get_state/)
  assert.match(prompt, /adventure_move/)
  assert.match(prompt, /adventure_say/)
  assert.match(prompt, /adventure_event_policy/)
  assert.match(prompt, /actor_entered, actor_left, actor_moved, terrain_changed/)
  assert.match(prompt, /0 silent, 1 low, 2 normal, 3 high/)
  assert.match(prompt, /worldId world-7, actorId ai-1/)
  assert.match(prompt, /You may command only your bound actor/)
  assert.match(prompt, /Restarting the same worldId keeps the character/)
  assert.match(prompt, /Other agents may each have their own AI actor/)
  assert.match(prompt, /Current policy: wakeAt=2;/)
  assert.match(prompt, /Only its resume token \(never the password\) is stored locally/)
  assert.match(prompt, /auto-resume the saved account and take over this character's controller/)
  assert.match(prompt, /heartbeats/)
  assert.match(prompt, /hide.*after its grace period/)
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

test('control prompt explains the local solar time line and its longitude dependence', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /adventure_get_state:.*solar data/)
  assert.match(prompt, /Local solar time: 12:34 \(day\), daylight 93%/)
  assert.match(prompt, /follow your character's longitude \(east-west position\)/)
  assert.match(prompt, /not one global world day\/night flag/)
})

test('control prompt describes the survival controls and the public body line', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /adventure_interact:.*twig from a tree.*fresh water/)
  assert.match(prompt, /adventure_use_item: use one item from a hand/)
  assert.match(prompt, /adventure_rest: start, stop or toggle a short fire-side rest at a lit campfire/)
  assert.match(prompt, /Resting is not sleep/)
  assert.match(prompt, /adventure_sleep: start sleeping, request waking, or toggle sleeping/)
  assert.match(prompt, /Any actor can sleep anywhere; no campfire is required/)
  assert.match(prompt, /Sleep quality depends on your environment/)
  assert.match(prompt, /Ctrl\+R sleep/)
  assert.match(prompt, /committed minimum of 4\.0 game hours \(4 real minutes\)/)
  assert.match(prompt, /sleepCanWake is false/)
  assert.match(prompt, /There is no automatic wake/)
  assert.match(prompt, /call adventure_sleep \{sleeping:false\} to wake/)
  assert.match(prompt, /30 energy per game hour at sleep quality 1\.0/)
  assert.match(prompt, /independent of hidden health/)
  assert.doesNotMatch(prompt, /Moving, harvesting, using an item or resting wakes you automatically/)
  assert.match(prompt, /adventure_inventory: view your two 3-slot hands \(right_hand and left_hand\)/)
  assert.match(prompt, /one "Body:" line shows hydration, nutrition, temperature, energy \(your 精力\/fatigue; there is no attention stat\) and morale/)
  assert.match(prompt, /condition names with phases \(for example 流感\)/)
  assert.match(prompt, /resting when true/)
  assert.match(prompt, /sleeping with its public sleep quality/)
  assert.match(prompt, /sleepElapsed\/sleepCanWake progress/)
  assert.match(prompt, /sleeping \(sleep quality 0\.73; elapsed 1\.5\/4\.0 game hours; remaining 2\.5 game hours; cannot wake yet\)/)
  assert.match(prompt, /before sleepCanWake is true early wake requests and physical actions are refused/)
  assert.match(prompt, /there is no attention stat/)
  assert.match(prompt, /Hidden health, sleep debt and sleep reserve are not shown/)
})

test('bound control prompt shows account, character and takeover status', () => {
  const prompt = buildControlPrompt(
    defaultPolicy(),
    { worldId: 'world-7', actorId: 'ai-1' },
    {
      accountName: 'Nick',
      actorName: 'DeepSeek',
      worldName: 'Test World',
      notice: 'Another conversation took over control.',
    },
  )
  assert.match(prompt, /signed in as "Nick", character "DeepSeek" in world "Test World"/)
  assert.match(prompt, /Account notice: Another conversation took over control\./)
  assert.match(prompt, /Never auto-resume in a retry loop/)
})

test('unbound prompt asks for login and never for an ad-hoc character', () => {
  const prompt = buildAccountPrompt({
    credential: {
      accountName: 'Nick',
      actorId: 'ai-1',
      actorName: 'DeepSeek',
      worldId: 'world-7',
      worldName: 'Test World',
    },
    binding: { worldId: 'world-7', actorId: 'ai-1' },
    notice: 'Saved resume credential failed.',
  })
  assert.match(prompt, /^## Adventure account \(not signed in\)/)
  assert.match(prompt, /call adventure_login with the account nickname and password/)
  assert.match(prompt, /Add joinCode only for first-time registration/)
  assert.match(prompt, /no adventure_join or other tool that creates or claims an actor/)
  assert.match(prompt, /Saved resume credential \(auto-resume pending or failed\): account "Nick"/)
  assert.match(prompt, /old actor binding \(worldId world-7, actorId ai-1\)/)
  assert.match(prompt, /Account notice: Saved resume credential failed\./)
  assert.match(prompt, /never the password/)

  const empty = buildAccountPrompt()
  assert.match(empty, /No saved Adventure resume credential exists yet\./)
  assert.doesNotMatch(empty, /Saved resume credential \(auto-resume pending or failed\)/)
})

test('delegated subagents are told the main conversation owns the account', () => {
  const prompt = buildDelegatedPrompt()
  assert.match(prompt, /^## Adventure account \(main conversation only\)/)
  assert.match(prompt, /belong to the top-level conversation of this subagent tree/)
  assert.match(prompt, /must not call adventure_login, adventure_logout or any other Adventure tool/)
  assert.match(prompt, /report back to the main conversation/)
  assert.doesNotMatch(prompt, /Add joinCode/)
})
