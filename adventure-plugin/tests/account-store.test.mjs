import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  ACCOUNT_CREDENTIAL_VERSION,
  clearAccountCredential,
  normalizeAccountCredential,
  readAccountCredential,
  writeAccountCredential,
} from '../lib/adventure-account-store.js'

const TEST_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '.cache', 'adventure-plugin-tests')

test('account credential store round-trips resume metadata and never writes a password', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'account-store-'))
  try {
    const file = join(dir, 'account.json')
    assert.equal(readAccountCredential(file), null)

    const written = writeAccountCredential(file, {
      version: 1,
      resumeToken: 'resume-token-value',
      resumeRevision: 3,
      worldId: 'world-1',
      worldName: 'Test World',
      accountName: 'Nick',
      actorId: 'ai-1',
      actorName: 'Nick',
      kind: 'ai',
      savedAt: '2026-12-23T00:00:00.000Z',
      // A caller cannot smuggle secret password material into the file.
      password: 'do-not-store-me',
    })
    assert.equal(written.version, ACCOUNT_CREDENTIAL_VERSION)
    assert.deepEqual(readAccountCredential(file), {
      version: 1,
      resumeToken: 'resume-token-value',
      resumeRevision: 3,
      worldId: 'world-1',
      worldName: 'Test World',
      accountName: 'Nick',
      actorId: 'ai-1',
      actorName: 'Nick',
      kind: 'ai',
      savedAt: '2026-12-23T00:00:00.000Z',
    })
    const text = await readFile(file, 'utf8')
    assert.equal(text.includes('do-not-store-me'), false)
    assert.equal(text.includes('password'), false)
    assert.deepEqual(Object.keys(JSON.parse(text)).sort(), [
      'accountName', 'actorId', 'actorName', 'kind', 'resumeRevision',
      'resumeToken', 'savedAt', 'version', 'worldId', 'worldName',
    ])

    assert.equal(clearAccountCredential(file), true)
    assert.equal(existsSync(file), false)
    assert.equal(readAccountCredential(file), null)
    assert.equal(clearAccountCredential(file), false)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('account credential validation rejects corrupt, old and incomplete files', async () => {
  await mkdir(TEST_ROOT, { recursive: true })
  const dir = await mkdtemp(join(TEST_ROOT, 'account-store-'))
  try {
    const corrupt = join(dir, 'corrupt.json')
    await writeFile(corrupt, '{broken', 'utf8')
    assert.throws(() => readAccountCredential(corrupt), /not valid JSON/)

    const oldVersion = join(dir, 'old.json')
    await writeFile(oldVersion, JSON.stringify({ version: 0, resumeToken: 't' }), 'utf8')
    assert.throws(() => readAccountCredential(oldVersion), /invalid or unsupported/)

    const missing = join(dir, 'missing.json')
    await writeFile(missing, JSON.stringify({
      version: 1,
      resumeToken: 'resume-token',
      worldId: 'world-1',
      accountName: 'Nick',
    }), 'utf8')
    assert.throws(() => readAccountCredential(missing), /requires a non-empty actorId/)

    assert.throws(
      () => normalizeAccountCredential({ resumeToken: '', worldId: 'w', actorId: 'a', accountName: 'n' }),
      /non-empty resumeToken/,
    )
    assert.throws(
      () => normalizeAccountCredential({ resumeToken: 't', worldId: 'w', actorId: 'a', accountName: 'n', resumeRevision: -1 }),
      /resumeRevision must be a non-negative integer/,
    )
    assert.throws(
      () => writeAccountCredential(join(dir, 'invalid.json'), {}),
      /requires a non-empty resumeToken/,
    )
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
