/**
 * The stable contract between the Adventure AI tools and a game-session adapter.
 *
 * Tools call only this interface. Replacing the transport or game API means
 * writing another adapter; the adventure_* tool definitions stay untouched.
 *
 * @typedef {Object} AdventureActor
 * @property {string} [name]
 * @property {number} x
 * @property {number} y
 * @property {number} steps
 * @property {number} chunkX
 * @property {number} chunkY
 *
 * @typedef {Object} AdventureState
 * @property {string} worldId
 * @property {string} worldName
 * @property {string} seed
 * @property {number} revision
 * @property {number} generatedChunks
 * @property {AdventureActor} human
 * @property {AdventureActor | null} companion
 * @property {{ dx: number, dy: number } | null} humanOffset
 * @property {{ x0: number, y0: number, width: number, height: number, tiles: number[][], walkable: boolean[][] }} view
 *
 * @typedef {Object} AdventureService
 * @property {(input?: { signal?: AbortSignal, expectedWorldId?: string }) => Promise<AdventureState>} getState
 * @property {(input?: { radius?: number, waitMs?: number, sinceRevision?: number | null, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ observation: object, changed: boolean, longPoll: boolean }>} [observe]
 * @property {(input?: { name?: string, signal?: AbortSignal }) => Promise<{ created: boolean, companion: object, state: AdventureState }>} join
 * @property {(input: { dx: number, dy: number, steps?: number, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { moved: number, blocked: string | null }, state: AdventureState }>} move
 * @property {(input: { text: string, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ text: string }>} say
 */

export const ADVENTURE_SERVICE_METHODS = Object.freeze(['getState', 'join', 'move', 'say'])

/**
 * Validate an adapter before its tools are registered.
 * @param {unknown} service
 * @returns {AdventureService}
 */
export function assertAdventureService(service) {
  if (service === null || typeof service !== 'object') {
    throw new TypeError('AdventureService must be an object')
  }
  for (const method of ADVENTURE_SERVICE_METHODS) {
    if (typeof service[method] !== 'function') {
      throw new TypeError(`AdventureService is missing method "${method}()"`)
    }
  }
  if (service.observe !== undefined && typeof service.observe !== 'function') {
    throw new TypeError('AdventureService observe must be a function when provided')
  }
  return /** @type {AdventureService} */ (service)
}
