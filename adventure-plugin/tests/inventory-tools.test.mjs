import test from 'node:test'
import assert from 'node:assert/strict'
import { ADVENTURE_TOOL_NAMES, defineAdventureTools } from '../lib/adventure-tools.js'
import { formatInteractResult, formatInventory } from '../lib/adventure-format.js'
import { buildControlPrompt } from '../lib/adventure-prompt.js'
import { defaultPolicy } from '../lib/adventure-policy.js'

function inventoryWith(hotbar = {}, backpack = {}) {
  const make = (size, entries) => Array.from({ length: size }, (_, index) => entries[index] ?? null)
  return { hotbar: make(9, hotbar), backpack: make(27, backpack) }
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
    state: {
      worldId: 'world-7',
      self: { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0, steps: 0 },
      inventory: null,
    },
  }
  harness.boundService = {
    async getState() {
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

test('inventory tools register with descriptions and schemas', () => {
  const harness = makeHarness()
  assert.deepEqual([...harness.tools.keys()], [...ADVENTURE_TOOL_NAMES])
  assert.ok(ADVENTURE_TOOL_NAMES.includes('adventure_interact'))
  assert.ok(ADVENTURE_TOOL_NAMES.includes('adventure_inventory'))

  const interact = harness.tools.get('adventure_interact')
  assert.equal(interact.parameters.type, 'object')
  assert.deepEqual(interact.parameters.properties, {})
  assert.equal(interact.parameters.additionalProperties, false)
  assert.match(interact.description, /current cell first, then the 8 adjacent cells/)

  const inventory = harness.tools.get('adventure_inventory')
  assert.deepEqual(
    Object.keys(inventory.parameters.properties).sort(),
    ['from', 'fromSlot', 'to', 'toSlot'],
  )
  assert.deepEqual(inventory.parameters.properties.from.enum, ['hotbar', 'backpack'])
  assert.match(inventory.description, /1-based/)
  assert.match(inventory.description, /9-slot hotbar and a 27-slot backpack/)
})

test('adventure_interact reports the collected item and refreshed inventory', async () => {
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
  const result = await callTool(harness, 'adventure_interact')
  assert.match(result.text, /^Collected 1 花簇 \(flower_cluster\) from a flower at \(0, 0\)\./)
  assert.match(result.text, /Hotbar: 1\. 花簇 \(flower_cluster\) x1/)
  assert.match(result.text, /Backpack: empty/)
  assert.equal(harness.calls[0][0], 'interact')
  assert.equal(harness.observations.length, 1)
  assert.equal(harness.observations[0].agentId, 'test-agent')

  harness.interactOutcome = null
  const empty = await callTool(harness, 'adventure_interact')
  assert.match(empty.text, /^Nothing was collected: no harvestable flower or berry bush/)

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

  harness.binding = null
  await assert.rejects(() => callTool(harness, 'adventure_interact'), /not bound to an actor/)
})

test('adventure_inventory views and moves stacks using 1-based slots', async () => {
  const harness = makeHarness()
  harness.inventory = inventoryWith(
    { 0: { item: 'flower_cluster', count: 3 }, 1: { item: 'raspberry', count: 1 } },
    { 2: { item: 'flower_cluster', count: 2 }, 26: { item: 'raspberry', count: 7 } },
  )
  const viewed = await callTool(harness, 'adventure_inventory')
  assert.equal(harness.calls[0][0], 'inventory')
  assert.match(viewed.text, /Hotbar: 1\. 花簇 \(flower_cluster\) x3, 2\. 树莓 \(raspberry\) x1/)
  assert.match(viewed.text, /Backpack: 3\. 花簇 \(flower_cluster\) x2, 27\. 树莓 \(raspberry\) x7/)

  const moved = await callTool(harness, 'adventure_inventory', {
    from: 'hotbar',
    fromSlot: 1,
    to: 'backpack',
    toSlot: 4,
  })
  assert.equal(harness.calls[1][0], 'inventoryMove')
  const input = harness.calls[1][1]
  assert.equal(input.from, 'hotbar')
  assert.equal(input.fromIndex, 0)
  assert.equal(input.to, 'backpack')
  assert.equal(input.toIndex, 3)
  assert.ok(input.signal instanceof AbortSignal)
  assert.match(moved.text, /^Moved the stack from hotbar slot 1 to backpack slot 4\./)
  assert.match(moved.text, /Hotbar: 1\. 花簇 \(flower_cluster\) x3/)

  await callTool(harness, 'adventure_inventory', {
    from: 'backpack',
    fromSlot: 3,
    to: 'backpack',
    toSlot: 1,
  })
  assert.equal(harness.calls[2][1].fromIndex, 2)
  assert.equal(harness.calls[2][1].toIndex, 0)

  harness.moveOutcome = { result: { moved: false }, inventory: harness.inventory }
  const unchanged = await callTool(harness, 'adventure_inventory', {
    from: 'hotbar',
    fromSlot: 2,
    to: 'backpack',
    toSlot: 1,
  })
  assert.match(unchanged.text, /^No change:/)

  harness.binding = null
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory'),
    /not bound to an actor/,
  )
})

test('adventure_inventory validates move arguments', async () => {
  const harness = makeHarness()
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', { from: 'hotbar' }),
    /provide all of from, fromSlot, to and toSlot/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'pocket', fromSlot: 1, to: 'hotbar', toSlot: 1,
    }),
    /"hotbar" or "backpack"/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'hotbar', fromSlot: 10, to: 'hotbar', toSlot: 1,
    }),
    /fromSlot must be between 1 and 9/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'backpack', fromSlot: 28, to: 'hotbar', toSlot: 1,
    }),
    /fromSlot must be between 1 and 27/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'hotbar', fromSlot: '1', to: 'hotbar', toSlot: 2,
    }),
    /fromSlot must be an integer/,
  )
  await assert.rejects(
    () => callTool(harness, 'adventure_inventory', {
      from: 'hotbar', fromSlot: 1, to: 'hotbar', toSlot: 1, extra: true,
    }),
    /unknown parameter "extra"/,
  )
  // Validation must happen before the service is called.
  assert.equal(harness.calls.length, 0)
})

test('inventory formatting and prompt describe the new tools', () => {
  const inventory = inventoryWith(
    { 0: { item: 'flower_cluster', count: 99 }, 8: { item: 'raspberry', count: 5 } },
    { 26: { item: 'flower_cluster', count: 1 } },
  )
  assert.equal(
    formatInventory(inventory),
    [
      'Inventory (hotbar 9 slots, backpack 27 slots):',
      'Hotbar: 1. 花簇 (flower_cluster) x99, 9. 树莓 (raspberry) x5',
      'Backpack: 27. 花簇 (flower_cluster) x1',
    ].join('\n'),
  )
  assert.equal(
    formatInventory(undefined),
    'Inventory (hotbar 9 slots, backpack 27 slots):\nHotbar: empty\nBackpack: empty',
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

  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /adventure_interact: harvest one nearby target/)
  assert.match(prompt, /adventure_inventory: view your 9-slot hotbar and 27-slot backpack/)
  assert.match(prompt, /hotbar 1-9, backpack 1-27/)
})
