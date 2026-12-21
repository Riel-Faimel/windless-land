import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'

const BINDING_VERSION = 3

function isNonEmptyString(value) {
  return typeof value === 'string' && value.trim() !== ''
}

function writeAtomically(file, content) {
  mkdirSync(dirname(file), { recursive: true })
  const tempFile = `${file}.${process.pid}.${randomUUID()}.tmp`
  try {
    writeFileSync(tempFile, content, { encoding: 'utf8', mode: 0o600 })
    try {
      renameSync(tempFile, file)
    } catch (renameError) {
      // Some filesystems refuse replacing an existing file; fall back to direct write.
      writeFileSync(file, content, { encoding: 'utf8', mode: 0o600 })
      try {
        unlinkSync(tempFile)
      } catch (cleanupError) {
        // The temp file may already be gone.
      }
    }
  } catch (error) {
    try {
      unlinkSync(tempFile)
    } catch (cleanupError) {
      // Ignore cleanup failure.
    }
    throw error
  }
}

/**
 * Read all agent -> actor bindings.
 * @param {string} file
 * @returns {Record<string, { worldId: string, actorId: string }>}
 */
export function readBindings(file) {
  let content
  try {
    content = readFileSync(file, 'utf8')
  } catch (error) {
    if (error && error.code === 'ENOENT') return {}
    throw error
  }
  let data
  try {
    data = JSON.parse(content)
  } catch (error) {
    throw new Error(`Adventure binding state is not valid JSON: ${file}`)
  }
  if (!data || data.version !== BINDING_VERSION
    || !data.bindings || typeof data.bindings !== 'object' || Array.isArray(data.bindings)) {
    throw new Error(`Adventure binding state is invalid or unsupported: ${file}`)
  }
  const bindings = {}
  for (const [agentId, binding] of Object.entries(data.bindings)) {
    if (!isNonEmptyString(agentId) || !binding || typeof binding !== 'object') continue
    if (!isNonEmptyString(binding.worldId) || !isNonEmptyString(binding.actorId)) continue
    bindings[agentId] = {
      worldId: binding.worldId.trim(),
      actorId: binding.actorId.trim(),
    }
  }
  return bindings
}

/**
 * Persist all bindings. The map is the source of truth for multiple AI agents.
 * @param {string} file
 * @param {Record<string, { worldId: string, actorId: string }>} bindings
 */
export function writeBindings(file, bindings) {
  const normalized = {}
  for (const [agentId, binding] of Object.entries(bindings || {})) {
    if (!isNonEmptyString(agentId)) {
      throw new TypeError('Adventure binding requires non-empty agent ids')
    }
    if (!binding || !isNonEmptyString(binding.worldId) || !isNonEmptyString(binding.actorId)) {
      throw new TypeError('Adventure binding requires non-empty worldId and actorId')
    }
    normalized[agentId] = {
      worldId: binding.worldId.trim(),
      actorId: binding.actorId.trim(),
    }
  }
  writeAtomically(file, `${JSON.stringify({
    version: BINDING_VERSION,
    bindings: normalized,
  }, null, 2)}\n`)
}
