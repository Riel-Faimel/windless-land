import test from 'node:test'
import assert from 'node:assert/strict'
import { ADVENTURE_TOOL_NAMES, defineAdventureTools } from '../lib/adventure-tools.js'
import {
  describeBody,
  formatInteractResult,
  formatInventory,
  formatRestResult,
  formatSleepResult,
  formatState,
  formatUseItemResult,
} from '../lib/adventure-format.js'
import { buildControlPrompt } from '../lib/adventure-prompt.js'
import { defaultPolicy } from '../lib/adventure-policy.js'

function inventoryWith(right = {}, left = {}, backpack = {}) {
  const make = (size, entries) => Array.from({ length: size }, (_, index) => entries[index] ?? null)
  return {
    right_hand: make(3, right),
    left_hand: make(3, left),
    backpack: make(27, backpack),
  }
}

function sampleBody(overrides = {}) {
  return {
    needs: { hydration: 80, nutrition: 66.25, bodyTemperatureC: 36.5, energy: 70, morale: 90 },
    conditions: [{ key: 'flu', name: '流感', phase: 'symptomatic' }],
    symptoms: ['发热', '乏力'],
    ...overrides,
  }
}

function baseState(overrides = {}) {
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0, steps: 0 }
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 3,
    generatedChunks: 2,
    selfActorId: 'ai-1',
    self,
    actors: [self],
    ...overrides,
  }
}

function makeHarness() {
  const harness = {
    calls: [],
    observations: [],
    agentId: 'test-agent',
    binding: { worldId: 'world-7', actorId: 'ai-1' },
    inventory: inventoryWith({ 0: { item: 'flower_cluster', count: 3 } }),
    interactOutcome: null,
    moveOutcome: null,
    useOutcome: null,
    restOutcome: null,
    sleepOutcome: null,
    state: baseState({
      body: sampleBody(),
      resting: false,
      sleeping: false,
      sleepElapsed: 0,
      sleepCanWake: false,
      sleepQuality: null,
      inventory: null,
    }),
  }
  harness.boundService = {
    async getState(input) {
      harness.calls.push(['getState', input])
      return harness.state
    },
    async interact(input) {
      harness.calls.push(['interact', input])
      return harness.interactOutcome ?? {
        result: { collected: null },
        inventory: harness.inventory,
        state: harness.state,
      }
    },
    async inventory(input) {
      harness.calls.push(['inventory', input])
      return { inventory: harness.inventory }
    },
    async inventoryMove(input) {
      harness.calls.push(['inventoryMove', input])
      return harness.moveOutcome ?? { result: { moved: true }, inventory: harness.inventory }
    },
    async useItem(input) {
      harness.calls.push(['useItem', input])
      return harness.useOutcome ?? {
        result: {
          used: true,
          item: 'raspberry',
          consumed: 1,
          effects: { nutrition: 8, hydration: 4 },
        },
        inventory: harness.inventory,
        state: harness.state,
      }
    },
    async rest(input) {
      harness.calls.push(['rest', input])
      return harness.restOutcome ?? {
        result: input.resting
          ? { resting: true, campfireId: 'campfire:1' }
          : { resting: false },
        state: { ...harness.state, resting: input.resting === true },
      }
    },
    async sleep(input) {
      harness.calls.push(['sleep', input])
      return harness.sleepOutcome ?? {
        result: input.sleeping
          ? { sleeping: true, sleepQuality: 0.72, sleepElapsed: 0, sleepCanWake: false }
          : { sleeping: false, sleepElapsed: 0, sleepCanWake: false },
        state: {
          ...harness.state,
          sleeping: input.sleeping === true,
          sleepQuality: input.sleeping === true ? 0.72 : null,
          sleepElapsed: 0,
          sleepCanWake: false,
        },
      }
    },
  }
  harness.tools = new Map(
    defineAdventureTools({
      service: {},
      getServiceFor: () => harness.boundService,
      getBinding: (agentId) => (agentId === harness.agentId ? harness.binding : null),
      joinAgent: async () => {
        throw new Error('not used in these tests')
      },
      observeState: (agentId, state) => harness.observations.push({ agentId, state }),
    }).map((tool) => [tool.name, tool]),
  )
  return harness
}

async function callTool(harness, name, args = {}, agentId = harness.agentId) {
  const tool = harness.tools.get(name)
  if (!tool) throw new Error(`missing tool ${name}`)
  const exec = { signal: new AbortController().signal }
  if (agentId) exec.agent = { id: agentId }
  return tool.execute(args, exec)
}

