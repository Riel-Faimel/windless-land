import { classifyNeighborhoodEvent } from './adventure-events.js'

export const POLICY_VERSION = 4
export const LEGACY_POLICY_VERSION = 2
export const PREVIOUS_POLICY_VERSION = 3
export const DEFAULT_WAKE_AT = 2
export const MAX_COOLDOWN_MS = 300_000
// One slot is reserved for the built-in human-dialogue rule appended by the
// v2/v3 migrations, so an old policy that already had the previous maximum of
// 32 custom rules can still receive it without losing a rule.
export const MAX_ATTENTION_RULES = 33
export const MAX_SCRIPT_ACTIONS = 4
export const DEFAULT_HUMAN_DIALOGUE_RULE_ID = 'default-human-dialogue'
export const DEFAULT_RETENTION_MAX_EVENTS = 500
export const MIN_RETENTION_MAX_EVENTS = 50
export const MAX_RETENTION_MAX_EVENTS = 5000
export const EVENT_TYPES = Object.freeze([
  'actor_entered',
  'actor_left',
  'actor_moved',
  'terrain_changed',
  'actor_said',
])
export const LEVEL_NAMES = Object.freeze({
  0: 'silent',
  1: 'low',
  2: 'normal',
  3: 'high',
  4: 'special',
})
export const TERRAIN_CHANGE_MODES = Object.freeze(['appearance', 'walkability'])

const DEFAULT_RULES = Object.freeze({
  actor_entered: Object.freeze({ level: 2, action: null, cooldownMs: 0 }),
  actor_left: Object.freeze({ level: 3, action: null, cooldownMs: 0 }),
  actor_moved: Object.freeze({ level: 1, action: null, cooldownMs: 0 }),
  // Legacy fallback for dialogue: other AI speakers stay low/log-only. The
  // built-in attention rule below promotes nearby HUMAN dialogue to L2 notify.
  actor_said: Object.freeze({ level: 1, action: null, cooldownMs: 0 }),
  terrain_changed: Object.freeze({ level: 1, action: null, cooldownMs: 0 }),
})

// Version 2 shipped terrain_changed at L2. The migration only lowers a rule
// that is still exactly that untouched default; customized rules are kept.
const LEGACY_DEFAULT_RULES = Object.freeze({
  ...DEFAULT_RULES,
  terrain_changed: Object.freeze({ level: 2, action: null, cooldownMs: 0 }),
})

// Built-in default/migrated rule: a nearby human's dialogue wakes the AI at
// L2/normal. It is appended after any existing user attentionRules so custom
// rules keep their priority; without a match, other AI dialogue falls back to
// the legacy actor_said L1 (logged, not notified).
export const DEFAULT_HUMAN_DIALOGUE_RULE = Object.freeze({
  id: DEFAULT_HUMAN_DIALOGUE_RULE_ID,
  when: Object.freeze({
    types: Object.freeze(['actor_said']),
    actorKinds: Object.freeze(['human']),
  }),
  level: 2,
  script: Object.freeze([]),
  cooldownMs: 0,
})

export const DEFAULT_EVENT_POLICY = Object.freeze({
  version: POLICY_VERSION,
  wakeAt: DEFAULT_WAKE_AT,
  events: DEFAULT_RULES,
  attentionRules: Object.freeze([DEFAULT_HUMAN_DIALOGUE_RULE]),
  retentionMaxEvents: DEFAULT_RETENTION_MAX_EVENTS,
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

function cloneAttentionRule(rule) {
  const copy = {
    when: cloneWhen(rule.when),
    level: rule.level,
    script: rule.script.map((action) => ({ ...action })),
    cooldownMs: rule.cooldownMs,
  }
  if (rule.id !== undefined) copy.id = rule.id
  return copy
}

function cloneWhen(when) {
  const copy = {}
  for (const [key, value] of Object.entries(when || {})) {
    copy[key] = Array.isArray(value) ? [...value] : value
  }
  return copy
}

export function defaultPolicy() {
  const events = {}
  for (const type of EVENT_TYPES) events[type] = cloneRule(DEFAULT_RULES[type])
  return {
    version: POLICY_VERSION,
    wakeAt: DEFAULT_WAKE_AT,
    events,
    attentionRules: [cloneAttentionRule(DEFAULT_HUMAN_DIALOGUE_RULE)],
    retentionMaxEvents: DEFAULT_RETENTION_MAX_EVENTS,
  }
}

function requireObject(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} must be an object.`)
  }
  return value
}

function normalizeLevelValue(value, label, max) {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${label} must be an integer from 0 to ${max}.`)
  }
  if (value < 0 || value > max) {
    throw new Error(`${label} must be between 0 and ${max}.`)
  }
  return value
}

