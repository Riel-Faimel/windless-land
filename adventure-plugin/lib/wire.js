import { TextDecoder, TextEncoder } from 'node:util'

/**
 * Minimal, zero-dependency MessagePack codec for the Adventure HTTP wire.
 *
 * Supported values: null, boolean, safe-integer numbers (shortest msgpack
 * int/uint 8/16/32/64), other finite numbers/NaN/Infinity (float64), UTF-8
 * strings (fix/8/16/32), arrays (fix/16/32) and plain objects with string keys
 * (fix/16/32). Decoding also accepts float32. Other msgpack formats (bin, ext,
 * timestamp) and non-string map keys are rejected.
 */

export const WIRE_CONTENT_TYPE = 'application/x-msgpack'
export const MAX_WIRE_DEPTH = 64

const MAX_SAFE_BIGINT = BigInt(Number.MAX_SAFE_INTEGER)
const MIN_SAFE_BIGINT = BigInt(Number.MIN_SAFE_INTEGER)
const encoder = new TextEncoder()
const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })

function unsupported(value) {
  const kind = value === undefined ? 'undefined' : (typeof value === 'object' && value !== null
    ? (value.constructor?.name || 'object')
    : typeof value)
  return new Error(`Unsupported MessagePack value type: ${kind}.`)
}

function depthError() {
  return new Error(`MessagePack value exceeds the maximum nesting depth of ${MAX_WIRE_DEPTH}.`)
}

class Writer {
  constructor() {
    this.bytes = []
  }

  u8(value) {
    this.bytes.push(value & 0xff)
  }

  u16(value) {
    this.bytes.push((value >>> 8) & 0xff, value & 0xff)
  }

  u32(value) {
    this.bytes.push((value >>> 24) & 0xff, (value >>> 16) & 0xff, (value >>> 8) & 0xff, value & 0xff)
  }

  u64(value) {
    const unsigned = BigInt.asUintN(64, BigInt(value))
    for (let shift = 56n; shift >= 0n; shift -= 8n) {
      this.bytes.push(Number((unsigned >> shift) & 0xffn))
    }
  }

  f64(value) {
    const buffer = new ArrayBuffer(8)
    new DataView(buffer).setFloat64(0, value, false)
    this.raw(new Uint8Array(buffer))
  }

  raw(bytes) {
    for (let index = 0; index < bytes.length; index += 1) this.bytes.push(bytes[index])
  }

  header(format, length) {
    if (length <= 15 && (format === 'array' || format === 'map')) {
      this.u8((format === 'array' ? 0x90 : 0x80) | length)
    } else if (length <= 0xffff) {
      this.u8(format === 'array' ? 0xdc : 0xde)
      this.u16(length)
    } else {
      this.u8(format === 'array' ? 0xdd : 0xdf)
      this.u32(length)
    }
  }
}

function encodeString(writer, value) {
  if (typeof value.isWellFormed === 'function' && !value.isWellFormed()) {
    throw new Error('MessagePack strings must be well-formed UTF-16; unpaired surrogates are not supported.')
  }
  const bytes = encoder.encode(value)
  const length = bytes.length
  if (length <= 31) {
    writer.u8(0xa0 | length)
  } else if (length <= 0xff) {
    writer.u8(0xd9)
    writer.u8(length)
  } else if (length <= 0xffff) {
    writer.u8(0xda)
    writer.u16(length)
  } else if (length <= 0xffffffff) {
    writer.u8(0xdb)
    writer.u32(length)
  } else {
    throw new Error('MessagePack string is too long.')
  }
  writer.raw(bytes)
}