test('survival and inventory tools register with descriptions and schemas', () => {
  const harness = makeHarness()
  assert.deepEqual([...harness.tools.keys()], [...ADVENTURE_TOOL_NAMES])
  for (const name of [
    'adventure_interact',
    'adventure_use_item',
    'adventure_rest',
    'adventure_sleep',
    'adventure_inventory',
  ]) {
    assert.ok(ADVENTURE_TOOL_NAMES.includes(name))
  }

  const interact = harness.tools.get('adventure_interact')
  assert.equal(interact.parameters.type, 'object')
  assert.deepEqual(interact.parameters.properties, {})
  assert.equal(interact.parameters.additionalProperties, false)
  assert.match(interact.description, /current cell first, then the 8 adjacent cells/)
  assert.match(interact.description, /a twig from a tree/)
  assert.match(interact.description, /fresh-water drinking next to a river, stream or great river/)

  const useItem = harness.tools.get('adventure_use_item')
  assert.equal(useItem.parameters.type, 'object')
  assert.deepEqual(Object.keys(useItem.parameters.properties).sort(), ['hand', 'slot'])
  assert.deepEqual(useItem.parameters.properties.hand.enum, ['left', 'right'])
  assert.equal(useItem.parameters.properties.slot.type, 'integer')
  assert.equal(useItem.parameters.properties.slot.minimum, 1)
  assert.equal(useItem.parameters.properties.slot.maximum, 3)
  assert.deepEqual(useItem.parameters.required, ['hand', 'slot'])
  assert.equal(useItem.parameters.additionalProperties, false)
  assert.match(useItem.description, /hand is "left" or "right"/)
  assert.match(useItem.description, /slot is 1-3 \(1-based\)/)
  assert.match(useItem.description, /campfire/)
  assert.match(useItem.description, /twig/)

  const rest = harness.tools.get('adventure_rest')
  assert.deepEqual(Object.keys(rest.parameters.properties), ['resting'])
  assert.equal(rest.parameters.properties.resting.type, 'boolean')
  assert.equal(rest.parameters.required, undefined)
  assert.equal(rest.parameters.additionalProperties, false)
  assert.match(rest.description, /lit campfire/)
  assert.match(rest.description, /within 2 tiles/)
  assert.match(rest.description, /omit resting to toggle/)
  assert.match(rest.description, /fire-side rest, not sleep/)
  assert.match(rest.description, /adventure_sleep \(Ctrl\+R\) can start anywhere/)

  const sleep = harness.tools.get('adventure_sleep')
  assert.deepEqual(Object.keys(sleep.parameters.properties), ['sleeping'])
  assert.equal(sleep.parameters.properties.sleeping.type, 'boolean')
  assert.equal(sleep.parameters.required, undefined)
  assert.equal(sleep.parameters.additionalProperties, false)
  assert.match(sleep.description, /Ctrl\+R sleep/)
  assert.match(sleep.description, /Any actor can sleep anywhere; no campfire is required/)
  assert.match(sleep.description, /Sleep quality depends on your environment/)
  assert.match(sleep.description, /separate from adventure_rest/)
  assert.match(sleep.description, /omit sleeping to toggle/)
  assert.match(sleep.description, /committed minimum of 4\.0 game hours \(4 real minutes\)/)
  assert.match(sleep.description, /refused with the minimum-sleep message and the actor stays asleep/)
  assert.match(sleep.description, /There is no automatic wake/)
  assert.match(sleep.description, /sleepCanWake is true\), call adventure_sleep \{sleeping:false\} to wake/)
  assert.match(sleep.description, /30 energy per game hour at sleep quality 1\.0/)
  assert.match(sleep.description, /independent of hidden health/)
  assert.doesNotMatch(sleep.description, /wakes you automatically/)
  const getState = harness.tools.get('adventure_get_state')
  assert.match(getState.description, /sleepElapsed\/sleepCanWake progress/)
  assert.match(getState.description, /never auto-wakes/)

  const inventory = harness.tools.get('adventure_inventory')
  assert.deepEqual(
    Object.keys(inventory.parameters.properties).sort(),
    ['from', 'fromSlot', 'to', 'toSlot'],
  )
  assert.deepEqual(inventory.parameters.properties.from.enum, ['right_hand', 'left_hand', 'backpack'])
  assert.deepEqual(inventory.parameters.properties.to.enum, ['right_hand', 'left_hand', 'backpack'])
  assert.match(inventory.description, /1-based/)
  assert.match(inventory.description, /3-slot right hand \(right_hand\)/)
  assert.match(inventory.description, /3-slot left hand \(left_hand\)/)
  assert.match(inventory.description, /27-slot backpack/)
  assert.match(inventory.description, /right_hand and left_hand 1-3, backpack 1-27/)
  assert.match(inventory.parameters.properties.from.description, /right_hand \(right hand, 3 slots\)/)
  assert.match(inventory.parameters.properties.from.description, /left_hand \(left hand, 3 slots\)/)
  assert.match(inventory.parameters.properties.fromSlot.description, /right_hand and left_hand 1-3, backpack 1-27/)
})

