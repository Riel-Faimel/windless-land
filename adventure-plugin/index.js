import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { AdventureHttpService } from './lib/adventure-http-service.js'
import { registerAdventureTools } from './lib/adventure-tools.js'
import { assertAdventureService } from './lib/game-service.js'

export const name = 'yam-adventure'
export const inject = ['tools']

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const DEFAULT_SESSION_FILE = resolve(PLUGIN_DIR, '..', 'saves', 'session.json')

export function apply(ctx) {
  const service = assertAdventureService(new AdventureHttpService({
    sessionFile: DEFAULT_SESSION_FILE,
  }))
  registerAdventureTools(ctx, { service })
}