function encodeNumber(writer, value) {
  if (!Number.isFinite(value)) {
    throw new RangeError('MessagePack floats must be finite; NaN and Infinity are not supported.')
  }
  if (Number.isInteger(value)) {
    if (!Number.isSafeInteger(value)) {
      throw new RangeError('MessagePack integers must be within the JavaScript safe integer range.')
    }
    if (value >= 0) {
      if (value <= 0x7f) {
        writer.u8(value)
      } else if (value <= 0xff) {
        writer.u8(0xcc)
        writer.u8(value)
      } else if (value <= 0xffff) {
        writer.u8(0xcd)
        writer.u16(value)
      } else if (value <= 0xffffffff) {
        writer.u8(0xce)
        writer.u32(value)
      } else {
        writer.u8(0xcf)
        writer.u64(value)
      }
    } else if (value >= -32) {
      writer.u8(0x100 + value)
    } else if (value >= -128) {
      writer.u8(0xd0)
      writer.u8(value)
    } else if (value >= -32768) {
      writer.u8(0xd1)
      writer.u16(value)
    } else if (value >= -2147483648) {
      writer.u8(0xd2)
      writer.u32(value)
    } else {
      writer.u8(0xd3)
      writer.u64(value)
    }
    return
  }
  writer.u8(0xcb)
  writer.f64(value)
}

function encodeValue(writer, value, depth) {
  if (value === null) {
    writer.u8(0xc0)
    return
  }
  if (typeof value === 'boolean') {
    writer.u8(value ? 0xc3 : 0xc2)
    return
  }
  if (typeof value === 'number') {
    encodeNumber(writer, value)
    return
  }
  if (typeof value === 'string') {
    encodeString(writer, value)
    return
  }
  if (typeof value !== 'object') throw unsupported(value)
  if (depth >= MAX_WIRE_DEPTH) throw depthError()
  if (Array.isArray(value)) {
    writer.header('array', value.length)
    for (let index = 0; index < value.length; index += 1) {
      encodeValue(writer, value[index], depth + 1)
    }
    return
  }
  const prototype = Object.getPrototypeOf(value)
  if (prototype !== Object.prototype && prototype !== null) throw unsupported(value)
  if (Object.getOwnPropertySymbols(value).length > 0) {
    throw new Error('MessagePack map keys must be strings; symbol keys are not supported.')
  }
  const keys = Object.keys(value)
  writer.header('map', keys.length)
  for (const key of keys) {
    encodeString(writer, key)
    encodeValue(writer, value[key], depth + 1)
  }
}

/** Encode one supported JavaScript value as standard MessagePack bytes. */
export function packWire(value) {
  const writer = new Writer()
  encodeValue(writer, value, 0)
  return Uint8Array.from(writer.bytes)
}

class Reader {
  constructor(bytes) {
    this.bytes = bytes
    this.view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    this.offset = 0
  }

  need(length) {
    if (!Number.isSafeInteger(length) || length < 0 || length > this.bytes.length - this.offset) {
      throw new Error('Unexpected end of MessagePack input (truncated data).')
    }
  }

  u8() {
    this.need(1)
    const value = this.bytes[this.offset]
    this.offset += 1
    return value
  }

  u16() {
    this.need(2)
    const value = this.view.getUint16(this.offset, false)
    this.offset += 2
    return value
  }

  u32() {
    this.need(4)
    const value = this.view.getUint32(this.offset, false)
    this.offset += 4
    return value
  }

  u64() {
    this.need(8)
    const value = this.view.getBigUint64(this.offset, false)
    this.offset += 8
    if (value > MAX_SAFE_BIGINT) {
      throw new RangeError('MessagePack uint64 exceeds Number.MAX_SAFE_INTEGER.')
    }
    return Number(value)
  }

  i64() {
    this.need(8)
    const value = this.view.getBigInt64(this.offset, false)
    this.offset += 8
    if (value > MAX_SAFE_BIGINT || value < MIN_SAFE_BIGINT) {
      throw new RangeError('MessagePack int64 is outside the JavaScript safe integer range.')
    }
    return Number(value)
  }

  f32() {
    this.need(4)
    const value = this.view.getFloat32(this.offset, false)
    this.offset += 4
    if (!Number.isFinite(value)) {
      throw new Error('MessagePack floats must be finite; NaN and Infinity are not supported.')
    }
    return value
  }

  f64() {
    this.need(8)
    const value = this.view.getFloat64(this.offset, false)
    this.offset += 8
    if (!Number.isFinite(value)) {
      throw new Error('MessagePack floats must be finite; NaN and Infinity are not supported.')
    }
    return value
  }
}