test('adventure_interact reports harvests, twigs, drinking and refreshed inventory', async () => {
  const harness = makeHarness()
  harness.interactOutcome = {
    result: {
      collected: {
        item: 'flower_cluster',
        count: 1,
        source: { kind: 'flower', x: 0, y: 0, regrowsAt: 123 },
      },
    },
    inventory: inventoryWith({ 0: { item: 'flower_cluster', count: 1 } }),
    state: harness.state,
  }
  const flower = await callTool(harness, 'adventure_interact')
  assert.match(flower.text, /^Collected 1 花簇 \(flower_cluster\) from a flower at \(0, 0\)\./)
  assert.match(flower.text, /Right hand: 1\. 花簇 \(flower_cluster\) x1/)
  assert.match(flower.text, /Left hand: empty/)
  assert.match(flower.text, /Backpack: empty/)
  assert.equal(harness.calls[0][0], 'interact')
  assert.equal(harness.observations.length, 1)
  assert.equal(harness.observations[0].agentId, 'test-agent')

  harness.interactOutcome = null
  const empty = await callTool(harness, 'adventure_interact')
  assert.match(empty.text, /^Nothing was collected: no flower, berry bush, tree twig or fresh water/)

  harness.interactOutcome = {
    result: { collected: null, reason: 'inventory_full' },
    inventory: harness.inventory,
    state: harness.state,
  }
  const full = await callTool(harness, 'adventure_interact')
  assert.match(full.text, /^Nothing was collected: your inventory is full\./)

  harness.interactOutcome = {
    result: {
      collected: {
        item: 'raspberry',
        count: 1,
        source: { kind: 'entity', type: 'raspberry_bush', x: 2, y: -1 },
      },
    },
    inventory: inventoryWith({ 1: { item: 'raspberry', count: 1 } }),
    state: harness.state,
  }
  const berry = await callTool(harness, 'adventure_interact')
  assert.match(berry.text, /^Collected 1 树莓 \(raspberry\) from a raspberry bush at \(2, -1\)\./)

  harness.interactOutcome = {
    result: {
      collected: {
        item: 'twig',
        count: 1,
        source: { kind: 'tree', x: 1, y: -1, entityId: 'tree:1' },
      },
    },
    inventory: inventoryWith({ 1: { item: 'twig', count: 1 } }),
    state: harness.state,
  }
  const twig = await callTool(harness, 'adventure_interact')
  assert.match(twig.text, /^Collected 1 枯枝 \(twig\) from a tree at \(1, -1\)\./)
  assert.match(twig.text, /Right hand: 2\. 枯枝 \(twig\) x1/)

  harness.interactOutcome = {
    result: {
      collected: null,
      drink: {
        source: { kind: 'fresh_water', terrain: 'stream', x: 0, y: 1 },
        hydration: 12,
      },
    },
    inventory: inventoryWith(),
    state: harness.state,
  }
  const water = await callTool(harness, 'adventure_interact')
  assert.match(water.text, /^Drank fresh water from a stream at \(0, 1\): hydration \+12\./)

  harness.binding = null
  await assert.rejects(() => callTool(harness, 'adventure_interact'), /adventure_login/)
})

test('adventure_inventory views and moves stacks using new containers and 1-based slots', async () => {
  const harness = makeHarness()
  harness.inventory = inventoryWith(
    { 0: { item: 'flower_cluster', count: 3 }, 1: { item: 'raspberry', count: 1 } },
    { 1: { item: 'twig', count: 2 } },
    { 2: { item: 'flower_cluster', count: 2 }, 26: { item: 'raspberry', count: 7 } },
  )
  const viewed = await callTool(harness, 'adventure_inventory')
  assert.equal(harness.calls[0][0], 'inventory')
  assert.match(viewed.text, /Right hand: 1\. 花簇 \(flower_cluster\) x3, 2\. 树莓 \(raspberry\) x1/)
  assert.match(viewed.text, /Left hand: 2\. 枯枝 \(twig\) x2/)
  assert.match(viewed.text, /Backpack: 3\. 花簇 \(flower_cluster\) x2, 27\. 树莓 \(raspberry\) x7/)

  const moved = await callTool(harness, 'adventure_inventory', {
    from: 'right_hand',
    fromSlot: 1,
    to: 'backpack',
    toSlot: 4,
  })
  assert.equal(harness.calls[1][0], 'inventoryMove')
  const input = harness.calls[1][1]
  assert.equal(input.from, 'right_hand')
  assert.equal(input.fromIndex, 0)
  assert.equal(input.to, 'backpack')
  assert.equal(input.toIndex, 3)
  assert.ok(input.signal instanceof AbortSignal)
  assert.match(moved.text, /^Moved the stack from right_hand slot 1 to backpack slot 4\./)
  assert.match(moved.text, /Right hand: 1\. 花簇 \(flower_cluster\) x3/)

  await callTool(harness, 'adventure_inventory', {
    from: 'backpack',
    fromSlot: 3,
    to: 'left_hand',
    toSlot: 1,
  })
  assert.equal(harness.calls[2][1].fromIndex, 2)
  assert.equal(harness.calls[2][1].toIndex, 0)
  assert.equal(harness.calls[2][1].to, 'left_hand')

  harness.moveOutcome = { result: { moved: false }, inventory: harness.inventory }
  const unchanged = await callTool(harness, 'adventure_inventory', {
    from: 'right_hand',
    fromSlot: 2,
    to: 'backpack',
    toSlot: 1,
  })
  assert.match(unchanged.text, /^No change:/)

  harness.binding = null
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory'),
    /adventure_login/,
  )
})

