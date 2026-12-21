import test from 'node:test'
import assert from 'node:assert/strict'
import { clearPendingNotifications } from '../index.js'

test('queued Adventure notifications are cleared without touching other inbox items', () => {
  const removed = []
  const agent = {
    inbox: {
      nextTurn: [
        { id: 'adventure-1', source: { kind: 'yam-adventure' } },
        { id: 'human-1', source: { kind: 'human' } },
        { id: 'adventure-2', source: { kind: 'yam-adventure' } },
      ],
      remove(id) {
        removed.push(id)
      },
    },
  }
  clearPendingNotifications(agent)
  assert.deepEqual(removed, ['adventure-1', 'adventure-2'])
  assert.equal(agent.inbox.nextTurn.length, 3)
  assert.doesNotThrow(() => clearPendingNotifications(null))
  assert.doesNotThrow(() => clearPendingNotifications({ inbox: {} }))
})
