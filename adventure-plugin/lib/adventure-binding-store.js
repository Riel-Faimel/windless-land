import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'

const BINDING_VERSION = 1

/**
 * Read the agent currently bound to the companion. Returns null when the file
 * does not exist or does not describe a usable binding; corrupt JSON throws so
 * the caller can log it without preventing the plugin from loading.
 */
export function readBinding(file) {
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
    throw new Error(`Adventure binding state is not valid JSON: ${file}`)
  }
  if (!data
    || data.version !== BINDING_VERSION
    || typeof data.agentId !== 'string'
    || data.agentId.trim() === '') {
    return null
  }
  return { agentId: data.agentId }
}

export function writeBinding(file, binding) {
  if (!binding || typeof binding.agentId !== 'string' || binding.agentId.trim() === '') {
    throw new TypeError('Adventure binding requires a non-empty agentId')
  }
  const content = `${JSON.stringify({ version: BINDING_VERSION, agentId: binding.agentId }, null, 2)}\n`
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