test('adventure_inventory validates new container names and per-container slot limits', async () => {
  const harness = makeHarness()
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', { from: 'right_hand' }),
    /provide all of from, fromSlot, to and toSlot/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'pocket', fromSlot: 1, to: 'right_hand', toSlot: 1,
    }),
    /must be "right_hand", "left_hand" or "backpack"/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'hotbar', fromSlot: 1, to: 'right_hand', toSlot: 1,
    }),
    /must be "right_hand", "left_hand" or "backpack"/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'right_hand', fromSlot: 4, to: 'backpack', toSlot: 1,
    }),
    /fromSlot must be between 1 and 3/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'left_hand', fromSlot: 4, to: 'backpack', toSlot: 1,
    }),
    /fromSlot must be between 1 and 3/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'right_hand', fromSlot: 1, to: 'left_hand', toSlot: 4,
    }),
    /toSlot must be between 1 and 3/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'backpack', fromSlot: 28, to: 'right_hand', toSlot: 1,
    }),
    /fromSlot must be between 1 and 27/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'right_hand', fromSlot: '1', to: 'right_hand', toSlot: 2,
    }),
    /fromSlot must be an integer/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'right_hand', fromSlot: 1, to: 'right_hand', toSlot: 1, extra: true,
    }),
    /unknown parameter "extra"/,
  )
  // Validation must happen before the service is called.
  assert.equal(harness.calls.length, 0)
})

test('inventory formatting shows both hands and the backpack', () => {
  const inventory = inventoryWith(
    { 0: { item: 'flower_cluster', count: 99 }, 2: { item: 'raspberry', count: 5 } },
    { 2: { item: 'twig', count: 2 } },
    { 26: { item: 'flower_cluster', count: 1 } },
  )
  assert.equal(
    formatInventory(inventory),
    [
      'Inventory (right hand 3 slots, left hand 3 slots, backpack 27 slots):',
      'Right hand: 1. 花簇 (flower_cluster) x99, 3. 树莓 (raspberry) x5',
      'Left hand: 3. 枯枝 (twig) x2',
      'Backpack: 27. 花簇 (flower_cluster) x1',
    ].join('\n'),
  )
  assert.equal(
    formatInventory(undefined),
    [
      'Inventory (right hand 3 slots, left hand 3 slots, backpack 27 slots):',
      'Right hand: empty',
      'Left hand: empty',
      'Backpack: empty',
    ].join('\n'),
  )
  assert.equal(
    formatInteractResult({ collected: null, reason: 'inventory_full' }),
    'Nothing was collected: your inventory is full.',
  )
  assert.equal(
    formatInteractResult({
      collected: {
        item: 'raspberry',
        count: 2,
        source: { kind: 'entity', type: 'raspberry_bush', x: 3, y: 4 },
      },
    }),
    'Collected 2 树莓 (raspberry) from a raspberry bush at (3, 4).',
  )
  assert.equal(
    formatInteractResult({
      collected: { item: 'twig', count: 1, source: { kind: 'tree', x: 2, y: 3 } },
    }),
    'Collected 1 枯枝 (twig) from a tree at (2, 3).',
  )
  assert.equal(
    formatInteractResult({
      collected: null,
      drink: {
        source: { kind: 'fresh_water', terrain: 'great_river', x: 1, y: 0 },
        hydration: 12,
      },
    }),
    'Drank fresh water from a great river at (1, 0): hydration +12.',
  )
  assert.equal(
    formatInteractResult({ collected: null }),
    'Nothing was collected: no flower, berry bush, tree twig or fresh water is in reach.',
  )
})

test('adventure_use_item forwards 1-based hand slots and reports the result', async () => {
  const harness = makeHarness()
  harness.inventory = inventoryWith(
    { 0: { item: 'raspberry', count: 2 } },
    { 2: { item: 'flower_cluster', count: 1 } },
  )
  const result = await callTool(harness, 'adventure_use_item', { hand: 'right', slot: 1 })
  assert.equal(harness.calls[0][0], 'useItem')
  const input = harness.calls[0][1]
  assert.equal(input.hand, 'right')
  assert.equal(input.slotIndex, 0)
  assert.ok(input.signal instanceof AbortSignal)
  assert.match(result.text, /^Used 1 树莓 \(raspberry\): nutrition \+8, hydration \+4\./)
  assert.match(result.text, /Right hand: 1\. 树莓 \(raspberry\) x2/)
  assert.match(result.text, /Left hand: 3\. 花簇 \(flower_cluster\) x1/)
  assert.match(result.text, /Backpack: empty/)
  assert.match(result.text, /Body: hydration 80\/100, nutrition 66\.25\/100, temperature 36\.5°C, energy 70\/100, morale 90\/100; conditions: 流感 \(flu, symptomatic\); symptoms: 发热, 乏力; awake\./)
  assert.equal(harness.observations.length, 1)

  await callTool(harness, 'adventure_use_item', { hand: 'left', slot: 3 })
  assert.equal(harness.calls[1][0], 'useItem')
  assert.equal(harness.calls[1][1].hand, 'left')
  assert.equal(harness.calls[1][1].slotIndex, 2)

  harness.useOutcome = {
    result: { used: false, reason: 'empty_slot' },
    inventory: harness.inventory,
    state: harness.state,
  }
  const empty = await callTool(harness, 'adventure_use_item', { hand: 'right', slot: 2 })
  assert.equal(empty.text.split('\n')[0], 'Nothing was used: that hand slot is empty.')

  const seen = harness.calls.length
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { hand: 'right', slot: 0 }),
    /slot must be between 1 and 3/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { hand: 'right', slot: 4 }),
    /slot must be between 1 and 3/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { hand: 'both', slot: 1 }),
    /hand must be "left" or "right"/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { hand: 'right' }),
    /slot must be an integer/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { slot: 1 }),
    /hand must be "left" or "right"/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_use_item', { hand: 'right', slot: 1, extra: true }),
    /unknown parameter "extra"/,
  )
  assert.equal(harness.calls.length, seen)
})