function decodeString(reader, length) {
  reader.need(length)
  const bytes = reader.bytes.subarray(reader.offset, reader.offset + length)
  reader.offset += length
  try {
    return decoder.decode(bytes)
  } catch (error) {
    throw new Error('MessagePack string is not valid UTF-8.')
  }
}

function decodeArray(reader, length, depth) {
  if (depth >= MAX_WIRE_DEPTH) throw depthError()
  reader.need(length)
  const values = new Array(length)
  for (let index = 0; index < length; index += 1) {
    values[index] = decodeValue(reader, depth + 1)
  }
  return values
}

function decodeMap(reader, length, depth) {
  if (depth >= MAX_WIRE_DEPTH) throw depthError()
  reader.need(length * 2)
  const value = {}
  const seen = new Set()
  for (let index = 0; index < length; index += 1) {
    const key = decodeValue(reader, depth + 1)
    if (typeof key !== 'string') {
      throw new Error('MessagePack map keys must be strings.')
    }
    if (seen.has(key)) {
      throw new Error(`Duplicate MessagePack map key ${JSON.stringify(key)}.`)
    }
    seen.add(key)
    const item = decodeValue(reader, depth + 1)
    Object.defineProperty(value, key, {
      value: item,
      enumerable: true,
      configurable: true,
      writable: true,
    })
  }
  return value
}

function decodeValue(reader, depth) {
  const byte = reader.u8()
  if (byte <= 0x7f) return byte
  if (byte >= 0xe0) return byte - 0x100
  if (byte >= 0xa0 && byte <= 0xbf) return decodeString(reader, byte & 0x1f)
  if (byte >= 0x90 && byte <= 0x9f) return decodeArray(reader, byte & 0x0f, depth)
  if (byte >= 0x80 && byte <= 0x8f) return decodeMap(reader, byte & 0x0f, depth)
  switch (byte) {
    case 0xc0: return null
    case 0xc2: return false
    case 0xc3: return true
    case 0xca: return reader.f32()
    case 0xcb: return reader.f64()
    case 0xcc: return reader.u8()
    case 0xcd: return reader.u16()
    case 0xce: return reader.u32()
    case 0xcf: return reader.u64()
    case 0xd0: {
      const value = reader.u8()
      return value >= 0x80 ? value - 0x100 : value
    }
    case 0xd1: {
      reader.need(2)
      const value = reader.view.getInt16(reader.offset, false)
      reader.offset += 2
      return value
    }
    case 0xd2: {
      reader.need(4)
      const value = reader.view.getInt32(reader.offset, false)
      reader.offset += 4
      return value
    }
    case 0xd3: return reader.i64()
    case 0xd9: return decodeString(reader, reader.u8())
    case 0xda: return decodeString(reader, reader.u16())
    case 0xdb: return decodeString(reader, reader.u32())
    case 0xdc: return decodeArray(reader, reader.u16(), depth)
    case 0xdd: return decodeArray(reader, reader.u32(), depth)
    case 0xde: return decodeMap(reader, reader.u16(), depth)
    case 0xdf: return decodeMap(reader, reader.u32(), depth)
    default:
      throw new Error(`Unsupported or invalid MessagePack format byte 0x${byte.toString(16).padStart(2, '0')}.`)
  }
}

function toBytes(input) {
  if (input instanceof Uint8Array) return input
  if (input instanceof ArrayBuffer) return new Uint8Array(input)
  if (ArrayBuffer.isView(input)) {
    return new Uint8Array(input.buffer, input.byteOffset, input.byteLength)
  }
  throw new TypeError('unpackWire expects a Uint8Array or ArrayBuffer.')
}

/** Decode exactly one MessagePack value; trailing or truncated data is rejected. */
export function unpackWire(input) {
  const bytes = toBytes(input)
  const reader = new Reader(bytes)
  const value = decodeValue(reader, 0)
  if (reader.offset !== bytes.length) {
    throw new Error(`Trailing MessagePack data (${bytes.length - reader.offset} extra byte(s)).`)
  }
  return value
}
