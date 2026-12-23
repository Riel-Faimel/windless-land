import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAP_CELL_PRIORITY,
  MAP_LEGEND,
  VISIBLE_DETAIL_LIMIT,
  VISIBLE_KIND_LIMIT,
  describeStructures,
  describeVisibleObjects,
  formatState,
} from '../lib/adventure-format.js'
import { defineAdventureTools } from '../lib/adventure-tools.js'
import { buildControlPrompt } from '../lib/adventure-prompt.js'
import { defaultPolicy } from '../lib/adventure-policy.js'

function makeView({ x0 = -9, y0 = -5, width = 21, height = 11 } = {}) {
  return {
    x0,
    y0,
    width,
    height,
    tiles: Array.from({ length: height }, () => Array(width).fill(0)),
    walkable: Array.from({ length: height }, () => Array(width).fill(true)),
  }
}

function baseState(overrides = {}) {
  const self = {
    actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 1, y: 0, steps: 0,
    chunkX: 0, chunkY: 0, speech: null,
  }
  return {
    worldId: 'world-7',
    worldName: 'test world',
    seed: 'test-seed',
    revision: 7,
    generatedChunks: 4,
    selfActorId: 'ai-1',
    self,
    actors: [
      { actorId: 'human-1', kind: 'human', name: 'Human', x: 0, y: 0, steps: 4, chunkX: 0, chunkY: 0, speech: null },
      self,
    ],
    view: makeView(),
    ...overrides,
  }
}

function tree(id, x, y) {
  return { id, kind: 'tree', x, y, variant: 0 }
}

function bush(id, x, y, mature = true, regrowAt = null) {
  return { id, kind: 'raspberry_bush', x, y, variant: 0, mature, regrowAt }
}

function creature(id, kind, x, y) {
  return { id, kind, x, y, variant: 0, facing: 'south', nextMoveAt: 0, sequence: 0 }
}

function solar(overrides = {}) {
  return {
    epoch: 1,
    x: 1,
    longitudeDegrees: 45,
    longitudePeriodCells: 720,
    dayLengthSeconds: 600,
    phase: 0.5,
    localHour: 12,
    localClock: '12:00',
    sunElevation: 1,
    daylight: 1,
    period: 'day',
    ...overrides,
  }
}

function mapBlock(text) {
  const lines = text.split('\n')
  const priorityIndex = lines.findIndex((line) => line.startsWith('Cell priority'))
  assert.ok(priorityIndex >= 0, 'the map must include the cell-priority line')
  return lines.slice(priorityIndex + 1)
}

function makeToolHarness(state) {
  const harness = {
    state,
    calls: [],
    observations: [],
    logins: [],
    binding: { worldId: state.worldId, actorId: state.selfActorId },
    moveResult: { moved: 1, blockedBy: null, generated: 0 },
  }
  harness.boundService = {
    async getState(input) {
      harness.calls.push(['getState', input])
      return harness.state
    },
    async move(input) {
      harness.calls.push(['move', input])
      return { result: harness.moveResult, state: harness.state }
    },
    async say(input) {
      harness.calls.push(['say', input])
      return { text: input.text }
    },
    async observe(input) {
      harness.calls.push(['observe', input])
      return { observation: harness.state, changed: false, longPoll: true }
    },
  }
  harness.tools = new Map(
    defineAdventureTools({
      service: {},
      getServiceFor: () => harness.boundService,
      getBinding: (agentId) => (agentId === 'test-agent' ? harness.binding : null),
      loginAgent: async (agentId, input) => {
        harness.logins.push({ agentId, input })
        return {
          created: true,
          actor: harness.state.self,
          state: harness.state,
          worldId: harness.state.worldId,
          worldName: harness.state.worldName,
          accountName: input.name,
        }
      },
      observeState: (agentId, observed) => harness.observations.push({ agentId, state: observed }),
    }).map((tool) => [tool.name, tool]),
  )
  return harness
}

async function callTool(harness, name, args = {}) {
  const exec = { signal: new AbortController().signal, agent: { id: 'test-agent' } }
  return harness.tools.get(name).execute(args, exec)
}