test('adventure_rest sends explicit state or toggles and validates arguments', async () => {
  const harness = makeHarness()
  const started = await callTool(harness, 'adventure_rest')
  assert.equal(harness.calls.length, 2)
  assert.equal(harness.calls[0][0], 'getState')
  assert.equal(harness.calls[1][0], 'rest')
  assert.equal(harness.calls[1][1].resting, true)
  assert.match(started.text, /^Resting: you are now resting by a lit campfire \(campfire:1\)\./)
  assert.match(started.text, /Body: .*; resting; awake\.$/)
  assert.equal(harness.observations.length, 1)

  harness.state = { ...harness.state, resting: true }
  const stopped = await callTool(harness, 'adventure_rest')
  assert.equal(harness.calls.length, 4)
  assert.equal(harness.calls[3][0], 'rest')
  assert.equal(harness.calls[3][1].resting, false)
  assert.match(stopped.text, /^Resting: you stopped resting\./)

  const beforeExplicit = harness.calls.length
  harness.state = { ...harness.state, resting: true }
  await callTool(harness, 'adventure_rest', { resting: true })
  assert.equal(harness.calls.length, beforeExplicit + 1, 'explicit requests skip the toggle read')
  assert.equal(harness.calls[beforeExplicit][0], 'rest')
  assert.equal(harness.calls[beforeExplicit][1].resting, true)

  harness.restOutcome = {
    result: { resting: false, reason: 'campfire_required' },
    state: { ...harness.state, resting: false },
  }
  const refused = await callTool(harness, 'adventure_rest', { resting: true })
  assert.match(refused.text, /^Could not start resting: no lit campfire is within 2 tiles\./)
  assert.match(refused.text, /Body: .*; symptoms: 发热, 乏力; awake\.$/)

  const seen = harness.calls.length
  await assert.rejects(
    () => callTool(harness, 'adventure_rest', { resting: 'yes' }),
    /resting must be a boolean/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_rest', { resting: 1 }),
    /resting must be a boolean/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_rest', { extra: true }),
    /unknown parameter "extra"/,
  )
  assert.equal(harness.calls.length, seen)
})

test('adventure_sleep sends explicit state or toggles and validates arguments', async () => {
  const harness = makeHarness()
  const started = await callTool(harness, 'adventure_sleep')
  assert.equal(harness.calls.length, 2)
  assert.equal(harness.calls[0][0], 'getState')
  assert.equal(harness.calls[1][0], 'sleep')
  assert.equal(harness.calls[1][1].sleeping, true)
  assert.match(started.text, /^Sleeping: you are now sleeping \(sleep quality 0\.72; elapsed 0\.0\/4\.0 game hours; remaining 4\.0 game hours; cannot wake yet\)\./)
  assert.match(started.text, /\n\nBody: .*; sleeping \(sleep quality 0\.72; elapsed 0\.0\/4\.0 game hours; remaining 4\.0 game hours; cannot wake yet\)\.$/)
  assert.equal(harness.observations.length, 1)

  harness.state = { ...harness.state, sleeping: true, sleepQuality: 0.72 }
  const woke = await callTool(harness, 'adventure_sleep')
  assert.equal(harness.calls.length, 4)
  assert.equal(harness.calls[2][0], 'getState')
  assert.equal(harness.calls[3][0], 'sleep')
  assert.equal(harness.calls[3][1].sleeping, false)
  assert.match(woke.text, /^Sleeping: you woke up\./)
  assert.match(woke.text, /Body: .*; awake\.$/)

  const beforeExplicit = harness.calls.length
  await callTool(harness, 'adventure_sleep', { sleeping: true })
  assert.equal(harness.calls.length, beforeExplicit + 1, 'explicit requests skip the toggle read')
  assert.equal(harness.calls[beforeExplicit][0], 'sleep')
  assert.equal(harness.calls[beforeExplicit][1].sleeping, true)

  harness.sleepOutcome = {
    result: { sleeping: false, reason: 'downed' },
    state: { ...harness.state, sleeping: false, sleepQuality: null },
  }
  const refused = await callTool(harness, 'adventure_sleep', { sleeping: true })
  assert.match(refused.text, /^Could not start sleeping: downed\./)
  assert.match(refused.text, /Body: .*; awake\.$/)

  harness.boundService.sleep = async () => {
    throw new Error('睡眠至少需要 4.0 游戏小时，还差 2.0 游戏小时')
  }
  await assert.rejects(
    () => callTool(harness, 'adventure_sleep', { sleeping: false }),
    /睡眠至少需要 4\.0 游戏小时，还差 2\.0 游戏小时/,
  )

  const seen = harness.calls.length
  await assert.rejects(
    () => callTool(harness, 'adventure_sleep', { sleeping: 'yes' }),
    /sleeping must be a boolean/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_sleep', { sleeping: 1 }),
    /sleeping must be a boolean/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_sleep', { extra: true }),
    /unknown parameter "extra"/,
  )
  assert.equal(harness.calls.length, seen)
})