function normalizeLegacyLevel(value, label) {
  return normalizeLevelValue(value, label, 3)
}

function normalizeAttentionLevel(value, label) {
  return normalizeLevelValue(value, label, 4)
}

function normalizeWakeAt(value) {
  return normalizeLevelValue(value, 'wakeAt', 3)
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

function normalizeRetentionMaxEvents(value, label = 'retentionMaxEvents') {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error(`${label} must be an integer.`)
  }
  if (value < MIN_RETENTION_MAX_EVENTS || value > MAX_RETENTION_MAX_EVENTS) {
    throw new Error(
      `${label} must be between ${MIN_RETENTION_MAX_EVENTS} and ${MAX_RETENTION_MAX_EVENTS}.`,
    )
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

function normalizeRule(type, value, defaults = DEFAULT_RULES) {
  const input = requireObject(value, `rule ${type}`)
  const fallback = defaults[type]
  return {
    level: input.level === undefined ? fallback.level : normalizeLegacyLevel(input.level, `${type}.level`),
    action: input.action === undefined ? null : normalizeAction(input.action),
    cooldownMs: input.cooldownMs === undefined
      ? 0
      : normalizeCooldown(input.cooldownMs, `${type}.cooldownMs`),
  }
}

function normalizeStringArray(value, label, { allowed = null, maxItems = 32, maxLength = 128 } = {}) {
  if (!Array.isArray(value)) throw new Error(`${label} must be an array of strings.`)
  if (value.length === 0) throw new Error(`${label} must not be empty when provided.`)
  if (value.length > maxItems) throw new Error(`${label} must have at most ${maxItems} items.`)
  const out = []
  for (const raw of value) {
    if (typeof raw !== 'string' || raw.trim() === '') {
      throw new Error(`${label} must contain non-empty strings.`)
    }
    const clean = raw.trim()
    if (clean.length > maxLength) {
      throw new Error(`${label} entries must be at most ${maxLength} characters.`)
    }
    if (allowed && !allowed.includes(clean)) {
      throw new Error(`${label} contains unknown value "${clean}".`)
    }
    out.push(clean)
  }
  return out
}

function normalizeWhen(value, label = 'when') {
  const input = requireObject(value, label)
  const allowed = new Set(['types', 'actorIds', 'actorKinds', 'terrainChange'])
  for (const key of Object.keys(input)) {
    if (!allowed.has(key)) throw new Error(`unknown when field "${key}" in ${label}.`)
  }
  const when = {}
  if (input.types !== undefined) {
    when.types = normalizeStringArray(input.types, `${label}.types`, {
      allowed: EVENT_TYPES,
      maxItems: EVENT_TYPES.length,
    })
  }
  if (input.actorIds !== undefined) {
    when.actorIds = normalizeStringArray(input.actorIds, `${label}.actorIds`, {
      maxItems: 32,
      maxLength: 128,
    })
  }
  if (input.actorKinds !== undefined) {
    when.actorKinds = normalizeStringArray(input.actorKinds, `${label}.actorKinds`, {
      maxItems: 16,
      maxLength: 64,
    })
  }
  if (input.terrainChange !== undefined) {
    if (!TERRAIN_CHANGE_MODES.includes(input.terrainChange)) {
      throw new Error(
        `${label}.terrainChange must be one of ${TERRAIN_CHANGE_MODES.join(', ')}.`,
      )
    }
    when.terrainChange = input.terrainChange
  }
  return when
}

function normalizeScriptAction(value, label) {
  if (typeof value === 'string') {
    if (value === 'ignore' || value === 'follow' || value === 'interact') {
      return { type: value }
    }
    throw new Error(`${label} must be one of "ignore", "follow", "interact" or a say action object.`)
  }
  const input = requireObject(value, label)
  const type = input.type ?? input.action
  for (const key of Object.keys(input)) {
    if (!['type', 'action', 'text'].includes(key)) {
      throw new Error(`unknown field "${key}" in ${label}.`)
    }
  }
  if (type === 'say') {
    return { type: 'say', text: normalizeText(input.text) }
  }
  if (type === 'ignore' || type === 'follow' || type === 'interact') {
    if (input.text !== undefined) throw new Error(`${label}.text is only valid for say.`)
    return { type }
  }
  throw new Error(`${label} has unsupported action type "${String(type)}".`)
}

function normalizeScript(value, label) {
  if (!Array.isArray(value)) throw new Error(`${label} must be an array.`)
  if (value.length > MAX_SCRIPT_ACTIONS) {
    throw new Error(`${label} must contain at most ${MAX_SCRIPT_ACTIONS} actions.`)
  }
  return value.map((action, index) => normalizeScriptAction(action, `${label}[${index}]`))
}

function normalizeAttentionRuleId(value, label) {
  if (value === undefined || value === null) return undefined
  if (typeof value !== 'string') throw new Error(`${label} must be a string.`)
  const clean = value.trim()
  if (clean === '') throw new Error(`${label} must not be empty.`)
  if ([...clean].length > 64) throw new Error(`${label} must be at most 64 characters.`)
  if (/[\u0000-\u001f\u007f]/.test(clean)) {
    throw new Error(`${label} must not contain control characters.`)
  }
  return clean
}

export function normalizeAttentionRule(value, index = 0) {
  const label = `attentionRules[${index}]`
  const input = requireObject(value, label)
  const allowed = new Set(['id', 'when', 'level', 'script', 'cooldownMs'])
  for (const key of Object.keys(input)) {
    if (!allowed.has(key)) throw new Error(`unknown field "${key}" in ${label}.`)
  }
  if (input.when === undefined) throw new Error(`${label}.when is required.`)
  if (input.level === undefined) throw new Error(`${label}.level is required.`)
  const rule = {
    when: normalizeWhen(input.when, `${label}.when`),
    level: normalizeAttentionLevel(input.level, `${label}.level`),
    script: input.script === undefined ? [] : normalizeScript(input.script, `${label}.script`),
    cooldownMs: input.cooldownMs === undefined
      ? 0
      : normalizeCooldown(input.cooldownMs, `${label}.cooldownMs`),
  }
  const id = normalizeAttentionRuleId(input.id, `${label}.id`)
  if (id !== undefined) rule.id = id
  return rule
}

export function normalizeAttentionRules(value) {
  if (!Array.isArray(value)) throw new Error('attentionRules must be an array.')
  if (value.length > MAX_ATTENTION_RULES) {
    throw new Error(`attentionRules must contain at most ${MAX_ATTENTION_RULES} rules.`)
  }
  return value.map((rule, index) => normalizeAttentionRule(rule, index))
}

export function normalizePolicy(value) {
  const input = requireObject(value, 'event policy')
  const rawVersion = input.version
  if (rawVersion !== undefined
    && rawVersion !== POLICY_VERSION
    && rawVersion !== PREVIOUS_POLICY_VERSION
    && rawVersion !== LEGACY_POLICY_VERSION) {
    throw new Error(`unsupported event policy version ${String(rawVersion)}.`)
  }
  const legacy = rawVersion === undefined || rawVersion === LEGACY_POLICY_VERSION
  // v3 added attentionRules but predates actor_said. Both older policy shapes
  // receive the built-in human-dialogue rule (appended after existing custom
  // rules) when they are normalized/migrated.
  const needsDialogueMigration = rawVersion === undefined
    || rawVersion === LEGACY_POLICY_VERSION
    || rawVersion === PREVIOUS_POLICY_VERSION
  const wakeAt = input.wakeAt === undefined ? DEFAULT_WAKE_AT : normalizeWakeAt(input.wakeAt)
  const rawEvents = input.events === undefined ? {} : requireObject(input.events, 'events')
  for (const key of Object.keys(rawEvents)) {
    if (!EVENT_TYPES.includes(key)) throw new Error(`unknown event type "${key}".`)
  }
  const legacyDefaults = legacy ? LEGACY_DEFAULT_RULES : DEFAULT_RULES
  const events = {}
  for (const type of EVENT_TYPES) {
    events[type] = rawEvents[type] === undefined
      ? cloneRule(legacyDefaults[type])
      : normalizeRule(type, rawEvents[type], legacyDefaults)
  }
  if (legacy) {
    const terrain = events.terrain_changed
    if (terrain.level === 2 && terrain.action === null && terrain.cooldownMs === 0) {
      terrain.level = 1
    }
  }
  const attentionRules = input.attentionRules === undefined
    ? []
    : normalizeAttentionRules(input.attentionRules).map((rule) => cloneAttentionRule(rule))
  // Older versions always get the dialogue rule appended. A current (v4)
  // policy with an omitted attentionRules field means "use defaults"; an
  // explicit [] is an intentional clear and stays empty.
  if ((needsDialogueMigration || input.attentionRules === undefined)
    && !attentionRules.some((rule) => rule.id === DEFAULT_HUMAN_DIALOGUE_RULE_ID)) {
    attentionRules.push(cloneAttentionRule(DEFAULT_HUMAN_DIALOGUE_RULE))
  }
  if (attentionRules.length > MAX_ATTENTION_RULES) {
    throw new Error(`attentionRules must contain at most ${MAX_ATTENTION_RULES} rules.`)
  }
  const retentionMaxEvents = input.retentionMaxEvents === undefined
    ? DEFAULT_RETENTION_MAX_EVENTS
    : normalizeRetentionMaxEvents(input.retentionMaxEvents)
  return {
    version: POLICY_VERSION,
    wakeAt,
    events,
    attentionRules,
    retentionMaxEvents,
  }
}

/**
 * Apply the compact tool-patch form. `rules` entries are partial updates; an
 * omitted field keeps the current rule, and action "default" removes a fixed
 * handler. `attentionRules` is a whole-list replacement ([] clears custom
 * rules); `retentionMaxEvents` changes the per-binding event-log retention.
 */
export function applyPolicyPatch(current, patch) {
  const input = requireObject(patch, 'policy patch')
  const allowed = new Set(['wakeAt', 'rules', 'reset', 'attentionRules', 'retentionMaxEvents'])
  for (const key of Object.keys(input)) {
    if (!allowed.has(key)) throw new Error(`unknown policy field "${key}".`)
  }
  const next = input.reset === true ? defaultPolicy() : normalizePolicy(current)

  if (input.wakeAt !== undefined) {
    next.wakeAt = normalizeWakeAt(input.wakeAt)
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
      if (rulePatch.level !== undefined) rule.level = normalizeLegacyLevel(rulePatch.level, `${type}.level`)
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
  if (input.attentionRules !== undefined) {
    next.attentionRules = normalizeAttentionRules(input.attentionRules)
  }
  if (input.retentionMaxEvents !== undefined) {
    next.retentionMaxEvents = normalizeRetentionMaxEvents(input.retentionMaxEvents)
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

function terrainChangeMatches(mode, component) {
  if (component?.type !== 'terrain_changed') return false
  const changes = Array.isArray(component.terrainChanges) ? component.terrainChanges : []
  if (changes.length === 0) return false
  const walkabilityChanged = changes.some((change) => (
    Boolean(change?.from?.walkable) !== Boolean(change?.to?.walkable)
  ))
  return mode === 'walkability' ? walkabilityChanged : !walkabilityChanged
}

export function attentionRuleMatches(rule, component) {
  const when = rule?.when || {}
  if (when.types !== undefined && !when.types.includes(component?.type)) return false
  if (when.actorIds !== undefined && !when.actorIds.includes(component?.actorId ?? component?.actor?.actorId)) return false
  if (when.actorKinds !== undefined) {
    const actorKind = component?.actor?.kind ?? component?.kind
    if (!when.actorKinds.includes(actorKind)) return false
  }
  if (when.terrainChange !== undefined
    && !terrainChangeMatches(when.terrainChange, component)) return false
  return true
}

export function matchAttentionRule(policy, component) {
  const rules = Array.isArray(policy?.attentionRules) ? policy.attentionRules : []
  for (let index = 0; index < rules.length; index += 1) {
    if (attentionRuleMatches(rules[index], component)) return { rule: rules[index], index }
  }
  return null
}

/**
 * Turn one watcher delta into attention plans. A matching attentionRule wins;
 * otherwise the old per-type rule remains the fallback.
 *
 * Attention rules only choose between notifying and running a declarative
 * script: level >= wakeAt (or special level 4) notifies and never runs the
 * script; a lower level runs the script and never notifies.
 */
export function planEventHandling(policy, components) {
  return components.map((component) => {
    const matched = matchAttentionRule(policy, component)
    if (matched) {
      const rule = matched.rule
      const script = Array.isArray(rule.script) ? rule.script : []
      const mode = rule.level === 4 || rule.level >= policy.wakeAt
        ? 'notify'
        : (script.length > 0 ? 'script' : 'ignore')
      return {
        ...component,
        level: rule.level,
        action: null,
        mode,
        cooldownMs: rule.cooldownMs,
        source: 'attention',
        ruleId: rule.id ?? null,
        ruleIndex: matched.index,
        script,
        cooldownKey: `attention:${matched.index}:${rule.id ?? ''}`,
      }
    }
    const rule = resolveRule(policy, component.type)
    return {
      ...component,
      level: rule.level,
      action: rule.action,
      mode: ruleMode(rule, policy.wakeAt),
      cooldownMs: rule.cooldownMs,
      source: 'legacy',
      ruleId: null,
      ruleIndex: null,
      script: null,
      cooldownKey: component.type,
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

function describeScriptAction(action) {
  if (action.type === 'say') return `say "${action.text}"`
  return action.type
}

export function describeAttentionRule(rule, index = 0) {
  const parts = []
  const when = rule.when || {}
  if (when.types !== undefined) parts.push(`types=${when.types.join('|')}`)
  if (when.actorIds !== undefined) parts.push(`actorIds=${when.actorIds.join('|')}`)
  if (when.actorKinds !== undefined) parts.push(`actorKinds=${when.actorKinds.join('|')}`)
  if (when.terrainChange !== undefined) parts.push(`terrainChange=${when.terrainChange}`)
  const id = rule.id ? ` id=${rule.id}` : ''
  const cooldown = rule.cooldownMs > 0 ? `, cooldownMs=${rule.cooldownMs}` : ''
  const actions = Array.isArray(rule.script) ? rule.script : []
  const script = actions.length > 0
    ? `, script=[${actions.map(describeScriptAction).join(' -> ')}]`
    : ''
  return `attention[${index}]${id}: when ${parts.length > 0 ? parts.join(' & ') : 'any'} -> level=${rule.level}${script}${cooldown}`
}

export function describePolicy(policy) {
  const lines = [
    `wakeAt=${policy.wakeAt} (0=silent, 1=low, 2=normal, 3=high)`,
    'attention levels: 0=silent, 1=low, 2=normal, 3=high, 4=special',
    `retentionMaxEvents=${policy.retentionMaxEvents} (${MIN_RETENTION_MAX_EVENTS}-${MAX_RETENTION_MAX_EVENTS})`,
  ]
  for (const type of EVENT_TYPES) {
    const rule = policy.events[type]
    const cooldown = rule.cooldownMs > 0 ? `, cooldownMs=${rule.cooldownMs}` : ''
    lines.push(`${type}: level=${rule.level}, action=${describeAction(rule.action)}${cooldown}`)
  }
  const attentionRules = Array.isArray(policy.attentionRules) ? policy.attentionRules : []
  lines.push(`attentionRules (${attentionRules.length}; evaluated first, first match wins):`)
  if (attentionRules.length === 0) {
    lines.push('  (none; legacy per-type rules above are the fallback)')
  } else {
    attentionRules.forEach((rule, index) => lines.push(`  ${describeAttentionRule(rule, index)}`))
  }
  return lines.join('\n')
}

export function summarizePolicy(policy) {
  const parts = EVENT_TYPES.map((type) => {
    const rule = policy.events[type]
    return `${type} L${rule.level} ${describeAction(rule.action)}`
  })
  const rules = Array.isArray(policy.attentionRules) ? policy.attentionRules : []
  return `wakeAt=${policy.wakeAt}; ${parts.join('; ')}; attentionRules=${rules.length}; retentionMaxEvents=${policy.retentionMaxEvents}`
}

export { normalizeRetentionMaxEvents }
