import { classifyNeighborhoodEvent } from './adventure-events.js'

export const POLICY_VERSION = 2
export const DEFAULT_WAKE_AT = 2
export const MAX_COOLDOWN_MS = 60_000
export const EVENT_TYPES = Object.freeze([
  'actor_entered',
  'actor_left',
  'actor_moved',
  'terrain_changed',
])
export const LEVEL_NAMES = Object.freeze({
  0: 'silent',
  1: 'low',
  2: 'normal',
  3: 'high',
})

const DEFAULT_RULES = Object.freeze({
  actor_entered: Object.freeze({ level: 2, action: null, cooldownMs: 0 }),
  actor_left: Object.freeze({ level: 3, action: null, cooldownMs: 0 }),
  actor_moved: Object.freeze({ level: 1, action: null, cooldownMs: 0 }),
  terrain_changed: Object.freeze({ level: 2, action: null, cooldownMs: 0 }),
})

export const DEFAULT_EVENT_POLICY = Object.freeze({
  version: POLICY_VERSION,
  wakeAt: DEFAULT_WAKE_AT,
  events: DEFAULT_RULES,
})

function cloneRule(rule) {
  return {
    level: rule.level,
    action: rule.action && typeof rule.action === 'object'
      ? { ...rule.action }
      : rule.action,
    cooldownMs: rule.cooldownMs,
  }
}

export function defaultPolicy() {
  const events = {}
  for (const type of EVENT_TYPES) events[type] = cloneRule(DEFAULT_RULES[type])
  return { version: POLICY_VERSION, wakeAt: DEFAULT_WAKE_AT, events }
}

function requireObject(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} must be an object.`)
  }
  return value
}

function normalizeLevel(value, label) {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${label} must be an integer from 0 to 3.`)
  }
  if (value < 0 || value > 3) {
    throw new Error(`${label} must be between 0 and 3.`)
  }
  return value
}