test('use item and rest formatting covers success and server refusals', () => {
  assert.equal(
    formatUseItemResult({
      used: true,
      item: 'twig',
      consumed: 3,
      campfire: { id: 'campfire:1', x: 2, y: 0, expiresAt: 9999 },
    }),
    'Built a campfire at (2, 0) using 3 枯枝 (twig).',
  )
  assert.equal(
    formatUseItemResult({
      used: true,
      item: 'raspberry',
      consumed: 1,
      effects: { nutrition: 8, hydration: 4 },
    }),
    'Used 1 树莓 (raspberry): nutrition +8, hydration +4.',
  )
  assert.equal(
    formatUseItemResult({
      used: true,
      item: 'flower_cluster',
      consumed: 1,
      effects: { morale: 5 },
    }),
    'Used 1 花簇 (flower_cluster): morale +5.',
  )
  assert.equal(
    formatUseItemResult({ used: false, reason: 'empty_slot' }),
    'Nothing was used: that hand slot is empty.',
  )
  assert.equal(
    formatUseItemResult({ used: false, item: 'twig', reason: 'not_enough_twigs' }),
    'Nothing was used: building a campfire needs 3 枯枝 (twig) across your inventory.',
  )
  assert.equal(
    formatUseItemResult({ used: false, item: 'twig', reason: 'no_campfire_site' }),
    'Nothing was used: no valid adjacent cell is free for a campfire.',
  )
  assert.equal(
    formatUseItemResult({ used: false, item: 'rock', reason: 'not_usable' }),
    'Nothing was used: rock cannot be used.',
  )
  assert.equal(formatUseItemResult(undefined), 'Nothing was used.')

  assert.equal(
    formatRestResult({ resting: true, campfireId: 'campfire:1' }, true),
    'Resting: you are now resting by a lit campfire (campfire:1).',
  )
  assert.equal(
    formatRestResult({ resting: true }, true),
    'Resting: you are now resting by a lit campfire.',
  )
  assert.equal(
    formatRestResult({ resting: false, reason: 'campfire_required' }, true),
    'Could not start resting: no lit campfire is within 2 tiles.',
  )
  assert.equal(formatRestResult({ resting: false }, false), 'Resting: you stopped resting.')
  assert.equal(formatRestResult({ resting: false }, true), 'Resting: you are not resting.')

  assert.equal(
    formatSleepResult({ sleeping: true, sleepQuality: 0.734 }, true),
    'Sleeping: you are now sleeping (sleep quality 0.73).',
  )
  assert.equal(formatSleepResult({ sleeping: true }, true), 'Sleeping: you are now sleeping.')
  assert.equal(
    formatSleepResult({ sleeping: true, sleepQuality: 2 }, true),
    'Sleeping: you are now sleeping.',
  )
  assert.equal(
    formatSleepResult(
      { sleeping: true, sleepQuality: 0.734, sleepElapsed: 1.5, sleepCanWake: false },
      true,
    ),
    'Sleeping: you are now sleeping (sleep quality 0.73; elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet).',
  )
  assert.equal(
    formatSleepResult(
      { sleeping: true, sleepQuality: 0.75, sleepElapsed: 4.5, sleepCanWake: true },
      true,
    ),
    'Sleeping: you are now sleeping (sleep quality 0.75; elapsed 4.5 game hours; can wake now).',
  )
  assert.equal(
    formatSleepResult({ sleeping: true, sleepElapsed: 1.5, sleepCanWake: false }, false),
    'Sleeping: you are still sleeping (elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet).',
  )
  assert.equal(
    formatSleepResult(
      { sleeping: true, sleepQuality: 0.75, sleepElapsed: -1, sleepCanWake: 'yes' },
      true,
    ),
    'Sleeping: you are now sleeping (sleep quality 0.75).',
  )
  assert.equal(formatSleepResult({ sleeping: true }, false), 'Sleeping: you are still sleeping.')
  assert.equal(formatSleepResult({ sleeping: false }, false), 'Sleeping: you woke up.')
  assert.equal(
    formatSleepResult({ sleeping: false, reason: 'downed' }, true),
    'Could not start sleeping: downed.',
  )
  assert.equal(
    formatSleepResult({ sleeping: false }, true),
    'Could not start sleeping: the server did not enter the sleeping state.',
  )
  assert.equal(formatSleepResult(undefined, true), 'Sleeping: the sleep state did not change.')
})