test('map legend and cell priority are explicit and keep the original glyphs', () => {
  assert.equal(
    MAP_LEGEND,
    'A=you, H=other human, C=other AI, .=walkable, #=blocked, '
    + 'T=tree, R=rock, S=stump, B=raspberry bush (mature), b=raspberry bush (immature), '
    + 'r=rabbit, v=bird, f=fox, E=unknown entity, ?=unknown creature',
  )
  assert.equal(MAP_CELL_PRIORITY, 'A > H > C > T > R > S > B > b > f > r > v > E > ?')
  // Rock/stump glyphs must not collide with any existing marker.
  for (const glyph of ['R', 'S']) {
    assert.equal(MAP_CELL_PRIORITY.split(' > ').filter((item) => item === glyph).length, 1)
    assert.ok(MAP_LEGEND.includes(`${glyph}=`))
  }

  const text = formatState(baseState())
  assert.ok(text.includes(`Legend: ${MAP_LEGEND}`))
  assert.ok(text.includes(`Cell priority (one glyph per cell): ${MAP_CELL_PRIORITY};`))
  assert.ok(text.includes('A=you, H=other human, C=other AI, .=walkable, #=blocked'))
})

test('entities and creatures get distinct map glyphs while actors keep A/H/C', () => {
  const state = baseState({
    entities: [
      tree('tree-1', 2, 1),
      bush('bush-m', 3, 0, true),
      bush('bush-i', 4, 0, false, 1797864940),
    ],
    creatures: [
      creature('rabbit-1', 'rabbit', -1, 0),
      creature('bird-1', 'bird', 0, 1),
      creature('fox-1', 'fox', 0, -1),
    ],
  })
  const text = formatState(state)
  const rows = mapBlock(text)
  assert.equal(rows.length, 11)
  // y=-5..5; row 6 is y=1, row 5 is y=0, row 4 is y=-1.
  assert.equal(rows[6], '.........v.T.........')
  assert.equal(rows[5], '........rHA.Bb.......')
  assert.equal(rows[4], '.........f...........')

  assert.match(text, /Visible entities & creatures: 3 entities: raspberry_bush \(immature\) 1, raspberry_bush \(mature\) 1, tree 1; 3 creatures: bird 1, fox 1, rabbit 1\./)
  assert.match(text, /Nearest by kind:/)
  assert.match(text, /- tree: at \(2, 1\), dx=\+1, dy=\+1, distance 1 \(id tree-1\)\./)
  assert.match(text, /- rabbit: at \(-1, 0\), dx=-2, dy=0, distance 2 \(id rabbit-1\)\./)
  assert.match(text, /- bird: at \(0, 1\), dx=-1, dy=\+1, distance 1 \(id bird-1\)\./)
  assert.match(text, /- fox: at \(0, -1\), dx=-1, dy=-1, distance 1 \(id fox-1\)\./)
  assert.match(text, /- raspberry_bush \(mature\): at \(3, 0\), dx=\+2, dy=0, distance 2 \(id bush-m\)\./)
  assert.match(text, /- raspberry_bush \(immature\): at \(4, 0\), dx=\+3, dy=0, distance 3 \(id bush-i\)\./)

  assert.ok(text.includes('raspberry_bush (immature) (id bush-i) at (4, 0), dx=+3, dy=0, distance 3, regrowAt 1797864940'))
  assert.ok(text.includes('raspberry_bush (mature) (id bush-m) at (3, 0), dx=+2, dy=0, distance 2'))
  // Details are nearest-first: distance 1 objects precede distance 2 ones.
  const detailStart = text.indexOf('Visible object details')
  const detailText = text.slice(detailStart)
  assert.ok(detailText.indexOf('tree (id tree-1)') < detailText.indexOf('rabbit (id rabbit-1)'))
  assert.ok(detailText.indexOf('rabbit (id rabbit-1)') < detailText.indexOf('raspberry_bush (immature) (id bush-i)'))
})

