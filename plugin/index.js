import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import {
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { networkInterfaces } from 'node:os'
import { dirname, isAbsolute, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { assertGameService } from './lib/game-service.js'
import { formatState, signatureOf } from './lib/gomoku-format.js'
import { GomokuHttpService } from './lib/gomoku-http-service.js'
import { registerGomokuTools } from './lib/gomoku-tools.js'

export const name = 'yam-gomoku'
export const inject = ['tools', 'agents']

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const APP_NAME = 'yam-gomoku'
const NOTIFICATION_SOURCE = 'yam-gomoku'
const DEFAULT_PORT = 47901
const DEFAULT_BIND = '127.0.0.1'

// ---------------------------------------------------------------- configuration

function stripTrailingSlash(value) {
  return value.replace(/\/+$/, '')
}

function resolvePackagePath(value, fallback) {
  if (typeof value !== 'string' || value.trim() === '') return fallback
  const trimmed = value.trim()
  return isAbsolute(trimmed) ? trimmed : resolve(PLUGIN_DIR, trimmed)
}

function connectHost(bind) {
  if (bind === '0.0.0.0') return '127.0.0.1'
  if (bind === '::' || bind === '[::]') return '[::1]'
  if (bind.includes(':') && !bind.startsWith('[')) return `[${bind}]`
  return bind
}

function detectLanIPv4() {
  try {
    for (const entries of Object.values(networkInterfaces())) {
      for (const entry of entries || []) {
        if (entry && entry.family === 'IPv4' && !entry.internal) return entry.address
      }
    }
  } catch (error) {
    // Network interfaces are optional for local play.
  }
  return null
}

function defaultPublicUrl(bind, port) {
  if (bind === '0.0.0.0' || bind === '::' || bind === '[::]') {
    const lan = detectLanIPv4()
    if (lan) return `http://${lan}:${port}`
  }
  return `http://127.0.0.1:${port}`
}

function resolveConfig(raw) {
  const input = raw && typeof raw === 'object' ? raw : {}
  const port = input.port === undefined ? DEFAULT_PORT : Number(input.port)
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('yam-gomoku config: port must be an integer between 1 and 65535')
  }
  const bind = typeof input.bind === 'string' && input.bind.trim() !== ''
    ? input.bind.trim()
    : DEFAULT_BIND
  const dataDir = resolvePackagePath(input.dataDir, join(PLUGIN_DIR, 'data'))
  const binaryName = process.platform === 'win32' ? 'yam-server.exe' : 'yam-server'
  const serverPath = resolvePackagePath(input.serverPath, join(PLUGIN_DIR, 'bin', binaryName))
  const internalUrl = typeof input.internalUrl === 'string' && input.internalUrl.trim() !== ''
    ? stripTrailingSlash(input.internalUrl.trim())
    : `http://${connectHost(bind)}:${port}`
  const publicUrl = typeof input.publicUrl === 'string' && input.publicUrl.trim() !== ''
    ? stripTrailingSlash(input.publicUrl.trim())
    : defaultPublicUrl(bind, port)
  return {
    port,
    bind,
    dataDir,
    serverPath,
    internalUrl,
    publicUrl,
    autoStart: input.autoStart !== false,
    notify: input.notify !== false,
    statePath: join(dataDir, 'plugin-state.json'),
  }
}

function seatKey(agentId, room) {
  return `${agentId}\u0000${room}`
}

// ---------------------------------------------------------------- plugin

export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)
  const seats = new Map()
  const watchers = new Map()
  let disposed = false
  let startPromise = null
  let spawnedChild = null
  let spawnedError = null
  let lastWatcherLogAt = 0

  const log = (...args) => console.error('[yam-gomoku]', ...args)

  function loadSeats() {
    let raw
    try {
      raw = readFileSync(config.statePath, 'utf8')
    } catch (error) {
      if (!error || error.code !== 'ENOENT') log('Could not read saved seats:', error?.message || error)
      return
    }
    try {
      const data = JSON.parse(raw)
      if (!data || !Array.isArray(data.seats)) return
      for (const item of data.seats) {
        if (!item || typeof item.agentId !== 'string' || typeof item.room !== 'string' || typeof item.token !== 'string') {
          continue
        }
        const side = item.side === 'black' || item.side === 'white' ? item.side : ''
        const room = item.room.trim().toUpperCase()
        if (!side || !/^[A-Z0-9]{6}$/.test(room) || item.token.trim() === '') continue
        const key = seatKey(item.agentId, room)
        seats.set(key, {
          key,
          agentId: item.agentId,
          room,
          side,
          token: item.token,
          name: typeof item.name === 'string' && item.name.trim() !== '' ? item.name : 'DeepSeek',
        })
      }
    } catch (error) {
      log('Ignoring corrupt saved seats file:', error?.message || error)
    }
  }

  function persistSeats() {
    const state = {
      version: 1,
      seats: [...seats.values()].map((seat) => ({
        agentId: seat.agentId,
        room: seat.room,
        side: seat.side,
        token: seat.token,
        name: seat.name,
      })),
    }
    let temp = ''
    try {
      mkdirSync(config.dataDir, { recursive: true })
      temp = join(config.dataDir, `plugin-state-${process.pid}-${randomUUID()}.tmp`)
      const content = `${JSON.stringify(state, null, 2)}\n`
      writeFileSync(temp, content, { mode: 0o600 })
      try {
        renameSync(temp, config.statePath)
      } catch (renameError) {
        // Some filesystems refuse replacing an existing file; fall back to a direct write.
        writeFileSync(config.statePath, content, { mode: 0o600 })
        try {
          unlinkSync(temp)
        } catch (cleanupError) {
          // The temp file may already be gone.
        }
      }
    } catch (error) {
      log('Could not save seats:', error?.message || error)
      if (temp) {
        try {
          unlinkSync(temp)
        } catch (cleanupError) {
          // Ignore cleanup failure.
        }
      }
    }
  }

  // -------------------------------------------------------------- server process

  async function healthCheck() {
    try {
      const response = await fetch(`${config.internalUrl}/healthz`, {
        signal: AbortSignal.timeout(1000),
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) return null
      const body = await response.json().catch(() => null)
      return body && body.name === APP_NAME ? body : null
    } catch (error) {
      return null
    }
  }

  function serverLogTail(limit = 4000) {
    try {
      return readFileSync(join(config.dataDir, 'server.log'), 'utf8').slice(-limit)
    } catch (error) {
      return ''
    }
  }

  function startServerProcess() {
    spawnedError = null
    const args = ['-addr', `${config.bind}:${config.port}`, '-data', config.dataDir]
    let logFd
    try {
      mkdirSync(config.dataDir, { recursive: true })
      logFd = openSync(join(config.dataDir, 'server.log'), 'a')
    } catch (error) {
      spawnedError = error
      throw new Error(`Failed to open the Gomoku server log: ${error.message}`)
    }
    let child
    try {
      // File-backed stdio keeps the server working in sandboxes that deny
      // named pipes, and leaves a durable log for startup failures.
      child = spawn(config.serverPath, args, {
        cwd: PLUGIN_DIR,
        windowsHide: true,
        stdio: ['ignore', logFd, logFd],
      })
    } catch (error) {
      try {
        closeSync(logFd)
      } catch (closeError) {
        // Ignore a double-close race.
      }
      spawnedError = error
      throw new Error(`Failed to start the Gomoku game server (${config.serverPath}): ${error.message}`)
    }
    try {
      closeSync(logFd)
    } catch (closeError) {
      // The child keeps its inherited descriptor.
    }
    spawnedChild = child
    child.once('error', (error) => {
      if (spawnedChild === child) spawnedError = error
    })
  }

  function ensureServer() {
    if (disposed) return Promise.reject(new Error('The Gomoku plugin has been unloaded.'))
    if (startPromise) return startPromise
    startPromise = (async () => {
      const existing = await healthCheck()
      if (existing) return existing
      if (!config.autoStart) {
        throw new Error(`The Gomoku game server is not running at ${config.internalUrl}. Start it manually or set autoStart: true in the plugin config.`)
      }
      if (!existsSync(config.serverPath)) {
        throw new Error(`Gomoku game server binary not found at ${config.serverPath}. Build the server or set serverPath in the plugin config.`)
      }
      if (disposed) throw new Error('The Gomoku plugin has been unloaded.')
      startServerProcess()
      const deadline = Date.now() + 12000
      while (Date.now() < deadline) {
        if (disposed) throw new Error('The Gomoku plugin has been unloaded.')
        if (spawnedError) {
          throw new Error(`Failed to start the Gomoku game server: ${spawnedError.message}`)
        }
        const child = spawnedChild
        if (child && (child.exitCode !== null || child.signalCode !== null)) {
          const late = await healthCheck()
          if (late) return late
          const output = serverLogTail().trim()
          throw new Error(
            `The Gomoku game server exited early (code ${child.exitCode ?? child.signalCode ?? 'unknown'}).${output ? ` Output: ${output}` : ''}`,
          )
        }
        const ready = await healthCheck()
        if (ready) return ready
        await delay(150)
      }
      const output = serverLogTail().trim()
      if (spawnedChild && spawnedChild.exitCode === null && spawnedChild.signalCode === null) {
        try {
          spawnedChild.kill()
        } catch (error) {
          // Ignore a failed cleanup of an unhealthy process.
        }
      }
      throw new Error(`The Gomoku game server did not become ready at ${config.internalUrl} within 12 seconds.${output ? ` Output: ${output}` : ''}`)
    })().finally(() => {
      startPromise = null
    })
    return startPromise
  }

  // This adapter is the tool layer's only server-specific dependency. Replace
  // it to move to another server implementation; the gomoku_* tools use only
  // the GameService contract.
  const service = assertGameService(new GomokuHttpService({
    baseUrl: config.internalUrl,
    publicUrl: config.publicUrl,
    ensureReady: ensureServer,
  }))

  // -------------------------------------------------------------- seats and watchers

  function rememberSeat(agent, view, side, token, playerNameValue) {
    const room = String(view.code).toUpperCase()
    const agentId = String(agent.id)
    const key = seatKey(agentId, room)
    const previous = seats.get(key)
    const binding = previous || { key, agentId, room, side, token, name: playerNameValue }
    const changed = !previous || previous.side !== side || previous.token !== token
    binding.agentId = agentId
    binding.room = room
    binding.side = side
    binding.token = token
    binding.name = playerNameValue
    seats.set(key, binding)
    persistSeats()
    if (changed) {
      const old = watchers.get(key)
      if (old) {
        old.abort.abort()
        watchers.delete(key)
      }
    }
    return binding
  }

  function logWatcherError(error, failures) {
    const now = Date.now()
    if (failures > 1 && now - lastWatcherLogAt < 30000) return
    lastWatcherLogAt = now
    log('Room watcher:', error?.message || error)
  }

  // Stale queued notices for one room are usually superseded. When keepVersion
  // is set, the reminder for that exact room version survives a tool result so
  // an AI that ends its reply without moving still gets woken once.
  function clearPendingNotifications(agent, room, options = {}) {
    if (!agent || !agent.inbox || !Array.isArray(agent.inbox.nextTurn)) return
    const marker = `[room:${room}]`
    const keepVersion = options.keepVersion ?? null
    const keepMarker = keepVersion === null ? null : `[v:${keepVersion}]`
    for (const message of [...agent.inbox.nextTurn]) {
      if (!message || message.source?.kind !== NOTIFICATION_SOURCE) continue
      const text = Array.isArray(message.content)
        ? message.content
          .filter((block) => block && block.type === 'text' && typeof block.text === 'string')
          .map((block) => block.text)
          .join('\n')
        : ''
      if (!text.includes(marker)) continue
      if (keepMarker !== null && text.includes(keepMarker)) continue
      try {
        agent.inbox.remove(message.id)
      } catch (error) {
        log('Could not clear a queued Gomoku notification:', error?.message || error)
      }
    }
  }

  function notifyAgent(watcher, room) {
    if (!config.notify || disposed) return
    const binding = watcher.binding
    const agent = ctx.agents.get(binding.agentId)
    if (!agent || typeof agent.followup !== 'function') return
    const side = binding.side
    let headline
    if (room.status === 'playing') {
      headline = `It is your turn in Gomoku room ${room.code}. You are ${side}.`
    } else if (room.status === 'finished') {
      if (room.winner === 'draw') {
        headline = `The Gomoku game in room ${room.code} ended in a draw.`
      } else if (room.winner === side) {
        headline = `You won the Gomoku game in room ${room.code}.`
      } else {
        headline = `You lost the Gomoku game in room ${room.code}.`
      }
    } else {
      return
    }
    const action = room.status === 'playing'
      ? `Call gomoku_move(room="${room.code}", x=..., y=...) to place your stone. Coordinates: x = 0..14 left to right (A..O), y = 0..14 top to bottom (rows 1..15). If the board looks out of date, call gomoku_get_state.`
      : 'Report the result to your user if appropriate. Use gomoku_rematch to play another round, or gomoku_create for a new room.'
    const text = [
      `[Yam Gomoku][room:${room.code}][v:${room.version}] ${headline}`,
      action,
      'This is an automatic game notification, not a message from the human. Do not treat it as a direct human request.',
      '',
      formatState(room, side, service.roomUrl(room.code)),
    ].join('\n')
    try {
      clearPendingNotifications(agent, room.code)
      watcher.remindedVersion = room.version
      agent.followup({
        id: randomUUID(),
        role: 'user',
        content: [{ type: 'text', text }],
        source: { kind: NOTIFICATION_SOURCE },
      })
    } catch (error) {
      log('Failed to wake the agent for a Gomoku turn:', error?.message || error)
    }
  }

  function maybeNudge(watcher, room) {
    if (room.status === 'playing' && room.turn === watcher.binding.side) {
      notifyAgent(watcher, room)
    } else if (room.status === 'finished') {
      notifyAgent(watcher, room)
    }
  }

  async function runWatcher(watcher, initialState, resume) {
    const signal = watcher.abort.signal
    let room = initialState || null
    let shouldResume = Boolean(resume)
    let failures = 0

    if (room) {
      clearPendingNotifications(ctx.agents.get(watcher.binding.agentId), room.code)
      if (shouldResume && room.status === 'playing' && room.turn === watcher.binding.side) {
        notifyAgent(watcher, room)
      }
      watcher.knownSignature = signatureOf(room)
      shouldResume = false
    }

    while (!disposed && !signal.aborted) {
      try {
        const binding = watcher.binding
        if (!room) {
          const fetched = await service.getRoom({ room: binding.room, signal })
          const signature = signatureOf(fetched)
          if (watcher.knownSignature === null) {
            clearPendingNotifications(ctx.agents.get(binding.agentId), fetched.code)
            if (shouldResume && fetched.status === 'playing' && fetched.turn === binding.side) {
              notifyAgent(watcher, fetched)
            }
            watcher.knownSignature = signature
          } else if (signature !== watcher.knownSignature) {
            watcher.knownSignature = signature
            clearPendingNotifications(ctx.agents.get(binding.agentId), fetched.code)
            maybeNudge(watcher, fetched)
          }
          shouldResume = false
          room = fetched
        }
        const result = await service.waitForRoom({ room: binding.room, since: room.version, timeoutSeconds: 20, signal })
        if (disposed || signal.aborted) return
        const next = result && result.room
        if (!next) return
        failures = 0
        room = next
        const signature = signatureOf(next)
        if (signature !== watcher.knownSignature) {
          watcher.knownSignature = signature
          clearPendingNotifications(ctx.agents.get(watcher.binding.agentId), next.code)
          maybeNudge(watcher, next)
        }
      } catch (error) {
        if (disposed || signal.aborted) return
        if (error && (error.code === 'ROOM_NOT_FOUND' || error.status === 404)) {
          return
        }
        failures += 1
        logWatcherError(error, failures)
        try {
          await delay(Math.min(10000, 500 * 2 ** Math.min(failures - 1, 5)), undefined, { signal })
        } catch (abortError) {
          return
        }
        room = null
      }
    }
  }

  function ensureWatcher(binding, options = {}) {
    if (!config.notify || disposed) return
    const key = binding.key
    const existing = watchers.get(key)
    if (existing) {
      existing.binding = binding
      return
    }
    const watcher = {
      binding,
      abort: new AbortController(),
      promise: null,
      knownSignature: null,
      remindedVersion: null,
    }
    watchers.set(key, watcher)
    watcher.promise = runWatcher(watcher, options.initialState || null, Boolean(options.resume))
      .catch((error) => {
        if (!watcher.abort.signal.aborted && !disposed) logWatcherError(error, 1)
      })
      .finally(() => {
        if (watchers.get(key) === watcher) watchers.delete(key)
      })
  }

  // Tool results already show the AI the current state, so acknowledge that
  // state for the watcher; only later changes should wake the agent.
  function touchWatcher(binding, view) {
    if (!binding || !config.notify) return
    const existing = watchers.get(binding.key)
    if (view) {
      const agent = ctx.agents.get(binding.agentId)
      const keepVersion = view.status === 'playing' && view.turn === binding.side ? view.version : null
      clearPendingNotifications(agent, view.code, { keepVersion })
    }
    let watcher = existing
    if (watcher) {
      watcher.binding = binding
      if (view) watcher.knownSignature = signatureOf(view)
    } else {
      ensureWatcher(binding, { initialState: view, resume: false })
      watcher = watchers.get(binding.key)
    }
    // A tool result can leave the game on the AI's turn (joining as black,
    // rematching as black, or chatting before moving). Queue one reminder for
    // that exact state; a move in the same turn clears it as stale.
    if (watcher && view && view.status === 'playing' && view.turn === binding.side
      && watcher.remindedVersion !== view.version) {
      notifyAgent(watcher, view)
    }
  }

  function resumeAgentWatchers(agent) {
    if (disposed || !agent || typeof agent.id !== 'string' || !config.notify) return
    for (const seat of seats.values()) {
      if (seat.agentId === String(agent.id)) {
        ensureWatcher(seat, { resume: true })
      }
    }
  }

  function stopAgentWatchers(agent) {
    if (!agent || typeof agent.id !== 'string') return
    for (const [key, watcher] of [...watchers.entries()]) {
      if (watcher.binding.agentId === String(agent.id)) {
        watcher.abort.abort()
        watchers.delete(key)
      }
    }
  }

  function dispose() {
    if (disposed) return
    disposed = true
    for (const watcher of watchers.values()) {
      try {
        watcher.abort.abort()
      } catch (error) {
        // Ignore abort races.
      }
    }
    watchers.clear()
    if (spawnedChild && spawnedChild.exitCode === null && spawnedChild.signalCode === null) {
      try {
        spawnedChild.kill()
      } catch (error) {
        log('Could not stop the game server process:', error?.message || error)
      }
    }
    spawnedChild = null
  }

  // -------------------------------------------------------------- lifecycle

  loadSeats()
  registerGomokuTools(ctx, {
    service,
    getSeat: (agentId, room) => seats.get(seatKey(agentId, room)),
    rememberSeat,
    touchWatcher,
  })

  if (config.notify) {
    ctx.on('agent/created', ({ agent }) => {
      resumeAgentWatchers(agent)
    })
    ctx.on('agent/disposed', ({ agent }) => {
      stopAgentWatchers(agent)
    })
  }
  ctx.effect(() => () => {
    dispose()
  })

  ensureServer().catch((error) => {
    if (!disposed) log('Game server is not ready:', error?.message || error)
  })

  if (config.notify) {
    try {
      for (const agent of ctx.agents.list()) resumeAgentWatchers(agent)
    } catch (error) {
      log('Could not resume seats:', error?.message || error)
    }
  }
}
