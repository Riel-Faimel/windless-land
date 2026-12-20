/**
 * The stable contract between the Gomoku AI tools and any game server adapter.
 *
 * The tool layer talks only to this interface. Replacing the Go server (new
 * transport, new implementation, or a proxy in front of another service) means
 * writing another adapter that returns the canonical room shape below; the
 * gomoku_* tool definitions and handlers do not need to change.
 *
 * @typedef {Object} PlayerView
 * @property {string} name
 * @property {'black' | 'white'} side
 * @property {'human' | 'ai'} kind
 *
 * @typedef {Object} MoveView
 * @property {number} seq
 * @property {number} x
 * @property {number} y
 * @property {'black' | 'white'} side
 * @property {string} player
 * @property {string} notation
 * @property {number} time
 *
 * @typedef {Object} ChatView
 * @property {number} id
 * @property {string} playerName
 * @property {'black' | 'white'} side
 * @property {'human' | 'ai'} kind
 * @property {string} text
 * @property {number} time
 *
 * @typedef {Object} RoomView
 * @property {string} code
 * @property {number} version
 * @property {'waiting' | 'playing' | 'finished'} status
 * @property {'' | 'black' | 'white'} turn
 * @property {'' | 'black' | 'white' | 'draw'} winner
 * @property {'' | 'five' | 'full' | 'resign'} endReason
 * @property {number[][]} board 15 rows of 15 cell values (0 empty, 1 black, 2 white)
 * @property {PlayerView[]} players
 * @property {MoveView[]} moves
 * @property {ChatView[]} chat
 * @property {MoveView | null} lastMove
 * @property {number} createdAt
 * @property {number} updatedAt
 *
 * @typedef {Object} RoomSummary
 * @property {string} code
 * @property {number} version
 * @property {'waiting' | 'playing' | 'finished'} status
 * @property {'' | 'black' | 'white'} turn
 * @property {'' | 'black' | 'white' | 'draw'} winner
 * @property {'' | 'five' | 'full' | 'resign'} endReason
 * @property {PlayerView[]} players
 * @property {number} moveCount
 * @property {MoveView | null} lastMove
 * @property {number} createdAt
 * @property {number} updatedAt
 *
 * @typedef {Object} SeatResult
 * @property {RoomView} room
 * @property {'black' | 'white'} side
 * @property {string} token
 *
 * @typedef {Object} WaitResult
 * @property {RoomView} room
 * @property {boolean} changed
 *
 * @typedef {Object} GameService
 * @property {string} publicUrl Browser-facing base URL, without a trailing slash.
 * @property {(input: { name: string, side?: string, kind?: string, signal?: AbortSignal }) => Promise<SeatResult>} createRoom
 * @property {(input: { room: string, token?: string, name: string, side?: string, kind?: string, signal?: AbortSignal }) => Promise<SeatResult>} joinRoom
 * @property {(input?: { includeFinished?: boolean, signal?: AbortSignal }) => Promise<RoomSummary[]>} listRooms
 * @property {(input: { room: string, signal?: AbortSignal }) => Promise<RoomView>} getRoom
 * @property {(input: { room: string, since: number, timeoutSeconds?: number, signal?: AbortSignal }) => Promise<WaitResult>} waitForRoom
 * @property {(input: { room: string, token: string, x: number, y: number, signal?: AbortSignal }) => Promise<RoomView>} move
 * @property {(input: { room: string, token: string, text: string, signal?: AbortSignal }) => Promise<RoomView>} chat
 * @property {(input: { room: string, token: string, signal?: AbortSignal }) => Promise<RoomView>} resign
 * @property {(input: { room: string, token: string, signal?: AbortSignal }) => Promise<RoomView>} rematch
 * @property {(code: string) => string} roomUrl
 */

export const GAME_SERVICE_METHODS = Object.freeze([
  'createRoom',
  'joinRoom',
  'listRooms',
  'getRoom',
  'waitForRoom',
  'move',
  'chat',
  'resign',
  'rematch',
  'roomUrl',
])

/**
 * Validate the shape of a server adapter before its tools are registered.
 * @param {unknown} service
 * @returns {GameService}
 */
export function assertGameService(service) {
  if (service === null || typeof service !== 'object') {
    throw new TypeError('GameService must be an object')
  }
  for (const method of GAME_SERVICE_METHODS) {
    if (typeof service[method] !== 'function') {
      throw new TypeError(`GameService is missing method "${method}()"`)
    }
  }
  if (typeof service.publicUrl !== 'string' || service.publicUrl.trim() === '') {
    throw new TypeError('GameService must expose a non-empty publicUrl string')
  }
  return /** @type {GameService} */ (service)
}