test('rock and stump use R/S glyphs case-insensitively and never show raspberry maturity fields', () => {
  const state = baseState({
    entities: [
      // Kind matching is case-insensitive; stray raspberry-only fields on a rock are ignored.
      { id: 'rock-1', kind: 'Rock', x: -2, y: 0, variant: 2, mature: false, regrowAt: 999 },
      { id: 'stump-1', kind: 'STUMP', x: 2, y: 0, variant: 1 },
    ],
  })
  const text = formatState(state)
  const rows = mapBlock(text)
  // x=-9..11, y=-5..5: rock at (-2,0) is col 7, human/self at cols 9/10, stump at col 11.
  assert.equal(rows[5][7], 'R')
  assert.equal(rows[5][8], '.')
  assert.equal(rows[5][9], 'H')
  assert.equal(rows[5][10], 'A')
  assert.equal(rows[5][11], 'S')
  assert.equal(rows[5].includes('E'), false)
  assert.equal(text.includes('unknown entity "Rock"'), false)
  assert.equal(text.includes('unknown entity "STUMP"'), false)
  assert.ok(text.includes('Legend: A=you, H=other human, C=other AI, .=walkable, #=blocked, T=tree, R=rock, S=stump,'))
  assert.match(text, /Visible entities & creatures: 2 entities: rock 1, stump 1; 0 creatures\./)
  assert.match(text, /- stump: at \(2, 0\), dx=\+1, dy=0, distance 1 \(id stump-1\)\./)
  assert.match(text, /- rock: at \(-2, 0\), dx=-3, dy=0, distance 3 \(id rock-1\)\./)
  const lines = text.split('\n')
  const rockLine = lines.find((line) => line === '- rock (id rock-1) at (-2, 0), dx=-3, dy=0, distance 3')
  const stumpLine = lines.find((line) => line === '- stump (id stump-1) at (2, 0), dx=+1, dy=0, distance 1')
  assert.ok(rockLine, 'rock detail line must use the canonical lowercase kind and R priority data')
  assert.ok(stumpLine, 'stump detail line must use the canonical lowercase kind')
  for (const line of lines.filter((line) => /(?:^|\s)(rock|stump)(?:\s|$)/.test(line) || /\(id (?:rock|stump)-/.test(line))) {
    assert.equal(line.includes('mature'), false, `rock/stump lines must not show maturity: ${line}`)
    assert.equal(line.includes('regrowAt'), false, `rock/stump lines must not show regrowAt: ${line}`)
    assert.equal(line.includes('immature'), false, `rock/stump lines must not show raspberry maturity: ${line}`)
  }
})

test('unknown and malformed visible kinds degrade gracefully without NaN or crashes', () => {
  const state = baseState({
    entities: [
      { id: 'mush-1', kind: 'mushroom', x: 0, y: 1 },
      { id: 'mystery-1', x: 2, y: 2 },
      null,
      'not an object',
      { id: 'bad-coord', kind: 'tree', x: '2', y: 2 },
      { id: 'bad-coord-2', kind: 'tree', x: 2.5, y: 2 },
    ],
    creatures: [
      { id: 'frog-1', kind: 'frog', x: 1, y: -1 },
      { id: 'unknown-1', kind: '  ', x: 3, y: 0 },
      { kind: 'rabbit', x: 4, y: 0 },
    ],
  })
  const text = formatState(state)
  const rows = mapBlock(text)
  // mushroom is an unknown entity -> E; frog is an unknown creature -> ?.
  assert.equal(rows[6][9], 'E') // (0,1)
  assert.equal(rows[4][10], '?') // (1,-1)
  assert.equal(rows[5][12], '?') // (3,0) blank kind creature
  assert.equal(rows[5][13], 'r') // (4,0) valid rabbit without id
  assert.ok(text.includes('unknown entity "mushroom"'))
  assert.ok(text.includes('unknown entity "unknown"'))
  assert.ok(text.includes('unknown creature "frog"'))
  assert.ok(text.includes('unknown creature "unknown"'))
  assert.ok(text.includes('Legend: '))
  assert.equal(text.includes('NaN'), false)
  assert.equal(text.includes('undefined'), false)
  // Malformed entries are ignored rather than counted (5 valid objects).
  assert.match(text, /Visible entities & creatures: 2 entities: unknown entity "mushroom" 1, unknown entity "unknown" 1; 3 creatures: rabbit 1, unknown creature "frog" 1, unknown creature "unknown" 1\./)

  // The current formatter always describes the visible-object section. A state
  // without entities/creatures is simply empty (no special old-server format).
  for (const emptyState of [baseState(), baseState({ entities: [], creatures: [] })]) {
    const empty = formatState(emptyState)
    assert.ok(empty.includes('Visible entities & creatures: none visible.'))
    assert.equal(empty.includes('Visible object details'), false)
    assert.ok(empty.includes(`Legend: ${MAP_LEGEND}`))
    assert.ok(empty.split('\n').includes('.........HA..........'))
  }
  assert.deepEqual(
    describeVisibleObjects(baseState(), baseState().self),
    ['Visible entities & creatures: none visible.'],
  )
})

test('one glyph per cell follows the documented overlap priority while details keep every object', () => {
  const entities = [
    tree('t-2', 2, 0),
    tree('t-3', 3, 0),
    bush('bm-3', 3, 0, true),
    bush('bm-4', 4, 0, true),
    bush('bi-4', 4, 0, false, 10),
    bush('bi-5', 5, 0, false, 10),
    { id: 'ue-8', kind: 'crystal', x: 8, y: 0 },
    { id: 'ue-9', kind: 'crystal', x: 9, y: 0 },
  ]
  const creatures = [
    creature('rabbit-6', 'rabbit', 6, 0),
    creature('rabbit-7', 'rabbit', 7, 0),
    creature('fox-5', 'fox', 5, 0),
    creature('fox-6', 'fox', 6, 0),
    creature('bird-7', 'bird', 7, 0),
    creature('bird-8', 'bird', 8, 0),
    { id: 'uc-9', kind: 'frog', x: 9, y: 0 },
    { id: 'uc-10', kind: 'frog', x: 10, y: 0 },
  ]
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 0, y: 0, steps: 0 }
  const state = baseState({
    selfActorId: 'ai-1',
    self,
    actors: [
      { actorId: 'human-1', kind: 'human', name: 'Human', x: 1, y: 0, steps: 0 },
      { actorId: 'ai-2', kind: 'ai', name: 'Other', x: 2, y: 0, steps: 0 },
      self,
    ],
    entities,
    creatures,
    view: makeView({ x0: 0, y0: -1, width: 15, height: 3 }),
  })
  const text = formatState(state)
  const rows = mapBlock(text)
  assert.equal(rows.length, 3)
  // A > H > C > T > R > S > B > b > f > r > v > E > ?  (R/S are absent from this map)
  assert.equal(rows[1], 'AHCTBbfrvE?....')

  // 8 entities and 8 creatures: all 16 valid objects fit the detail limit.
  assert.match(text, /Visible entities & creatures: 8 entities:/)
  assert.match(text, /8 creatures:/)
  assert.equal(text.includes('more omitted'), false)
  for (const id of [
    't-2', 't-3', 'bm-3', 'bm-4', 'bi-4', 'bi-5', 'ue-8', 'ue-9',
    'rabbit-6', 'rabbit-7', 'fox-5', 'fox-6', 'bird-7', 'bird-8', 'uc-9', 'uc-10',
  ]) {
    assert.ok(text.includes(`(id ${id})`), `detail list must still include ${id}`)
  }
  // Even though the human/AI actors share cells with entities, all entities show.
  assert.ok(text.includes('tree (id t-2) at (2, 0)'))
  assert.ok(text.includes('raspberry_bush (mature) (id bm-3) at (3, 0)'))
  assert.ok(text.includes('unknown entity "crystal"'))
})