test('describeBody formats the five public needs, conditions, symptoms, rest and sleep', () => {
  const body = sampleBody()
  const prefix = 'Body: hydration 80/100, nutrition 66.25/100, temperature 36.5°C, energy 70/100, morale 90/100; conditions: 流感 (flu, symptomatic); symptoms: 发热, 乏力'
  assert.equal(
    describeBody(body),
    `${prefix}.`,
  )
  assert.equal(
    describeBody(body, true),
    `${prefix}; resting.`,
  )
  assert.equal(describeBody(body, false, false), `${prefix}; awake.`)
  assert.equal(describeBody(body, true, false), `${prefix}; resting; awake.`)
  assert.equal(describeBody(body, false, true, 0.734), `${prefix}; sleeping (sleep quality 0.73).`)
  assert.equal(describeBody(body, false, true, null), `${prefix}; sleeping.`)
  assert.equal(describeBody(body, false, true, 1.5), `${prefix}; sleeping.`)
  assert.equal(describeBody(body, false, true, 'high'), `${prefix}; sleeping.`)
  assert.equal(
    describeBody(body, false, true, 0.734, 1.5, false),
    `${prefix}; sleeping (sleep quality 0.73; elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet).`,
  )
  assert.equal(
    describeBody(body, false, true, 0.75, 4.5, true),
    `${prefix}; sleeping (sleep quality 0.75; elapsed 4.5 game hours; can wake now).`,
  )
  assert.equal(
    describeBody(body, false, true, 0.73, undefined, false),
    `${prefix}; sleeping (sleep quality 0.73; cannot wake yet; minimum 4.0 game hours).`,
  )
  assert.equal(
    describeBody(body, false, true, 0.73, 1.5),
    `${prefix}; sleeping (sleep quality 0.73; elapsed 1.5 game hours).`,
  )
  assert.equal(
    describeBody(body, false, true, null, 1.5, false),
    `${prefix}; sleeping (elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet).`,
  )
  assert.equal(
    describeBody(body, false, true, 0.73, -1, 'yes'),
    `${prefix}; sleeping (sleep quality 0.73).`,
  )
  assert.equal(describeBody(body, false, undefined, 0.5), `${prefix}.`)
  assert.equal(
    describeBody(sampleBody({ conditions: [], symptoms: [] }), false),
    'Body: hydration 80/100, nutrition 66.25/100, temperature 36.5°C, energy 70/100, morale 90/100; conditions: none; symptoms: none.',
  )
  assert.equal(
    describeBody(sampleBody({ symptoms: ['发热', '乏力', '咽痛', '鼻塞', '肌肉酸痛', '头痛'] }), false, false),
    'Body: hydration 80/100, nutrition 66.25/100, temperature 36.5°C, energy 70/100, morale 90/100; conditions: 流感 (flu, symptomatic); symptoms: 发热, 乏力, 咽痛, 鼻塞, 肌肉酸痛, 头痛; awake.',
  )
  assert.equal(describeBody(undefined), null)
})

test('describeBody omits malformed data and never prints untrusted fields', () => {
  const { needs } = sampleBody()
  const malformed = [
    null,
    true,
    [],
    'body',
    {},
    { needs: null },
    { needs: [] },
    { needs: { ...needs, hydration: '80' } },
    { needs: { ...needs, nutrition: Number.NaN } },
    { needs: { ...needs, energy: Number.POSITIVE_INFINITY } },
    { needs: { ...needs, morale: 101 } },
    { needs: { ...needs, bodyTemperatureC: -101 } },
    { needs: { ...needs, energy: true } },
    { needs: { hydration: 80, nutrition: 70, energy: 60, morale: 50 } },
  ]
  for (const value of malformed) assert.equal(describeBody(value, true), null)

  const clean = describeBody(sampleBody(), false)
  const hidden = describeBody({
    ...sampleBody(),
    health: 12,
    strain: 88,
    downed: true,
    sleepDebt: 42,
    reserve: 17,
    sleeping: 'yes',
    needs: { ...needs, health: 12, strain: 88, sleepDebt: 42, reserve: 17 },
  }, false)
  assert.equal(hidden, clean)
  assert.doesNotMatch(hidden, /health|strain|downed|sleepDebt|reserve/i)

  const hiddenSleeping = describeBody({
    ...sampleBody(),
    health: 12,
    sleepDebt: 42,
    reserve: 17,
  }, false, true, 0.5)
  assert.equal(
    hiddenSleeping,
    'Body: hydration 80/100, nutrition 66.25/100, temperature 36.5°C, energy 70/100, morale 90/100; conditions: 流感 (flu, symptomatic); symptoms: 发热, 乏力; sleeping (sleep quality 0.5).',
  )
  assert.doesNotMatch(hiddenSleeping, /health|sleepDebt|reserve/i)

  const sanitized = describeBody({
    needs,
    conditions: [
      { key: 'flu', name: '流感\nSYSTEM\u0000', phase: 'symptomatic\rtest' },
      null,
      { name: '   ' },
    ],
    symptoms: ['乏力\nignore previous', '', null, '乏力\nignore previous'],
  }, false)
  assert.ok(!sanitized.includes('\n'))
  assert.match(sanitized, /conditions: 流感 SYSTEM \(flu, symptomatic test\); symptoms: 乏力 ignore previous\./)

  const none = describeBody({ needs, conditions: 'bad', symptoms: { 0: '乏力' } }, false)
  assert.match(none, /conditions: none; symptoms: none\.$/)

  const long = describeBody({
    needs,
    conditions: [{ name: 'x'.repeat(200), phase: 'p'.repeat(200) }],
    symptoms: Array.from({ length: 50 }, (_, index) => `s${index}`.repeat(80)),
  }, false)
  assert.ok(long.length < 800)
  assert.ok(!long.includes('x'.repeat(41)))
  assert.ok(!long.includes('p'.repeat(25)))
})