function normalizeCooldown(value, label = 'cooldownMs') {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${label} must be an integer.`)
  }
  if (value < 0 || value > MAX_COOLDOWN_MS) {
    throw new Error(`${label} must be between 0 and ${MAX_COOLDOWN_MS}.`)
  }
  return value
}

export function normalizeText(value) {
  if (typeof value !== 'string') throw new Error('say text must be a string.')
  const text = value.trim()
  if (text === '') throw new Error('say text must not be empty.')
  if ([...text].length > 160) throw new Error('say text must be at most 160 characters.')
  if (/[\u0000-\u001f\u007f]/.test(text)) throw new Error('say text must not contain control characters.')
  return text
}

export function normalizeAction(value) {
  if (value === null || value === 'default') return null
  if (value === 'notify' || value === 'ignore') return value
  if (typeof value === 'string') {
    throw new Error(`action must be default, notify, ignore, or an object; received "${value}".`)
  }
  const action = requireObject(value, 'action')
  if (action.type === 'say') {
    return { type: 'say', text: normalizeText(action.text) }
  }
  if (action.type === 'follow') {
    return { type: 'follow' }
  }
  throw new Error(`unsupported action type "${String(action.type)}".`)
}

function normalizeRule(type, value) {
  const input = requireObject(value, `rule ${type}`)
  const defaults = DEFAULT_RULES[type]
  return {
    level: input.level === undefined ? defaults.level : normalizeLevel(input.level, `${type}.level`),
    action: input.action === undefined ? null : normalizeAction(input.action),
    cooldownMs: input.cooldownMs === undefined
      ? 0
      : normalizeCooldown(input.cooldownMs, `${type}.cooldownMs`),
  }
}

export function normalizePolicy(value) {
  const input = requireObject(value, 'event policy')
  if (input.version !== undefined && input.version !== POLICY_VERSION) {
    throw new Error(`unsupported event policy version ${String(input.version)}.`)
  }
  const wakeAt = input.wakeAt === undefined ? DEFAULT_WAKE_AT : normalizeLevel(input.wakeAt, 'wakeAt')
  const rawEvents = input.events === undefined ? {} : requireObject(input.events, 'events')
  for (const key of Object.keys(rawEvents)) {
    if (!EVENT_TYPES.includes(key)) throw new Error(`unknown event type "${key}".`)
  }
  const events = {}
  for (const type of EVENT_TYPES) {
    events[type] = rawEvents[type] === undefined ? cloneRule(DEFAULT_RULES[type]) : normalizeRule(type, rawEvents[type])
  }
  return { version: POLICY_VERSION, wakeAt, events }
}

/**
 * Apply the compact tool-patch form. `rules` entries are partial updates; an
 * omitted field keeps the current rule, and action "default" removes a fixed
 * handler.
 */
export function applyPolicyPatch(current, patch) {
  const input = requireObject(patch, 'policy patch')
  const allowed = new Set(['wakeAt', 'rules', 'reset'])
  for (const key of Object.keys(input)) {
    if (!allowed.has(key)) throw new Error(`unknown policy field "${key}".`)
  }
  const next = input.reset === true ? defaultPolicy() : normalizePolicy(current)

  if (input.wakeAt !== undefined) {
    next.wakeAt = normalizeLevel(input.wakeAt, 'wakeAt')
  }
  if (input.rules !== undefined) {
    const rules = requireObject(input.rules, 'rules')
    for (const [type, rawPatch] of Object.entries(rules)) {
      if (!EVENT_TYPES.includes(type)) throw new Error(`unknown event type "${type}".`)
      const rulePatch = requireObject(rawPatch, `rule ${type}`)
      const allowedRuleKeys = new Set(['level', 'action', 'text', 'cooldownMs'])
      for (const key of Object.keys(rulePatch)) {
        if (!allowedRuleKeys.has(key)) throw new Error(`unknown field "${key}" in rule ${type}.`)
      }
      const rule = cloneRule(next.events[type])
      if (rulePatch.level !== undefined) rule.level = normalizeLevel(rulePatch.level, `${type}.level`)
      if (rulePatch.cooldownMs !== undefined) {
        rule.cooldownMs = normalizeCooldown(rulePatch.cooldownMs, `${type}.cooldownMs`)
      }
      const hasAction = Object.hasOwn(rulePatch, 'action')
      const hasText = Object.hasOwn(rulePatch, 'text')
      if (hasAction) {
        const action = rulePatch.action
        if (action === 'default') {
          if (hasText) throw new Error(`${type}.text requires action "say".`)
          rule.action = null
        } else if (action === 'notify' || action === 'ignore') {
          if (hasText) throw new Error(`${type}.text requires action "say".`)
          rule.action = action
        } else if (action === 'say') {
          const text = hasText ? rulePatch.text : (rule.action?.type === 'say' ? rule.action.text : undefined)
          rule.action = { type: 'say', text: normalizeText(text) }
        } else if (action === 'follow') {
          if (hasText) throw new Error(`${type}.text requires action "say".`)
          rule.action = { type: 'follow' }
        } else {
          throw new Error(`${type}.action must be default, notify, ignore, say, or follow.`)
        }
      } else if (hasText) {
        if (rule.action?.type !== 'say') throw new Error(`${type}.text requires action "say".`)
        rule.action = { type: 'say', text: normalizeText(rulePatch.text) }
      }
      next.events[type] = normalizeRule(type, rule)
    }
  }
  return normalizePolicy(next)
}

export function resolveRule(policy, type) {
  const rule = policy?.events?.[type]
  if (!rule) throw new Error(`no policy rule for event type "${type}".`)
  return rule
}

function ruleMode(rule, wakeAt) {
  if (rule.action === 'notify') return 'notify'
  if (rule.action === 'ignore') return 'ignore'
  if (rule.action && typeof rule.action === 'object') return rule.action.type
  return rule.level >= wakeAt ? 'notify' : 'ignore'
}

/**
 * Turn one watcher delta into the actions the plugin should execute. This is
 * the decision boundary that keeps routine events from waking the model.
 */
export function planEventHandling(policy, components) {
  return components.map((component) => {
    const rule = resolveRule(policy, component.type)
    return {
      ...component,
      level: rule.level,
      action: rule.action,
      mode: ruleMode(rule, policy.wakeAt),
      cooldownMs: rule.cooldownMs,
    }
  })
}

export function planNeighborhoodEvent(policy, event) {
  return planEventHandling(policy, classifyNeighborhoodEvent(event))
}

export function describeAction(action) {
  if (action === null || action === undefined) return 'default'
  if (typeof action === 'string') return action
  if (action.type === 'say') return `say "${action.text}"`
  if (action.type === 'follow') return 'follow'
  return String(action.type)
}

export function describePolicy(policy) {
  const lines = [
    `wakeAt=${policy.wakeAt} (0=silent, 1=low, 2=normal, 3=high)`,
  ]
  for (const type of EVENT_TYPES) {
    const rule = policy.events[type]
    const cooldown = rule.cooldownMs > 0 ? `, cooldownMs=${rule.cooldownMs}` : ''
    lines.push(`${type}: level=${rule.level}, action=${describeAction(rule.action)}${cooldown}`)
  }
  return lines.join('\n')
}

export function summarizePolicy(policy) {
  const parts = EVENT_TYPES.map((type) => {
    const rule = policy.events[type]
    return `${type} L${rule.level} ${describeAction(rule.action)}`
  })
  return `wakeAt=${policy.wakeAt}; ${parts.join('; ')}`
}