test('rock/stump overlap actors, tree and bushes using the documented priority', () => {
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 0, y: 0, steps: 0 }
  const state = baseState({
    selfActorId: 'ai-1',
    self,
    actors: [
      self,
      { actorId: 'human-1', kind: 'human', name: 'Human', x: 1, y: 0, steps: 0 },
      { actorId: 'ai-2', kind: 'ai', name: 'Other', x: 2, y: 0, steps: 0 },
    ],
    entities: [
      // cell 0: A beats rock, stump and tree
      tree('t-0', 0, 0), { id: 'r-0', kind: 'rock', x: 0, y: 0, variant: 0 }, { id: 's-0', kind: 'stump', x: 0, y: 0, variant: 0 },
      // cell 1: H beats rock and tree
      { id: 'r-1', kind: 'rock', x: 1, y: 0, variant: 1 }, tree('t-1', 1, 0),
      // cell 2: C beats stump and mature bush
      { id: 's-2', kind: 'stump', x: 2, y: 0, variant: 1 }, bush('b-2', 2, 0, true),
      // cell 3: tree beats rock
      tree('t-3', 3, 0), { id: 'r-3', kind: 'rock', x: 3, y: 0, variant: 2 },
      // cell 4: rock beats stump
      { id: 'r-4', kind: 'rock', x: 4, y: 0, variant: 3 }, { id: 's-4', kind: 'stump', x: 4, y: 0, variant: 2 },
      // cell 5: stump beats mature bush
      { id: 's-5', kind: 'stump', x: 5, y: 0, variant: 0 }, bush('b-5', 5, 0, true),
    ],
    creatures: [],
    view: makeView({ x0: 0, y0: -1, width: 8, height: 3 }),
  })
  const text = formatState(state)
  const rows = mapBlock(text)
  // A > H > C > T > R > S > B > b > f > r > v > E > ?
  assert.equal(rows[1], 'AHCTRS..')
  assert.match(text, /Visible entities & creatures: 13 entities: rock 4, stump 4, tree 3, raspberry_bush \(mature\) 2; 0 creatures\./)
  assert.equal(text.includes('more omitted'), false)
  for (const id of [
    't-0', 'r-0', 's-0', 'r-1', 't-1', 's-2', 'b-2',
    't-3', 'r-3', 'r-4', 's-4', 's-5', 'b-5',
  ]) {
    assert.ok(text.includes(`(id ${id})`), `detail list must include overlapping object ${id}`)
  }
  assert.ok(text.includes('rock (id r-0) at (0, 0)'))
  assert.ok(text.includes('stump (id s-0) at (0, 0)'))
  assert.ok(text.includes('tree (id t-3) at (3, 0)'))
  assert.ok(text.includes('raspberry_bush (mature) (id b-2) at (2, 0)'))
})

