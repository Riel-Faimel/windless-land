import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { normalizePolicy } from './adventure-policy.js'

export const POLICY_LIBRARY_VERSION = 4
// Version 2 and 3 libraries are migrated in memory by normalizePolicy() when read.
const SUPPORTED_LIBRARY_VERSIONS = new Set([2, 3, POLICY_LIBRARY_VERSION])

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
 * Read event policies keyed by binding (worldId + actorId).
 * @param {string} file
 * @returns {Record<string, object>}
 */
export function readPolicyLibrary(file) {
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
    throw new Error(`Adventure event policy is not valid JSON: ${file}`)
  }
  if (!data || !SUPPORTED_LIBRARY_VERSIONS.has(data.version)
    || !data.policies || typeof data.policies !== 'object' || Array.isArray(data.policies)) {
    throw new Error(`Adventure event policy is invalid or unsupported: ${file}`)
  }
  const policies = {}
  for (const [key, policy] of Object.entries(data.policies)) {
    try {
      policies[key] = normalizePolicy(policy)
    } catch (error) {
      // A bad entry should not prevent other agents from loading their policy.
      continue
    }
  }
  return policies
}

export function writePolicyLibrary(file, policies) {
  const normalized = {}
  for (const [key, policy] of Object.entries(policies || {})) {
    normalized[key] = normalizePolicy(policy)
  }
  writeAtomically(file, `${JSON.stringify({
    version: POLICY_LIBRARY_VERSION,
    policies: normalized,
  }, null, 2)}\n`)
  return normalized
}
