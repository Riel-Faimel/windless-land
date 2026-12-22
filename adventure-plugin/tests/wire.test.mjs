import test from 'node:test'
import assert from 'node:assert/strict'
import { MAX_WIRE_DEPTH, packWire, unpackWire } from '../lib/wire.js'

function hex(bytes) {
  return Buffer.from(bytes).toString('hex')
}

function fromHex(value) {
  return Uint8Array.from(Buffer.from(value.replace(/\s+/g, ''), 'hex'))
}

// Standard MessagePack encodings (the same shortest int/uint boundaries that
// Python's msgpack.packb emits) used as known wire vectors.
const KNOWN_VECTORS = [
  [null, 'c0'],
  [false, 'c2'],
  [true, 'c3'],
  [0, '00'],
  [127, '7f'],
  [128, 'cc80'],
  [255, 'ccff'],
  [256, 'cd0100'],
  [65535, 'cdffff'],
  [65536, 'ce00010000'],
  [4294967295, 'ceffffffff'],
  [4294967296, 'cf0000000100000000'],
  [Number.MAX_SAFE_INTEGER, 'cf001fffffffffffff'],
  [-1, 'ff'],
  [-32, 'e0'],
  [-33, 'd0df'],
  [-128, 'd080'],
  [-129, 'd1ff7f'],
  [-32768, 'd18000'],
  [-32769, 'd2ffff7fff'],
  [-2147483648, 'd280000000'],
  [-2147483649, 'd3ffffffff7fffffff'],
  [Number.MIN_SAFE_INTEGER, 'd3ffe0000000000001'],
  [1.5, 'cb3ff8000000000000'],
  [-2.5, 'cbc004000000000000'],
  [0.5, 'cb3fe0000000000000'],
  ['', 'a0'],
  ['a', 'a161'],
  ['hello', 'a568656c6c6f'],
  ['你好', 'a6e4bda0e5a5bd'],
  [[], '90'],
  [[1, 2, 3], '93010203'],
  [{}, '80'],
  [{ a: 1 }, '81a16101'],
  [{ ok: true, n: 42, s: 'x', a: [null, 1.5] }, '84a26f6bc3a16e2aa173a178a16192c0cb3ff8000000000000'],
]

test('wire matches known MessagePack/Python vectors and round-trips them', () => {
  for (const [value, expected] of KNOWN_VECTORS) {
    const bytes = packWire(value)
    assert.ok(bytes instanceof Uint8Array)
    assert.equal(hex(bytes), expected, `encoding ${JSON.stringify(value)}`)
    assert.deepEqual(unpackWire(fromHex(expected)), value, `decoding ${expected}`)
  }
})

test('wire decodes float32 (ca) as well as known float64 values', () => {
  assert.equal(unpackWire(fromHex('ca3fc00000')), 1.5)
  assert.equal(unpackWire(fromHex('ca3f000000')), 0.5)
  assert.equal(unpackWire(fromHex('cabf000000')), -0.5)
  assert.equal(unpackWire(fromHex('cb3ff8000000000000')), 1.5)
  assert.equal(unpackWire(fromHex('cbc004000000000000')), -2.5)
  // Like the server codec, the wire subset only carries finite floats.
  for (const value of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
    assert.throws(() => packWire(value), /floats must be finite/)
  }
  assert.throws(() => unpackWire(fromHex('ca7fc00000')), /floats must be finite/)
  assert.throws(() => unpackWire(fromHex('cb7ff8000000000000')), /floats must be finite/)
})

test('wire uses fix/8/16/32 string and fix/16 array/map format boundaries', () => {
  const s31 = 'a'.repeat(31)
  const s32 = 'a'.repeat(32)
  const s255 = 'a'.repeat(255)
  const s256 = 'a'.repeat(256)
  assert.equal(hex(packWire(s31)).slice(0, 2), 'bf')
  assert.equal(hex(packWire(s32)).slice(0, 4), 'd920')
  assert.equal(hex(packWire(s255)).slice(0, 4), 'd9ff')
  assert.equal(hex(packWire(s256)).slice(0, 6), 'da0100')
  assert.equal(unpackWire(packWire(s31)), s31)
  assert.equal(unpackWire(packWire(s32)), s32)
  assert.equal(unpackWire(packWire(s255)), s255)
  assert.equal(unpackWire(packWire(s256)), s256)

  const a15 = Array.from({ length: 15 }, (_, index) => index)
  const a16 = Array.from({ length: 16 }, (_, index) => index)
  assert.equal(packWire(a15)[0], 0x9f)
  assert.deepEqual([...packWire(a16).slice(0, 3)], [0xdc, 0, 16])
  assert.deepEqual(unpackWire(packWire(a15)), a15)
  assert.deepEqual(unpackWire(packWire(a16)), a16)

  const m15 = Object.fromEntries(Array.from({ length: 15 }, (_, index) => [`k${index}`, index]))
  const m16 = Object.fromEntries(Array.from({ length: 16 }, (_, index) => [`k${index}`, index]))
  assert.equal(packWire(m15)[0], 0x8f)
  assert.deepEqual([...packWire(m16).slice(0, 3)], [0xde, 0, 16])
  assert.deepEqual(unpackWire(packWire(m15)), m15)
  assert.deepEqual(unpackWire(packWire(m16)), m16)
})