test('detail list is distance-sorted and capped with an omitted count', () => {
  const rabbits = []
  // Deliberately reversed input order to prove the formatter sorts by distance.
  for (let distance = 20; distance >= 1; distance -= 1) {
    rabbits.push(creature(`rabbit-${String(distance).padStart(2, '0')}`, 'rabbit', distance, 0))
  }
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 0, y: 0, steps: 0 }
  const state = baseState({
    selfActorId: 'ai-1',
    self,
    actors: [self],
    entities: [],
    creatures: rabbits,
    view: makeView({ x0: 0, y0: -1, width: 25, height: 3 }),
  })
  const text = formatState(state)
  assert.match(text, /Visible entities & creatures: 0 entities; 20 creatures: rabbit 20\./)
  assert.match(text, /- rabbit: at \(1, 0\), dx=\+1, dy=0, distance 1 \(id rabbit-01\); 19 more\./)
  const omitted = 20 - VISIBLE_DETAIL_LIMIT
  assert.ok(text.includes(`showing ${VISIBLE_DETAIL_LIMIT} of 20, ${omitted} more omitted`))
  assert.ok(text.includes(`- ... and ${omitted} more farther objects omitted.`))
  const detailStart = text.indexOf('Visible object details')
  const detailText = text.slice(detailStart)
  let previous = -1
  for (let distance = 1; distance <= VISIBLE_DETAIL_LIMIT; distance += 1) {
    const id = `rabbit-${String(distance).padStart(2, '0')}`
    const position = detailText.indexOf(`(id ${id})`)
    assert.ok(position > previous, `${id} must appear in nearest-first order`)
    previous = position
  }
  assert.equal(detailText.includes('(id rabbit-17)'), false)
  assert.equal(detailText.includes('(id rabbit-20)'), false)
})

