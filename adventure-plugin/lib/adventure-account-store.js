import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'

export const ACCOUNT_CREDENTIAL_VERSION = 1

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
      // Some filesystems refuse replacing an existing file; fall back to a direct write.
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
 * Keep only the fields that are safe and useful to persist. Password material
 * is never accepted or written: the only secret here is the server-issued
 * resume token, which can be revoked with adventure_logout.
 */
export function normalizeAccountCredential(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new TypeError('Adventure account credential must be an object')
  }
  if (!isNonEmptyString(input.resumeToken)) {
    throw new TypeError('Adventure account credential requires a non-empty resumeToken')
  }
  if (!isNonEmptyString(input.worldId)) {
    throw new TypeError('Adventure account credential requires a non-empty worldId')
  }
  if (!isNonEmptyString(input.actorId)) {
    throw new TypeError('Adventure account credential requires a non-empty actorId')
  }
  if (!isNonEmptyString(input.accountName)) {
    throw new TypeError('Adventure account credential requires a non-empty accountName')
  }
  const resumeRevision = input.resumeRevision
  if (resumeRevision !== undefined
    && (!Number.isInteger(resumeRevision) || resumeRevision < 0)) {
    throw new TypeError('Adventure account credential resumeRevision must be a non-negative integer')
  }
  return {
    version: ACCOUNT_CREDENTIAL_VERSION,
    resumeToken: input.resumeToken.trim(),
    resumeRevision: resumeRevision ?? 0,
    worldId: input.worldId.trim(),
    worldName: typeof input.worldName === 'string' ? input.worldName : '',
    accountName: input.accountName.trim(),
    actorId: input.actorId.trim(),
    actorName: typeof input.actorName === 'string' ? input.actorName : '',
    kind: typeof input.kind === 'string' && input.kind !== '' ? input.kind : 'ai',
    savedAt: typeof input.savedAt === 'string' && input.savedAt !== ''
      ? input.savedAt
      : new Date().toISOString(),
  }
}

/**
 * Read the saved account credential. A missing file means "not logged in".
 * @param {string} file
 * @returns {ReturnType<typeof normalizeAccountCredential> | null}
 */
export function readAccountCredential(file) {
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
    throw new Error(`Adventure account credential is not valid JSON: ${file}`)
  }
  if (!data || data.version !== ACCOUNT_CREDENTIAL_VERSION) {
    throw new Error(`Adventure account credential is invalid or unsupported: ${file}`)
  }
  try {
    return normalizeAccountCredential(data)
  } catch (error) {
    throw new Error(`Adventure account credential is invalid: ${file}: ${error.message}`)
  }
}

/**
 * Persist the allowlisted credential fields atomically with owner-only mode.
 * @param {string} file
 * @param {Parameters<typeof normalizeAccountCredential>[0]} credential
 */
export function writeAccountCredential(file, credential) {
  const normalized = normalizeAccountCredential(credential)
  writeAtomically(file, `${JSON.stringify(normalized, null, 2)}\n`)
  return normalized
}

/**
 * Remove the local credential. The server-side logout response is handled by
 * the caller; a missing file is already logged out.
 * @param {string} file
 */
export function clearAccountCredential(file) {
  try {
    unlinkSync(file)
    return true
  } catch (error) {
    if (error && error.code === 'ENOENT') return false
    throw error
  }
}
