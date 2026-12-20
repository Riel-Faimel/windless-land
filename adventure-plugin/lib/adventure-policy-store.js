import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { normalizePolicy } from './adventure-policy.js'

/**
 * Read the persisted companion-wide event policy. Missing files return null so
 * the plugin can fall back to its built-in defaults.
 */
export function readPolicy(file) {
  let content
  try {
    content = readFileSync(file, 'utf8')
  } catch (error) {
    if (error && error.code === 'ENOENT') return null
    throw error
  }
  let data
  try {
    data = JSON.parse(content)
  } catch (error) {
    throw new Error(`Adventure event policy is not valid JSON: ${file}`)
  }
  try {
    return normalizePolicy(data)
  } catch (error) {
    throw new Error(`Adventure event policy is invalid: ${error.message}`)
  }
}

export function writePolicy(file, policy) {
  const normalized = normalizePolicy(policy)
  const content = `${JSON.stringify(normalized, null, 2)}\n`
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
  return normalized
}