test('kind summaries are capped and report omitted kinds and objects', () => {
  const creatures = []
  for (let index = 0; index < VISIBLE_KIND_LIMIT + 2; index += 1) {
    creatures.push({ id: `newt-${index}`, kind: `newt${index}`, x: index + 1, y: 0 })
  }
  const self = { actorId: 'ai-1', kind: 'ai', name: 'DeepSeek', x: 0, y: 0, steps: 0 }
  const state = baseState({
    selfActorId: 'ai-1',
    self,
    actors: [self],
    entities: [],
    creatures,
    view: makeView({ x0: 0, y0: -1, width: 15, height: 3 }),
  })
  const text = formatState(state)
  assert.match(text, new RegExp(`0 entities; ${VISIBLE_KIND_LIMIT + 2} creatures: `))
  assert.ok(text.includes(`+2 more kinds (2 objects)`))
  const omittedKinds = VISIBLE_KIND_LIMIT + 2 - VISIBLE_KIND_LIMIT
  assert.ok(text.includes(`- ... and ${omittedKinds} more kinds (${omittedKinds} objects).`))
  // Both the count summary and nearest-kind summary show the first 8 (alphabetical tie break).
  assert.ok(text.includes('unknown creature "newt0" 1'))
  assert.ok(text.includes('unknown creature "newt7" 1'))
  assert.equal(text.includes('unknown creature "newt8" 1'), false)
  assert.equal(text.includes('unknown creature "newt9" 1'), false)
  // The individual detail list still has all 10 small objects.
  assert.ok(text.includes('(id newt-9) at (10, 0)'))
})

test('get_state, login and move outputs all include the map legend and visible-object summary', async () => {
  const state = baseState({
    entities: [tree('tree-1', 2, 1), bush('bush-i', 4, 0, false, 99)],
    creatures: [creature('rabbit-1', 'rabbit', -1, 0), creature('fox-1', 'fox', 0, -1)],
  })
  const harness = makeToolHarness(state)

  for (const name of ['adventure_login', 'adventure_get_state', 'adventure_move']) {
    const description = harness.tools.get(name).description
    assert.ok(description.includes(MAP_LEGEND), `${name} description must document the map legend`)
    assert.ok(description.includes(MAP_CELL_PRIORITY), `${name} description must document the cell priority`)
    assert.match(description, /visible entities\/creatures/i)
  }

  const got = await callTool(harness, 'adventure_get_state')
  assert.ok(got.text.includes(`Legend: ${MAP_LEGEND}`))
  assert.ok(got.text.includes('Visible entities & creatures: 2 entities: raspberry_bush (immature) 1, tree 1; 2 creatures: fox 1, rabbit 1.'))
  assert.ok(got.text.includes('(id bush-i)'))
  assert.ok(got.text.includes('.........f...........'))
  assert.equal(harness.observations.length, 1)

  const loggedIn = await callTool(harness, 'adventure_login', { name: 'DeepSeek', password: 'secret-password' })
  assert.match(loggedIn.text, /^Registered account "DeepSeek" and created its AI character "DeepSeek"/)
  assert.ok(loggedIn.text.includes(`Legend: ${MAP_LEGEND}`))
  assert.ok(loggedIn.text.includes('Nearest by kind:'))
  assert.ok(loggedIn.text.includes('Visible object details (nearest first):'))

  harness.moveResult = { moved: 2, blockedBy: null, generated: 0 }
  const moved = await callTool(harness, 'adventure_move', { dx: 1, dy: 0, steps: 2 })
  assert.match(moved.text, /^Moved 2 tiles east\./)
  assert.ok(moved.text.includes(`Legend: ${MAP_LEGEND}`))
  assert.ok(moved.text.includes('Visible entities & creatures: 2 entities:'))
  assert.ok(moved.text.includes('(id rabbit-1)'))
  assert.equal(harness.calls.filter(([name]) => name === 'move').length, 1)
})

test('control prompt documents the visible map legend and entity summary', () => {
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.ok(prompt.includes(MAP_LEGEND))
  assert.ok(prompt.includes(MAP_CELL_PRIORITY))
  assert.match(prompt, /visible entities\/creatures section/)
  assert.match(prompt, /overlapping objects are all listed/)
  assert.match(prompt, /adventure_move:.*same map legend and visible entities\/creatures summary/)
})

test('formatState renders valid day, twilight and night solar data as one compact line', () => {
  const cases = [
    { period: 'night', localClock: '23:15', daylight: 0 },
    { period: 'twilight', localClock: '05:40', daylight: 0.24 },
    { period: 'day', localClock: '12:34', daylight: 0.93 },
  ]
  for (const { period, localClock, daylight } of cases) {
    const text = formatState(baseState({
      solar: solar({ period, localClock, daylight }),
    }))
    const line = `Local solar time: ${localClock} (${period}), daylight ${Math.round(daylight * 100)}%.`
    assert.ok(text.split('\n').includes(line), `expected solar line: ${line}`)
    // The line is additive: the map and visible-object section remain.
    assert.ok(text.includes(`Legend: ${MAP_LEGEND}`))
    assert.ok(text.includes('Visible entities & creatures: none visible.'))
  }
})