test('wire round-trips nested strings, numbers, booleans, nulls, arrays and string-key maps', () => {
  const value = {
    zero: 0,
    big: 2 ** 40,
    negative: -(2 ** 40),
    float: -123.456,
    bools: [true, false],
    nothing: null,
    nested: {
      unicode: 'héllo 世界 🌍',
      arrays: [[], [1, '2'], { x: -1.25 }],
    },
    '': 'empty key',
    'key with spaces': 'value',
  }
  const bytes = packWire(value)
  assert.deepEqual(unpackWire(bytes), value)
  assert.deepEqual(unpackWire(bytes.buffer), value)
  assert.deepEqual(unpackWire(Buffer.from(bytes)), value)

  // A decoded "__proto__" key is an ordinary own string key, not prototype mutation.
  const protoMap = unpackWire(fromHex('81a95f5f70726f746f5f5f01'))
  assert.equal(Object.getPrototypeOf(protoMap), Object.prototype)
  assert.equal(Object.hasOwn(protoMap, '__proto__'), true)
  assert.equal(Object.getOwnPropertyDescriptor(protoMap, '__proto__').value, 1)
})

test('wire rejects unsupported values, symbol keys and unsafe integer encoding', () => {
  for (const value of [
    undefined,
    1n,
    Symbol('x'),
    () => 1,
    new Date(0),
    new Map(),
    new Set(),
    new Uint8Array([1]),
    { a: undefined },
    { [Symbol('k')]: 1 },
  ]) {
    assert.throws(() => packWire(value), /Unsupported MessagePack|map keys must be strings/)
  }
  assert.throws(() => packWire(Number.MAX_SAFE_INTEGER + 1), /safe integer range/)
  assert.throws(() => packWire(-(Number.MAX_SAFE_INTEGER + 1)), /safe integer range/)
  assert.throws(() => packWire(2 ** 80), /safe integer range/)
  assert.throws(() => packWire('\ud800'), /well-formed UTF-16/)
})

test('wire rejects truncated, trailing, unsupported-format and non-string-key input', () => {
  for (const value of [
    '',
    'cc',
    'cd01',
    'a261',
    '9201',
    '8101',
    'c40100',
    'd40100',
    'c1',
  ]) {
    assert.throws(() => unpackWire(fromHex(value)), /truncated|Unsupported or invalid MessagePack/)
  }
  assert.throws(() => unpackWire(fromHex('0102')), /Trailing MessagePack data/)
  assert.throws(() => unpackWire(fromHex('810101')), /map keys must be strings/)
  assert.throws(() => unpackWire(fromHex('82a16101a16102')), /Duplicate MessagePack map key/)
  assert.throws(() => unpackWire(new Uint8Array()), /truncated/)
  assert.throws(() => unpackWire('00'), /expects a Uint8Array or ArrayBuffer/)
})

test('wire rejects invalid UTF-8 and 64-bit integers outside the safe range', () => {
  assert.throws(() => unpackWire(fromHex('a1ff')), /valid UTF-8/)
  assert.throws(() => unpackWire(fromHex('a2c328')), /valid UTF-8/)
  for (const value of [
    'cf0020000000000000', // 2^53
    'cfffffffffffffffff',
    'd37fffffffffffffff',
    'd38000000000000000',
  ]) {
    assert.throws(() => unpackWire(fromHex(value)), /safe integer|MAX_SAFE_INTEGER/)
  }
})

test('wire rejects excessively deep values on both encode and decode', () => {
  const deep = []
  let cursor = deep
  for (let index = 0; index < MAX_WIRE_DEPTH + 2; index += 1) {
    const next = []
    cursor.push(next)
    cursor = next
  }
  assert.throws(() => packWire(deep), /maximum nesting depth/)

  const bytes = new Uint8Array(MAX_WIRE_DEPTH + 3)
  bytes.fill(0x91)
  bytes[bytes.length - 1] = 0xc0
  assert.throws(() => unpackWire(bytes), /maximum nesting depth/)
})
