/**
 * The contract between the Adventure plugin and a game-session adapter.
 *
 * The shared adapter manages the current world/session and controller claims.
 * `bindAdventureService()` narrows it to one actor for tools, the watcher and
 * fixed actions.
 *
 * @typedef {Object} AdventureActor
 * @property {string} actorId
 * @property {'human'|'ai'|string} kind
 * @property {string} [name]
 * @property {number} x
 * @property {number} y
 * @property {number} steps
 * @property {number} chunkX
 * @property {number} chunkY
 * @property {string | null} [speech]
 *
 * @typedef {Object} AdventureState
 * @property {string} worldId
 * @property {string} worldName
 * @property {string} seed
 * @property {number} revision
 * @property {number} generatedChunks
 * @property {string | null} selfActorId
 * @property {AdventureActor | null} self
 * @property {AdventureActor[]} actors
 * @property {{ x0: number, y0: number, width: number, height: number, tiles: number[][], walkable: boolean[][] }} view
 * @property {{ right_hand: (object|null)[], left_hand: (object|null)[], backpack: (object|null)[] }} [inventory]
 * @property {{ needs: { hydration: number, nutrition: number, bodyTemperatureC: number, energy: number, morale: number }, conditions: { key: string, name: string, phase: string }[], symptoms: string[] }} [body]
 * @property {boolean} [resting]
 * @property {boolean} [sleeping]
 * @property {number} [sleepElapsed] Game hours slept in the current sleep; 0 when awake.
 * @property {boolean} [sleepCanWake] Whether the minimum sleep has been reached.
 * @property {number | null} [sleepQuality]
 * @property {{ id: string, x: number, y: number, expiresAt: number }[]} [campfires]
 *
 * @typedef {Object} AdventureService
 * @property {(input?: { signal?: AbortSignal }) => Promise<object>} worldInfo
 * @property {(input?: { actorId: string, width?: number, height?: number, signal?: AbortSignal, expectedWorldId?: string }) => Promise<AdventureState>} getState
 * @property {(input?: { actorId: string, radius?: number, waitMs?: number, sinceRevision?: number | null, signal?: AbortSignal }) => Promise<{ observation: object, changed: boolean, longPoll: boolean }>} observe
 * @property {(input?: { name: string, password: string, owner?: string, signal?: AbortSignal }) => Promise<object>} loginAccount
 * @property {(input?: { joinCode: string, name: string, password: string, kind?: string, owner?: string, signal?: AbortSignal }) => Promise<object>} registerAccount
 * @property {(input?: { resumeToken: string, owner?: string, signal?: AbortSignal }) => Promise<object>} resumeAccount
 * @property {(input?: { owner?: string, actorId?: string, signal?: AbortSignal }) => Promise<object>} logoutAccount
 * @property {(input?: { owner?: string, actorId?: string, expectedWorldId?: string, signal?: AbortSignal }) => Promise<object>} heartbeatAccount
 * @property {(input: { actorId: string, dx: number, dy: number, steps?: number, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { moved: number, blockedBy: object | null, generated: number }, state: AdventureState }>} move
 * @property {(input: { actorId: string, text: string, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ text: string }>} say
 * @property {(input: { actorId: string, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { collected: object | null, reason?: string }, inventory?: object, state: AdventureState }>} [interact]
 * @property {(input: { actorId: string, hand: 'left' | 'right', slotIndex: number, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { used: boolean, item?: string, reason?: string }, inventory?: object, state: AdventureState }>} [useItem]
 * @property {(input: { actorId: string, resting: boolean, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { resting: boolean, reason?: string, campfireId?: string }, state: AdventureState }>} [rest]
 * @property {(input: { actorId: string, sleeping: boolean, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { sleeping: boolean, sleepElapsed?: number, sleepCanWake?: boolean, sleepQuality?: number, reason?: string }, state: AdventureState }>} [sleep]
 * @property {(input: { actorId: string, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ inventory: object }>} [inventory]
 * @property {(input: { actorId: string, from: string, fromIndex: number, to: string, toIndex: number, signal?: AbortSignal, expectedWorldId?: string }) => Promise<{ result: { moved: boolean }, inventory: object }>} [inventoryMove]
 */

export const ADVENTURE_SERVICE_METHODS = Object.freeze([
  'worldInfo',
  'getState',
  'observe',
  'move',
  'say',
  'registerAccount',
  'loginAccount',
  'resumeAccount',
  'logoutAccount',
  'heartbeatAccount',
])

/**
 * Validate an adapter before the plugin registers tools or starts watchers.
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
  return /** @type {AdventureService} */ (service)
}