test('missing or malformed solar data leaves formatState output unchanged', () => {
  const state = baseState()
  const baseline = formatState(state)
  assert.equal(baseline.includes('Local solar time:'), false)
  for (const value of [undefined, null, 'day', 42, true, [], {}]) {
    assert.equal(formatState({ ...state, solar: value }), baseline)
  }
  const malformed = [
    { localClock: '12:00', period: 'day' },
    { localClock: '12:00', daylight: 0.5 },
    { period: 'day', daylight: 0.5 },
    { localClock: 'noon', period: 'day', daylight: 0.5 },
    { localClock: '24:00', period: 'day', daylight: 0.5 },
    { localClock: '12:60', period: 'day', daylight: 0.5 },
    { localClock: 1230, period: 'day', daylight: 0.5 },
    { localClock: '12:00', period: 'dusk', daylight: 0.5 },
    { localClock: '12:00', period: 2, daylight: 0.5 },
    { localClock: '12:00', period: 'day', daylight: NaN },
    { localClock: '12:00', period: 'day', daylight: Infinity },
    { localClock: '12:00', period: 'day', daylight: -0.01 },
    { localClock: '12:00', period: 'day', daylight: 1.01 },
    { localClock: '12:00', period: 'day', daylight: '0.5' },
  ]
  for (const value of malformed) {
    const text = formatState({ ...state, solar: value })
    assert.equal(text, baseline)
    assert.equal(text.includes('undefined'), false)
    assert.equal(text.includes('NaN'), false)
  }
})

test('adventure_get_state snapshot includes the solar line when the view state provides solar', async () => {
  const state = baseState({
    solar: solar({ localClock: '12:34', period: 'day', daylight: 0.93 }),
  })
  const harness = makeToolHarness(state)
  const got = await callTool(harness, 'adventure_get_state')
  assert.ok(got.text.split('\n').includes('Local solar time: 12:34 (day), daylight 93%.'))
  const description = harness.tools.get('adventure_get_state').description
  assert.match(description, /local solar time/i)
  assert.match(description, /longitude/)
})

test('formatState summarizes valid structure blocks once after the visible-object summary', () => {
  const state = baseState({
    structures: [
      { kind: 'wall', x: 1, y: 2, variant: 0 },
      { kind: 'wall', x: 3, y: 2, variant: 1 },
      { kind: 'wall', x: -2, y: 0, variant: 2 },
      { kind: 'wall', x: 4, y: 1, variant: 0 },
      { kind: 'pillar', x: -1, y: 0, variant: 0 },
      { kind: 'pillar', x: 2, y: 2, variant: 1 },
      { kind: 'pillar', x: 2, y: 2, variant: 1 },
      { kind: 'floor', x: 1, y: 0, variant: 0 },
      { kind: 'floor', x: 0, y: 0, variant: 3 },
      { kind: 'rubble', x: 0, y: 1, variant: 0 },
      { kind: 'rubble', x: 2, y: 1, variant: 2 },
    ],
  })
  const text = formatState(state)
  const lines = text.split('\n')
  assert.equal(lines.filter((line) => line.startsWith('Structure blocks in view:')).length, 1)
  assert.ok(lines.includes(
    'Structure blocks in view: wall 4, pillar 3, floor 2, rubble 2. Nearest: floor at (1, 0), distance 0.',
  ))
  const summaryIndex = lines.findIndex((line) => line.startsWith('Visible entities & creatures:'))
  const structureIndex = lines.findIndex((line) => line.startsWith('Structure blocks in view:'))
  const legendIndex = lines.findIndex((line) => line.startsWith('Legend:'))
  assert.ok(summaryIndex >= 0 && structureIndex > summaryIndex && legendIndex > structureIndex)
  assert.equal(text.includes('undefined'), false)
  assert.equal(text.includes('NaN'), false)
})