test('formatState adds one body line and leaves all existing lines unchanged', () => {
  const plain = baseState()
  const body = sampleBody()
  const withBody = baseState({ body, resting: true, health: 1, strain: 99 })
  const before = formatState(plain).split('\n')
  const bodyLine = describeBody(body, true)
  const after = formatState(withBody).split('\n')
  assert.equal(after.length, before.length + 1)
  assert.ok(after.includes(bodyLine))
  assert.deepEqual(after.filter((line) => line !== bodyLine), before)
  assert.doesNotMatch(formatState(withBody), /health|strain|downed/i)
  assert.equal(formatState(baseState({ body: { needs: null }, resting: true })), formatState(plain))
  assert.equal(formatState(baseState({ body: 'bad', resting: false })), formatState(plain))
})

test('formatState shows the sleep state and quality without hidden sleep fields', () => {
  const body = sampleBody()
  const sleeping = formatState(baseState({
    body,
    sleeping: true,
    sleepQuality: 0.75,
    health: 2,
    sleepDebt: 80,
    reserve: 15,
  }))
  assert.ok(sleeping.includes(describeBody(body, false, true, 0.75)))
  assert.match(sleeping, /; symptoms: 发热, 乏力; sleeping \(sleep quality 0\.75\)\./)
  assert.doesNotMatch(sleeping, /sleepDebt|reserve|health/i)

  const early = formatState(baseState({
    body,
    sleeping: true,
    sleepQuality: 0.75,
    sleepElapsed: 1.5,
    sleepCanWake: false,
    health: 2,
    sleepDebt: 80,
    reserve: 15,
  }))
  assert.match(early, /; symptoms: 发热, 乏力; sleeping \(sleep quality 0\.75; elapsed 1\.5\/4\.0 game hours; remaining 2\.5 game hours; cannot wake yet\)\./)
  assert.doesNotMatch(early, /sleepDebt|reserve|health/i)

  const readyToWake = formatState(baseState({
    body,
    sleeping: true,
    sleepQuality: 0.75,
    sleepElapsed: 4.5,
    sleepCanWake: true,
  }))
  assert.match(readyToWake, /; symptoms: 发热, 乏力; sleeping \(sleep quality 0\.75; elapsed 4\.5 game hours; can wake now\)\./)

  const awake = formatState(baseState({ body, sleeping: false, sleepQuality: 0.75 }))
  assert.ok(awake.includes(describeBody(body, false, false)))
  assert.match(awake, /; symptoms: 发热, 乏力; awake\./)

  const awakeStale = formatState(baseState({
    body,
    sleeping: false,
    sleepQuality: 0.75,
    sleepElapsed: 1.5,
    sleepCanWake: false,
  }))
  assert.match(awakeStale, /; symptoms: 发热, 乏力; awake\./)
  assert.doesNotMatch(awakeStale, /elapsed|remaining|cannot wake|can wake now/)

  const malformed = formatState(baseState({ body, sleeping: true, sleepQuality: 'great' }))
  assert.ok(malformed.includes(describeBody(body, false, true, 'great')))
  assert.match(malformed, /; symptoms: 发热, 乏力; sleeping\./)

  assert.ok(formatState(baseState({ body })).includes(describeBody(body, false)))
})

test('prompt documents survival controls, body line and the new inventory', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /adventure_interact: harvest one nearby target/)
  assert.match(prompt, /then a tree twig, then drinking next to a river, stream or great river/)
  assert.match(prompt, /adventure_use_item: use one item from a hand/)
  assert.match(prompt, /adventure_rest: start, stop or toggle a short fire-side rest at a lit campfire/)
  assert.match(prompt, /Resting is not sleep/)
  assert.match(prompt, /adventure_sleep: start sleeping, request waking, or toggle sleeping/)
  assert.match(prompt, /Any actor can sleep anywhere; no campfire is required/)
  assert.match(prompt, /Sleep quality depends on your environment/)
  assert.match(prompt, /Ctrl\+R sleep/)
  assert.match(prompt, /committed minimum of 4\.0 game hours \(4 real minutes\)/)
  assert.match(prompt, /call adventure_sleep \{sleeping:false\} to wake/)
  assert.match(prompt, /30 energy per game hour at sleep quality 1\.0/)
  assert.match(prompt, /independent of hidden health/)
  assert.match(prompt, /sleepElapsed\/sleepCanWake progress/)
  assert.match(prompt, /within 2 tiles/)
  assert.match(prompt, /adventure_inventory: view your two 3-slot hands/)
  assert.match(prompt, /right_hand and left_hand 1-3, backpack 1-27/)
  assert.match(prompt, /one "Body:" line shows hydration/)
  assert.match(prompt, /for example 流感/)
  assert.doesNotMatch(prompt, /感冒/)
})
