import test from 'node:test'
import assert from 'node:assert/strict'
import {
  AdventureHeartbeat,
  DEFAULT_HEARTBEAT_INTERVAL_MS,
  MAX_HEARTBEAT_INTERVAL_MS,
} from '../lib/adventure-heartbeat.js'

function makeScheduler() {
  const timers = []
  return {
    timers,
    setTimer(fn, ms) {
      const handle = {
        fn, ms, cleared: false, started: false,
        unref() {},
      }
      timers.push(handle)
      return handle
    },
    clearTimer(handle) {
      handle.cleared = true
    },
    pending() {
      return timers.filter((timer) => !timer.cleared && !timer.started)
    },
    async runNext() {
      const timer = this.pending()[0]
      if (!timer) throw new Error('no pending heartbeat timer')
      timer.started = true
      timer.fn()
      await flush()
      return timer
    },
  }
}

async function flush() {
  for (let index = 0; index < 6; index += 1) {
    await new Promise((resolve) => setImmediate(resolve))
  }
}

test('heartbeat defaults are safely below the 30 second presence grace and start is idempotent', async () => {
  assert.ok(DEFAULT_HEARTBEAT_INTERVAL_MS <= 10_000)
  assert.ok(MAX_HEARTBEAT_INTERVAL_MS <= 10_000)
  const scheduler = makeScheduler()
  let calls = 0
  const heartbeat = new AdventureHeartbeat({
    heartbeat: async () => { calls += 1 },
    intervalMs: DEFAULT_HEARTBEAT_INTERVAL_MS,
    setTimer: scheduler.setTimer,
    clearTimer: scheduler.clearTimer,
  })
  heartbeat.start()
  heartbeat.start()
  heartbeat.start()
  assert.equal(heartbeat.running, true)
  assert.equal(scheduler.timers.length, 1, 'starting repeatedly does not accumulate timers')
  assert.ok(scheduler.timers[0].ms <= 10_000)
  await scheduler.runNext()
  assert.equal(calls, 1)
  assert.equal(scheduler.pending().length, 1, 'exactly one next timer is scheduled')
  heartbeat.stop()
  heartbeat.stop()
  assert.equal(heartbeat.running, false)
  assert.equal(scheduler.pending().length, 0)
  assert.equal(scheduler.timers.at(-1).cleared, true)
})

test('heartbeat never overlaps requests or accumulates timers', async () => {
  const scheduler = makeScheduler()
  let calls = 0
  let release
  let gate = new Promise((resolve) => { release = resolve })
  const heartbeat = new AdventureHeartbeat({
    heartbeat: async () => {
      calls += 1
      await gate
    },
    intervalMs: 50,
    setTimer: scheduler.setTimer,
    clearTimer: scheduler.clearTimer,
  })
  heartbeat.start()
  const first = scheduler.runNext()
  await first
  assert.equal(calls, 1)
  assert.equal(scheduler.pending().length, 0, 'no timer is created while a request is in flight')
  release()
  await flush()
  assert.equal(scheduler.pending().length, 1, 'the next timer is created only after the request settles')
  gate = new Promise((resolve) => { release = resolve })
  await scheduler.runNext()
  assert.equal(calls, 2)
  heartbeat.stop()
  release()
  await flush()
  assert.equal(scheduler.pending().length, 0)
})

test('stopping a heartbeat clears its timer and aborts the in-flight request', async () => {
  const scheduler = makeScheduler()
  let observedSignal = null
  let release
  const heartbeat = new AdventureHeartbeat({
    heartbeat: async (signal) => {
      observedSignal = signal
      await new Promise((resolve) => { release = resolve })
    },
    intervalMs: 50,
    setTimer: scheduler.setTimer,
    clearTimer: scheduler.clearTimer,
  })
  heartbeat.start()
  const running = scheduler.runNext()
  await running
  assert.ok(observedSignal)
  assert.equal(observedSignal.aborted, false)
  heartbeat.stop()
  assert.equal(observedSignal.aborted, true)
  release()
  await flush()
  assert.equal(scheduler.pending().length, 0, 'a stopped heartbeat does not schedule another beat')
})

test('heartbeat stops on a fatal auth error but keeps retrying transient network errors', async () => {
  const scheduler = makeScheduler()
  let calls = 0
  const fatal = []
  const heartbeat = new AdventureHeartbeat({
    heartbeat: async () => {
      calls += 1
      if (calls === 1) throw Object.assign(new Error('revoked'), { status: 401 })
      if (calls === 2) throw new Error('connection refused')
    },
    intervalMs: 50,
    onFatal: (error) => fatal.push(error),
    log: () => {},
    setTimer: scheduler.setTimer,
    clearTimer: scheduler.clearTimer,
  })
  heartbeat.start()
  await scheduler.runNext()
  assert.equal(calls, 1)
  assert.equal(heartbeat.running, false)
  assert.equal(fatal.length, 1)
  assert.equal(fatal[0].status, 401)
  assert.equal(scheduler.pending().length, 0)

  heartbeat.start()
  await scheduler.runNext()
  assert.equal(calls, 2, 'a network failure is retried')
  assert.equal(heartbeat.running, true)
  assert.equal(scheduler.pending().length, 1)
  heartbeat.stop()
})

test('heartbeat interval can follow the server grace and is capped at 10 seconds', async () => {
  const scheduler = makeScheduler()
  let interval = 4000
  const heartbeat = new AdventureHeartbeat({
    heartbeat: async () => {},
    intervalMs: 10_000,
    getIntervalMs: () => interval,
    setTimer: scheduler.setTimer,
    clearTimer: scheduler.clearTimer,
  })
  heartbeat.start()
  assert.equal(scheduler.timers[0].ms, 4000)
  interval = 3_000
  await scheduler.runNext()
  assert.equal(scheduler.pending()[0].ms, 3000)
  interval = 100_000
  await scheduler.runNext()
  assert.equal(scheduler.pending()[0].ms, 10_000)
  heartbeat.stop()
})

test('heartbeat validates its callbacks and interval', () => {
  assert.throws(() => new AdventureHeartbeat({}), /requires a heartbeat function/)
  assert.throws(
    () => new AdventureHeartbeat({ heartbeat: async () => {}, intervalMs: 0 }),
    /intervalMs must be a positive number/,
  )
})