test('absent, invalid or empty structures leave formatState output unchanged', () => {
  const state = baseState()
  const baseline = formatState(state)
  assert.equal(baseline.includes('Structure blocks in view:'), false)
  for (const value of [undefined, null, 'wall', 42, true, {}, { wall: 1 }, []]) {
    const text = formatState({ ...state, structures: value })
    assert.equal(text, baseline)
    assert.equal(text.includes('Structure blocks in view:'), false)
  }
  assert.equal(describeStructures(undefined, state.self), null)
  assert.equal(describeStructures(null, state.self), null)
  assert.equal(describeStructures([], state.self), null)
})

test('malformed structure entries are ignored without NaN or undefined', () => {
  const state = baseState()
  const baseline = formatState(state)
  const malformed = [
    null,
    5,
    'wall',
    [],
    {},
    { kind: 'wall' },
    { kind: 'wall', x: 1 },
    { kind: 'wall', x: 1.5, y: 0 },
    { kind: 'wall', x: '1', y: 0 },
    { kind: 'wall', x: NaN, y: 0 },
    { kind: 'wall', x: Infinity, y: 0 },
    { kind: 'torch', x: 1, y: 0 },
    { kind: 9, x: 1, y: 0 },
  ]
  assert.equal(formatState({ ...state, structures: malformed }), baseline)
  const text = formatState({
    ...state,
    structures: [...malformed, { kind: 'pillar', x: 2, y: -1, variant: 1 }],
  })
  const line = 'Structure blocks in view: pillar 1. Nearest: pillar at (2, -1), distance 1.'
  assert.ok(text.split('\n').includes(line))
  assert.equal(text.includes('undefined'), false)
  assert.equal(text.includes('NaN'), false)
  assert.equal(text.split('\n').filter((l) => l.startsWith('Structure blocks in view:')).length, 1)
})

test('structure nearest block is deterministic on distance ties and when self is missing', () => {
  const state = baseState()
  const one = formatState({
    ...state,
    structures: [
      { kind: 'pillar', x: 1, y: 1, variant: 0 },
      { kind: 'wall', x: 0, y: 0, variant: 0 },
    ],
  })
  const two = formatState({
    ...state,
    structures: [
      { kind: 'wall', x: 0, y: 0, variant: 0 },
      { kind: 'pillar', x: 1, y: 1, variant: 0 },
    ],
  })
  assert.ok(one.split('\n').includes(
    'Structure blocks in view: wall 1, pillar 1. Nearest: wall at (0, 0), distance 1.',
  ))
  assert.equal(one, two)
  assert.equal(
    describeStructures([{ kind: 'rubble', x: 2, y: 2 }], null),
    'Structure blocks in view: rubble 1.',
  )
})

test('structure summary appears in get_state output and prompt/tool text documents it', async () => {
  const state = baseState({
    structures: [
      { kind: 'wall', x: 1, y: 2, variant: 0 },
      { kind: 'pillar', x: -1, y: 0, variant: 0 },
      { kind: 'floor', x: 1, y: 0, variant: 0 },
      { kind: 'floor', x: 0, y: 0, variant: 2 },
      { kind: 'floor', x: 0, y: 1, variant: 3 },
      { kind: 'rubble', x: 2, y: 1, variant: 0 },
    ],
    solar: null,
  })
  const harness = makeToolHarness(state)
  const got = await callTool(harness, 'adventure_get_state')
  assert.ok(got.text.split('\n').includes(
    'Structure blocks in view: wall 1, pillar 1, floor 3, rubble 1. Nearest: floor at (1, 0), distance 0.',
  ))
  assert.equal(got.text.includes('Local solar time:'), false)
  assert.match(harness.tools.get('adventure_get_state').description, /Structure blocks in view:/)
  assert.match(harness.tools.get('adventure_get_state').description, /wall and pillar are blocking/)
  const prompt = buildControlPrompt(defaultPolicy(), { worldId: 'world-7', actorId: 'ai-1' })
  assert.match(prompt, /Structure blocks in view:/)
  assert.match(prompt, /wall and pillar are blocking; floor and rubble are walkable/)
  assert.match(prompt, /independent ruins, not quests, tasks, NPCs or items/)
})
