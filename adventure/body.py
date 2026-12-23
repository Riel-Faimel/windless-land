"""Per-actor body needs and the deterministic ``flu`` (流感) condition.

This module is server-side, Qt-free and HTTP-free.  It owns the complete
persisted body state for every actor.  Public snapshots (``view_snapshot`` and
``observation_snapshot``) expose *needs*, *conditions* and *symptoms* for the
center actor only:

    {"needs": {"hydration": 0..100, "nutrition": 0..100,
               "bodyTemperatureC": float, "energy": 0..100,
               "morale": 0..100},
     "conditions": [{"key": "flu", "name": "流感",
                     "phase": "incubating"|"symptomatic"|"recovering"}],
     "symptoms": [str]}

There are still exactly five visible needs.  Survival model v1.1 adds two
*hidden* server-side layers that are never part of ``needs``:

* two-layer hunger: ``nutrition`` is short-term satiety and decays in days;
  the hidden ``reserve`` (0..100, starts full) drains only once satiety is low
  and is the only hunger pool that can cause health strain once depleted;
* sleep: hidden ``sleepDebt`` (game hours, 0..24) plus a persistent
  ``sleeping`` flag and ``sleepElapsed`` (game hours slept in the current
  sleep, public through the World's top-level ``sleepElapsed``).  Awake time
  builds debt; sleeping clears it at ``sleep_quality * 1.0`` per game hour.
  High debt causes drowsiness and lowers the energy recovery rate/ceiling.
  ``sleeping`` lives in the body state (the World command is
  ``{"action": "sleep", "sleeping": bool}``).  Sleep runs for at least
  ``SLEEP_MIN_GAME_HOURS`` before it can be ended and restores energy at
  ``SLEEP_ENERGY_RECOVERY_PER_HOUR * sleep_quality`` per game hour (not via
  the awake health multiplier).

``energy`` remains the visible 精力 / short-term fatigue need, NOT a calorie
pool.  There is no attention value or attention penalty anywhere in this
model.  ``morale`` is still a need and is never used as hidden health damage.

The aggregate ``health`` (0..100) is deliberately **not** part of any public
payload.  It is derived as ``100 - strain`` where ``strain`` accumulates from
sustained need deficits and flu burden and slowly heals once the actor is
comfortable again.  Server rules read it through :class:`BodyStore` (or
``World.body_status``): low health raises per-step effort cost and lowers the
number of steps one move command can actually perform; at zero health the
actor is downed and ordinary commands are refused.  There is no respawn logic
and no wound/infection/poison model in this round.

Clock and persistence
----------------------
Rates are expressed per game day or per game hour; ``GAME_DAY_SECONDS``
(1440 s) is the game-day clock.  ``BodyState.anchor`` is the runtime wall-clock
mark of the previous advance.  It is intentionally **not persisted**: hiding
an actor pauses its body (the anchor is reset on both hide and show, so no
wall time is caught up), and loading a save starts every body with a fresh
anchor.

Compatibility (format 8 / API v6, unchanged)
--------------------------------------------
``to_payload`` always writes the v1.1/v1.2 fields (``reserve``, ``sleepDebt``,
``sleeping``, ``sleepElapsed`` on the body, ``febrile`` on the flu condition).
``from_payload`` still loads older format-8 bodies that lack them, using
defaults ``reserve=100``, ``sleepDebt=0``, ``sleeping=False``,
``sleepElapsed=0.0`` and ``febrile=True`` (old saves always modelled the
febrile flu).  Unknown/extra keys are still rejected strictly; only the newly
added keys are optional, and only because older format-8 payloads predate them.

The flu condition is deterministic for a given world seed, actor id and saved
``fluChecks`` counter.  :class:`BodyStore` accepts an ``rng_factory`` so tests
can inject their own ``random.Random`` if they need to.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------- constants

#: Length of one game day in wall-clock seconds.
GAME_DAY_SECONDS = 1440.0
#: Length of one game hour in wall-clock seconds (1440 / 24 = 60 s).
GAME_HOUR_SECONDS = GAME_DAY_SECONDS / 24.0

NEED_KEYS = ("hydration", "nutrition", "bodyTemperatureC", "energy", "morale")
HYDRATION_MAX = 100.0
NUTRITION_MAX = 100.0
ENERGY_MAX = 100.0
MORALE_MAX = 100.0
BODY_TEMPERATURE_MIN_C = 25.0
BODY_TEMPERATURE_MAX_C = 45.0
#: Comfortable core temperature in degrees Celsius.
NORMAL_BODY_TEMPERATURE_C = 36.5
#: Below this core temperature the actor is hypothermic.
HYPOTHERMIA_THRESHOLD_C = 35.0
#: Above this core temperature the "发热" symptom is shown (unchanged).
HYPERTHERMIA_THRESHOLD_C = 38.0
#: Direct heat strain starts only above this core temperature.  Flu fever
#: targets 38.8, so a typical febrile flu is carried by the flu burden below
#: rather than by a second hyperthermia damage spiral.
HYPERTHERMIA_STRAIN_THRESHOLD_C = 39.0
#: Hypothermia stages: 35..32 mild, 32..28 moderate, <28 severe.
HYPOTHERMIA_MILD_LIMIT_C = 32.0
HYPOTHERMIA_MODERATE_LIMIT_C = 28.0
#: Below this core temperature shivering stops and self-rewarming fails.
SHIVERING_STOPS_C = 31.0

#: Needs below this level are a "sustained deficit" and start hurting health.
DEFICIT_THRESHOLD = 30.0
COMFORT_THRESHOLD = 30.0
FATIGUE_THRESHOLD = 30.0
MILD_SYMPTOM_THRESHOLD = 30.0
LOW_MORALE_SYMPTOM_THRESHOLD = 25.0
#: Thirst / dehydration signs appear in three steps (see ``symptoms``).
THIRST_SYMPTOM_THRESHOLD = 80.0
DRY_MOUTH_SYMPTOM_THRESHOLD = 60.0
DEHYDRATION_SYMPTOM_THRESHOLD = 30.0

# --- per-game-day rates -------------------------------------------------------
HYDRATION_DECAY_PER_DAY = 50.0
NUTRITION_DECAY_PER_DAY = 25.0
ENERGY_DECAY_PER_DAY = 10.0
ENERGY_RECOVERY_PER_DAY = 30.0
MORALE_DECAY_PER_DAY = 6.0
MORALE_RECOVERY_PER_DAY = 8.0

#: Extra hydration loss while standing in actual water (stream/river/ocean...).
WET_HYDRATION_DECAY_PER_DAY = 10.0
#: Wetland is only lightly damp: a small extra hydration loss, no soaking.
DAMP_HYDRATION_DECAY_PER_DAY = 2.0
#: Extra nutrition burn in cold terrain.
COLD_NUTRITION_DECAY_PER_DAY = 5.0
#: Flu reduces appetite (extra nutrition loss) while symptomatic/recovering.
FLU_APPETITE_LOSS_PER_DAY = 12.0
#: Shivering / wet clothing energy costs.
COLD_ENERGY_DECAY_PER_DAY = 8.0
WET_ENERGY_DECAY_PER_DAY = 4.0
SYMPTOMATIC_MORALE_LOSS_PER_DAY = 4.0

# --- two-layer hunger: visible satiety + hidden reserve -----------------------
#: ``nutrition`` keeps its old short timescale (25/day).  The hidden reserve
#: only drains once satiety is below 20 and only refills once satiety is a
#: clear surplus (>=70, +4/day).  With water but no food a healthy actor
#: therefore burns through the reserve around day 32 and is downed around
#: day 35 (about five game weeks); before v1.1 the same actor fell at ~6.3
#: days.  Starvation health strain starts only at reserve == 0.
RESERVE_MAX = 100.0
RESERVE_DRAIN_SATIETY_THRESHOLD = 20.0
RESERVE_DRAIN_PER_DAY = 3.5
RESERVE_REFILL_SATIETY_THRESHOLD = 70.0
RESERVE_REFILL_PER_DAY = 4.0
RESERVE_LOW_SYMPTOM_THRESHOLD = 20.0
STARVATION_STRAIN_PER_DAY = 35.0

# --- sleep -------------------------------------------------------------------
SLEEP_DEBT_MAX_HOURS = 24.0
#: Awake debt growth: 16 awake game hours -> 8 h of sleep debt.
AWAKE_SLEEP_DEBT_PER_HOUR = 0.5
#: While sleeping, debt clears at ``sleep_quality * 1.0`` game hours per hour.
SLEEP_DEBT_CLEAR_PER_HOUR = 1.0
#: Hidden-debt thresholds for the visible drowsiness symptoms.
SLEEP_DEBT_DROWSY_HOURS = 12.0
SLEEP_DEBT_SEVERE_HOURS = 18.0
#: Fraction of energy recovery / points of energy ceiling lost at 24 h debt.
SLEEP_DEBT_RECOVERY_PENALTY = 0.6
SLEEP_DEBT_ENERGY_CEILING_PENALTY = 25.0
#: Minimum continuous sleep in game hours (4 real minutes at 60 s per hour).
#: Sleeping cannot be ended by wake commands or physical actions before this.
SLEEP_MIN_GAME_HOURS = 4.0
#: Debt-free healthy sleep restores this much energy per game hour at quality
#: 1.0: 30/h (720/day).  This is a separate rate, not the awake health-scaled
#: recovery multiplied by 1.5; low hidden health does not slow it down.
SLEEP_ENERGY_RECOVERY_PER_HOUR = 30.0
#: sleep_quality(environment) = base + dry + warm - cold - snow - wet - damp.
SLEEP_QUALITY_BASE = 0.80
SLEEP_QUALITY_DRY_BONUS = 0.20
SLEEP_QUALITY_WARM_BONUS = 0.15
SLEEP_QUALITY_COLD_PENALTY = 0.25
SLEEP_QUALITY_SNOW_PENALTY = 0.25
SLEEP_QUALITY_WET_PENALTY = 0.40
SLEEP_QUALITY_DAMP_PENALTY = 0.10
#: Sleeping still ticks; this halves the baseline (and exposure) energy drain.
#: Energy recovery while sleeping uses SLEEP_ENERGY_RECOVERY_PER_HOUR above.
SLEEP_ENERGY_DECAY_MULTIPLIER = 0.5

# --- campfire warmth and rest recovery ---------------------------------------
#: While resting (only possible next to a lit campfire, see World.rest) energy
#: recovery is stronger and the baseline energy drain is smaller.
REST_ENERGY_RECOVERY_MULTIPLIER = 2.0
REST_ENERGY_DECAY_MULTIPLIER = 0.5
#: Resting also speeds hidden-health recovery when there is no active damage.
REST_STRAIN_RECOVERY_MULTIPLIER = 1.5
#: Resting slightly improves morale recovery.
REST_MORALE_RECOVERY_MULTIPLIER = 1.5

# --- thermoregulation: directional heat loss / gain ---------------------------
#: No fixed "cold target" any more: exposure removes heat every hour and
#: warmth adds it back toward 36.5.  Values are degrees Celsius per game hour.
#: (snow terrain is also cold: 0.12 + 0.18 = 0.30 C/h; a wet stream is 0.32).
COLD_COOLING_C_PER_HOUR = 0.12
SNOW_EXTRA_COOLING_C_PER_HOUR = 0.18
WET_COOLING_C_PER_HOUR = 0.32
DAMP_COOLING_C_PER_HOUR = 0.05
#: Lit campfire / warm shelter: 0.75 C per game hour toward 36.5.
WARM_REWARM_C_PER_HOUR = 0.75
#: Shivering self-rewarming in a neutral environment (only >= 31.0 C and only
#: while there is no cold/wet cooling; it fails below SHIVERING_STOPS_C).
SELF_REWARM_C_PER_HOUR = 0.10
#: Flu fever drive (symptomatic, febrile path) and natural defervescence.
FLU_FEVER_TARGET_C = 38.8
FEVER_RISE_C_PER_HOUR = 0.25
FEVER_FALL_C_PER_HOUR = 0.20
#: Fever-driven extra hydration loss above 37.5: proportional to degrees
#: above normal (36.5), activated only while core temperature is > 37.5.
FEVER_HYDRATION_THRESHOLD_C = 37.5
FEVER_HYDRATION_LOSS_PER_C_PER_DAY = 8.0

# --- hidden health (strain) ---------------------------------------------------
HYDRATION_STRAIN_PER_DAY = 45.0
#: Hyperthermia strain above 39.0 C, scaled up to 1.0 over two degrees.
HYPERTHERMIA_STRAIN_PER_DAY = 30.0
#: Hypothermia penalty escalation by stage (mild / moderate / severe).
HYPOTHERMIA_STRAIN_PER_DAY = {
    "mild": 15.0,
    "moderate": 35.0,
    "severe": 70.0,
}
HYPOTHERMIA_ENERGY_DECAY_PER_DAY = {
    "mild": 8.0,
    "moderate": 18.0,
    "severe": 30.0,
}
STRAIN_RECOVERY_PER_DAY = 30.0
#: Flu burden calibrated to stay manageable (v1.1): worst case (max
#: incubation + acute + residual) is ~41.5 strain, never a death spiral.
FLU_STRAIN_PER_DAY = {
    "incubating": 1.0,
    "symptomatic": 5.0,
    "recovering": 0.25,
}

# --- movement -----------------------------------------------------------------
#: A healthy actor spends this much energy per moved grid cell.  Walking is a
#: light fatigue cost: 10 cells cost 0.2 energy at full health; the low-health
#: effort multiplier below can still raise that up to 3x.
MOVE_ENERGY_COST = 0.02
MOVE_HYDRATION_COST = 0.04
MOVE_NUTRITION_COST = 0.02
#: Effort multiplier = 1 + EFFORT_COST_HEALTH_FACTOR * (1 - health/100).
EFFORT_COST_HEALTH_FACTOR = 2.0
#: At health 0 a move command may still perform this fraction of steps (min 1).
MIN_HEALTH_STEP_FACTOR = 0.4

# --- flu condition ------------------------------------------------------------
FLU_KEY = "flu"
FLU_NAME = "流感"
FLU_PHASES = ("incubating", "symptomatic", "recovering")
#: Duration ranges in game days (uniform draws on infection).
FLU_INCUBATION_DAYS = (1.0, 4.0)
FLU_SYMPTOMATIC_DAYS = (3.0, 7.0)
#: Residual cough/fatigue window: the recovering phase ends at most 14 days
#: after infection onset.  Its duration is 14 - incubation - symptomatic, so
#: natural recovering durations fall in (3.0, 10.0) days and acute disability
#: is not extended: only cough/fatigue and a tiny 0.25/day strain remain.
FLU_RESIDUAL_WINDOW_DAYS = 14.0
FLU_RECOVERING_DAYS = (
    FLU_RESIDUAL_WINDOW_DAYS
    - FLU_INCUBATION_DAYS[1]
    - FLU_SYMPTOMATIC_DAYS[1],
    FLU_RESIDUAL_WINDOW_DAYS
    - FLU_INCUBATION_DAYS[0]
    - FLU_SYMPTOMATIC_DAYS[0],
)
#: Midpoints used by the deterministic server/testing helper ``force_flu``.
FLU_DEFAULT_INCUBATION_SECONDS = 2.5 * GAME_DAY_SECONDS
FLU_DEFAULT_SYMPTOMATIC_SECONDS = 5.0 * GAME_DAY_SECONDS
FLU_DEFAULT_RECOVERING_SECONDS = 6.5 * GAME_DAY_SECONDS
#: Seeded chance that a newly started flu takes the typical febrile path;
#: otherwise it is the mild / non-febrile path.
FLU_FEBRILE_CHANCE = 0.70

#: Exposure ("susceptibility") needed before a deterministic infection roll.
FLU_EXPOSURE_THRESHOLD = 1.0
#: Chance of developing flu when the susceptibility threshold is reached.
FLU_INFECTION_CHANCE = 0.30
COLD_SUSCEPTIBILITY_PER_DAY = 0.25
SNOW_SUSCEPTIBILITY_PER_DAY = 0.20
WET_SUSCEPTIBILITY_PER_DAY = 0.15
FATIGUE_SUSCEPTIBILITY_PER_DAY = 0.20
LOW_TEMPERATURE_SUSCEPTIBILITY_PER_DAY = 0.20
DEPRIVATION_SUSCEPTIBILITY_PER_DAY = 0.10
WEAK_SUSCEPTIBILITY_PER_DAY = 0.20

#: Symptom labels by phase.  These are the strings shown to players/AI.
#: The febrile and mild paths share everything except fever/chills.
FLU_FEBRILE_SYMPTOMS = (
    "发热",
    "畏寒",
    "乏力",
    "食欲不振",
    "咳嗽",
    "咽痛",
    "鼻塞流涕",
    "肌肉酸痛",
    "头痛",
)
FLU_NONFEBRILE_SYMPTOMS = (
    "乏力",
    "食欲不振",
    "咳嗽",
    "咽痛",
    "鼻塞流涕",
    "肌肉酸痛",
    "头痛",
)
FLU_SYMPTOMS = {
    "incubating": (),
    "symptomatic": FLU_FEBRILE_SYMPTOMS,
    "recovering": ("乏力", "咳嗽"),
}
#: Flu incubating shows a first mild symptom after this fraction of the phase.
FLU_MILD_SYMPTOM_FRACTION = 0.5
DOWNED_SYMPTOMS = ("倒地不起", "意识模糊")

#: Terrain keys that count as cold/wet exposure without any climate field.
COLD_TERRAIN_KEYS = frozenset({"snow", "tundra"})
SNOW_TERRAIN_KEYS = frozenset({"snow"})
#: Tightened wet tagging: only standing in actual water is wet.  The riverbank
#: is dry land beside water, and wetland is only lightly damp.
WET_TERRAIN_KEYS = frozenset({"ocean", "great_river", "river", "stream"})
DAMP_TERRAIN_KEYS = frozenset({"wetland"})

_NEED_LIMITS: dict[str, tuple[float, float]] = {
    "hydration": (0.0, HYDRATION_MAX),
    "nutrition": (0.0, NUTRITION_MAX),
    "bodyTemperatureC": (BODY_TEMPERATURE_MIN_C, BODY_TEMPERATURE_MAX_C),
    "energy": (0.0, ENERGY_MAX),
    "morale": (0.0, MORALE_MAX),
}
_CONDITION_PAYLOAD_KEYS = frozenset(
    {"key", "phase", "phaseElapsed", "durations", "seed"}
)
_CONDITION_OPTIONAL_KEYS = frozenset({"febrile"})
_BODY_PAYLOAD_KEYS = frozenset(
    {"needs", "conditions", "strain", "susceptibility", "fluChecks"}
)
_BODY_OPTIONAL_KEYS = frozenset(
    {"reserve", "sleepDebt", "sleeping", "sleepElapsed"}
)


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _round2(value: float) -> float:
    return round(float(value), 2)


# --------------------------------------------------------------------- environment


@dataclass(frozen=True, slots=True)
class BodyEnvironment:
    """Exposure implied by the terrain cell an actor is standing on.

    There is no climate field dependency: snow/tundra are cold, actual water
    terrain (stream/river/ocean) is wet, wetland is only lightly ``damp``
    (riverbank is dry land) and snow is additionally snowy.  Other terrain is
    temperate.  The world may additionally flag the actor as next to a lit
    campfire (``warm``) and/or resting (``resting``); both default to false and
    only change the body tick, never the shape of a public body payload.
    """

    terrain_key: str = ""
    cold: bool = False
    wet: bool = False
    snow: bool = False
    #: Wetland: lightly damp only, never soaked.
    damp: bool = False
    #: Next to a lit campfire: cold/wet exposure is cancelled for this tick.
    warm: bool = False
    #: Resting at that campfire: stronger energy/health recovery this tick.
    resting: bool = False

    @classmethod
    def from_terrain_key(cls, terrain_key: str | None) -> "BodyEnvironment":
        key = terrain_key if isinstance(terrain_key, str) else ""
        return cls(
            terrain_key=key,
            cold=key in COLD_TERRAIN_KEYS,
            wet=key in WET_TERRAIN_KEYS,
            snow=key in SNOW_TERRAIN_KEYS,
            damp=key in DAMP_TERRAIN_KEYS,
        )


def sleep_quality(environment: BodyEnvironment) -> float:
    """Environmental sleep quality in 0..1 (v1.1 constants above).

    Dry temperate ground is 1.0, a lit campfire adds warmth, and cold, snow,
    wet (water) and damp (wetland) ground lower it.  The value does not depend
    on the actor's needs: it is the environment's contribution to recovery.
    """
    quality = SLEEP_QUALITY_BASE
    if not (environment.wet or environment.damp or environment.snow):
        quality += SLEEP_QUALITY_DRY_BONUS
    if environment.warm:
        quality += SLEEP_QUALITY_WARM_BONUS
    if environment.cold and not environment.warm:
        quality -= SLEEP_QUALITY_COLD_PENALTY
    if environment.snow:
        quality -= SLEEP_QUALITY_SNOW_PENALTY
    if environment.wet:
        quality -= SLEEP_QUALITY_WET_PENALTY
    if environment.damp:
        quality -= SLEEP_QUALITY_DAMP_PENALTY
    return _clamp(quality, 0.0, 1.0)


def hypothermia_stage(temperature_c: float) -> str | None:
    """Return ``"mild"`` / ``"moderate"`` / ``"severe"`` or None.

    Stages: 35 > T > 32 mild, 32 >= T >= 28 moderate, T < 28 severe (32.0 and
    28.0 belong to the deeper stage; exactly 35.0 is not hypothermic).
    """
    if temperature_c < HYPOTHERMIA_MODERATE_LIMIT_C:
        return "severe"
    if temperature_c <= HYPOTHERMIA_MILD_LIMIT_C:
        return "moderate"
    if temperature_c < HYPOTHERMIA_THRESHOLD_C:
        return "mild"
    return None


def flu_symptoms(phase: str, febrile: bool) -> tuple[str, ...]:
    """Symptom labels for a flu phase, distinguishing the mild path."""
    if phase == "symptomatic" and not febrile:
        return FLU_NONFEBRILE_SYMPTOMS
    return tuple(FLU_SYMPTOMS.get(phase, ()))


# --------------------------------------------------------------------- flu state


@dataclass(slots=True)
class FluCondition:
    """One deterministic flu-like illness episode (display name 流感)."""

    phase: str = "incubating"
    phase_elapsed: float = 0.0
    durations: dict[str, float] = field(
        default_factory=lambda: {
            "incubating": FLU_DEFAULT_INCUBATION_SECONDS,
            "symptomatic": FLU_DEFAULT_SYMPTOMATIC_SECONDS,
            "recovering": FLU_DEFAULT_RECOVERING_SECONDS,
        }
    )
    seed: int = 0
    #: Typical-febrile path (True) or mild / non-febrile path (False).
    febrile: bool = True
    key: str = FLU_KEY
    name: str = FLU_NAME

    def phase_duration(self) -> float:
        return self.durations[self.phase]

    def public_payload(self) -> dict[str, Any]:
        return {"key": self.key, "name": self.name, "phase": self.phase}

    def to_payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "phase": self.phase,
            "phaseElapsed": self.phase_elapsed,
            "durations": {
                "incubating": self.durations["incubating"],
                "symptomatic": self.durations["symptomatic"],
                "recovering": self.durations["recovering"],
            },
            "seed": self.seed,
            "febrile": self.febrile,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "FluCondition":
        if not isinstance(payload, Mapping):
            raise ValueError("flu condition must be an object")
        keys = set(payload)
        missing = _CONDITION_PAYLOAD_KEYS - keys
        extra = keys - _CONDITION_PAYLOAD_KEYS - _CONDITION_OPTIONAL_KEYS
        if missing or extra:
            raise ValueError(
                "flu condition fields mismatch"
                + (f"; missing: {', '.join(sorted(missing))}" if missing else "")
                + (f"; unknown: {', '.join(sorted(extra))}" if extra else "")
            )
        if payload["key"] != FLU_KEY:
            raise ValueError(f"unsupported condition {payload['key']!r}")
        phase = payload["phase"]
        if not isinstance(phase, str) or phase not in FLU_PHASES:
            raise ValueError(f"invalid flu phase {phase!r}")
        elapsed = _finite_number(payload["phaseElapsed"], "phaseElapsed")
        if elapsed < 0:
            raise ValueError("phaseElapsed must not be negative")
        raw_durations = payload["durations"]
        if not isinstance(raw_durations, Mapping):
            raise ValueError("flu durations must be an object")
        if set(raw_durations) != set(FLU_PHASES):
            raise ValueError("flu durations must contain incubating/symptomatic/recovering")
        durations: dict[str, float] = {}
        for name in FLU_PHASES:
            seconds = _finite_number(raw_durations[name], f"durations.{name}")
            if seconds <= 0:
                raise ValueError(f"durations.{name} must be positive")
            durations[name] = seconds
        seed = payload["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise ValueError("flu seed must be a non-negative integer")
        # v1.1: ``febrile`` is optional when loading an older format-8 save.
        febrile = payload.get("febrile", True)
        if not isinstance(febrile, bool):
            raise ValueError("flu febrile flag must be a boolean")
        if elapsed > durations[phase]:
            raise ValueError("phaseElapsed must not exceed the current phase duration")
        return cls(
            phase=phase,
            phase_elapsed=elapsed,
            durations=durations,
            seed=seed,
            febrile=febrile,
        )


# --------------------------------------------------------------------- body state


@dataclass(slots=True)
class BodyState:
    """Persisted body state for one actor (``anchor`` is runtime-only)."""

    hydration: float = HYDRATION_MAX
    nutrition: float = NUTRITION_MAX
    body_temperature_c: float = NORMAL_BODY_TEMPERATURE_C
    energy: float = ENERGY_MAX
    morale: float = MORALE_MAX
    #: Hidden long-term hunger reserve (0..100, starts full).
    reserve: float = RESERVE_MAX
    #: Hidden sleep debt in game hours (0..24).
    sleep_debt: float = 0.0
    #: Persistent sleeping flag; sleeping and World ``resting`` are exclusive.
    sleeping: bool = False
    #: Game hours slept in the current sleep; reset on wake and on a new sleep.
    sleep_elapsed: float = 0.0
    #: Hidden damage accumulator; health is ``100 - strain``.
    strain: float = 0.0
    #: Accumulated cold/fatigue exposure waiting for an infection roll.
    susceptibility: float = 0.0
    #: Number of deterministic infection rolls already performed.
    flu_checks: int = 0
    flu: FluCondition | None = None
    #: Runtime wall-clock anchor of the previous advance; never persisted.
    anchor: float | None = field(default=None, repr=False, compare=False)

    # -------------------------------------------------------------- derived

    @property
    def health(self) -> float:
        """Hidden aggregate health in 0..100 (never put into a snapshot)."""
        return _clamp(100.0 - self.strain, 0.0, 100.0)

    @property
    def downed(self) -> bool:
        """True at the health-0 boundary (downed, no respawn this round)."""
        return self.health <= 0.0

    @property
    def sleep_can_wake(self) -> bool:
        """True only while sleeping for at least ``SLEEP_MIN_GAME_HOURS``."""
        return self.sleeping and self.sleep_elapsed >= SLEEP_MIN_GAME_HOURS

    def signature(self) -> tuple[Any, ...]:
        """Everything that makes the persisted state observably different."""
        flu = None
        if self.flu is not None:
            flu = (
                self.flu.phase,
                self.flu.phase_elapsed,
                self.flu.durations["incubating"],
                self.flu.durations["symptomatic"],
                self.flu.durations["recovering"],
                self.flu.seed,
                self.flu.febrile,
            )
        return (
            self.hydration,
            self.nutrition,
            self.body_temperature_c,
            self.energy,
            self.morale,
            self.reserve,
            self.sleep_debt,
            self.sleeping,
            self.sleep_elapsed,
            self.strain,
            self.susceptibility,
            self.flu_checks,
            flu,
        )

    # -------------------------------------------------------------- public view

    def needs_payload(self) -> dict[str, float]:
        return {
            "hydration": _round2(self.hydration),
            "nutrition": _round2(self.nutrition),
            "bodyTemperatureC": _round2(self.body_temperature_c),
            "energy": _round2(self.energy),
            "morale": _round2(self.morale),
        }

    def symptoms(self) -> list[str]:
        """Readable symptom labels (Chinese, matching the display name 流感)."""
        labels: list[str] = []

        def add(label: str) -> None:
            if label not in labels:
                labels.append(label)

        if self.downed:
            for label in DOWNED_SYMPTOMS:
                add(label)
        flu = self.flu
        if flu is not None:
            if flu.phase == "incubating":
                if flu.phase_elapsed >= flu.phase_duration() * FLU_MILD_SYMPTOM_FRACTION:
                    add("乏力")
            else:
                for label in flu_symptoms(flu.phase, flu.febrile):
                    add(label)
        # Thirst / dehydration signs surface in steps long before the 30-point
        # health-risk line: <80 thirst, <60 dry mouth, <30 dehydration.
        if self.hydration < THIRST_SYMPTOM_THRESHOLD:
            add("口渴")
        if self.hydration < DRY_MOUTH_SYMPTOM_THRESHOLD:
            add("口干")
        if self.hydration < DEHYDRATION_SYMPTOM_THRESHOLD:
            add("脱水")
        if self.nutrition < MILD_SYMPTOM_THRESHOLD:
            add("饥饿")
        if self.reserve <= 0.0:
            add("极度饥饿")
        elif self.reserve < RESERVE_LOW_SYMPTOM_THRESHOLD:
            add("长期饥饿")
        stage = hypothermia_stage(self.body_temperature_c)
        if stage is not None:
            add("体温过低")
            if stage == "mild":
                add("寒战")
            elif stage == "moderate":
                add("四肢僵硬")
                add("言语含糊")
                add("寒战" if self.body_temperature_c >= SHIVERING_STOPS_C else "停止颤抖")
            else:
                add("意识模糊")
                add("呼吸微弱")
        elif self.body_temperature_c > HYPERTHERMIA_THRESHOLD_C:
            add("发热")
        if self.energy < FATIGUE_THRESHOLD:
            add("疲惫")
        if self.morale < LOW_MORALE_SYMPTOM_THRESHOLD:
            add("情绪低落")
        # Drowsiness is a symptom only: no attention value or penalty exists.
        if not self.sleeping and self.sleep_debt >= SLEEP_DEBT_DROWSY_HOURS:
            add("困倦")
            if self.sleep_debt >= SLEEP_DEBT_SEVERE_HOURS:
                add("昏昏欲睡")
        return labels

    def public_payload(self) -> dict[str, Any]:
        """The exact snapshot shape exposed for the center actor."""
        return {
            "needs": self.needs_payload(),
            "conditions": (
                [self.flu.public_payload()] if self.flu is not None else []
            ),
            "symptoms": self.symptoms(),
        }

    # -------------------------------------------------------------- persistence

    def to_payload(self) -> dict[str, Any]:
        return {
            "needs": {
                "hydration": self.hydration,
                "nutrition": self.nutrition,
                "bodyTemperatureC": self.body_temperature_c,
                "energy": self.energy,
                "morale": self.morale,
            },
            "conditions": (
                [self.flu.to_payload()] if self.flu is not None else []
            ),
            "strain": self.strain,
            "susceptibility": self.susceptibility,
            "fluChecks": self.flu_checks,
            "reserve": self.reserve,
            "sleepDebt": self.sleep_debt,
            "sleeping": self.sleeping,
            "sleepElapsed": self.sleep_elapsed,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "BodyState":
        if not isinstance(payload, Mapping):
            raise ValueError("body state must be an object")
        keys = set(payload)
        missing = _BODY_PAYLOAD_KEYS - keys
        extra = keys - _BODY_PAYLOAD_KEYS - _BODY_OPTIONAL_KEYS
        if missing or extra:
            raise ValueError(
                "body state fields mismatch"
                + (f"; missing: {', '.join(sorted(missing))}" if missing else "")
                + (f"; unknown: {', '.join(sorted(extra))}" if extra else "")
            )
        raw_needs = payload["needs"]
        if not isinstance(raw_needs, Mapping) or set(raw_needs) != set(NEED_KEYS):
            raise ValueError("body needs must contain exactly hydration/nutrition/bodyTemperatureC/energy/morale")
        needs: dict[str, float] = {}
        for key in NEED_KEYS:
            value = _finite_number(raw_needs[key], f"needs.{key}")
            low, high = _NEED_LIMITS[key]
            if value < low or value > high:
                raise ValueError(f"needs.{key} must be between {low} and {high}")
            needs[key] = value
        raw_conditions = payload["conditions"]
        if not isinstance(raw_conditions, list):
            raise ValueError("body conditions must be a list")
        if len(raw_conditions) > 1:
            raise ValueError("at most one flu condition is supported")
        flu = FluCondition.from_payload(raw_conditions[0]) if raw_conditions else None
        strain = _finite_number(payload["strain"], "strain")
        if strain < 0 or strain > 100:
            raise ValueError("strain must be between 0 and 100")
        susceptibility = _finite_number(
            payload["susceptibility"], "susceptibility"
        )
        if susceptibility < 0 or susceptibility > FLU_EXPOSURE_THRESHOLD:
            raise ValueError(
                f"susceptibility must be between 0 and {FLU_EXPOSURE_THRESHOLD}"
            )
        flu_checks = payload["fluChecks"]
        if isinstance(flu_checks, bool) or not isinstance(flu_checks, int) or flu_checks < 0:
            raise ValueError("fluChecks must be a non-negative integer")
        # v1.1 fields: optional only so older format-8 bodies still load.
        reserve = _finite_number(payload.get("reserve", RESERVE_MAX), "reserve")
        if reserve < 0 or reserve > RESERVE_MAX:
            raise ValueError(f"reserve must be between 0 and {RESERVE_MAX}")
        sleep_debt = _finite_number(payload.get("sleepDebt", 0.0), "sleepDebt")
        if sleep_debt < 0 or sleep_debt > SLEEP_DEBT_MAX_HOURS:
            raise ValueError(
                f"sleepDebt must be between 0 and {SLEEP_DEBT_MAX_HOURS}"
            )
        sleeping = payload.get("sleeping", False)
        if not isinstance(sleeping, bool):
            raise ValueError("sleeping must be a boolean")
        # v1.2 field: optional only so older format-8 bodies still load.
        sleep_elapsed = _finite_number(
            payload.get("sleepElapsed", 0.0), "sleepElapsed"
        )
        if sleep_elapsed < 0:
            raise ValueError("sleepElapsed must not be negative")
        return cls(
            hydration=needs["hydration"],
            nutrition=needs["nutrition"],
            body_temperature_c=needs["bodyTemperatureC"],
            energy=needs["energy"],
            morale=needs["morale"],
            reserve=reserve,
            sleep_debt=sleep_debt,
            sleeping=sleeping,
            sleep_elapsed=sleep_elapsed,
            strain=strain,
            susceptibility=susceptibility,
            flu_checks=flu_checks,
            flu=flu,
        )

    # -------------------------------------------------------------- effects

    def apply_effects(
        self,
        *,
        hydration: float = 0.0,
        nutrition: float = 0.0,
        morale: float = 0.0,
        energy: float = 0.0,
        temperature_delta: float = 0.0,
    ) -> bool:
        """Add clamped deltas to the visible needs; return whether anything changed."""
        before = (
            self.hydration,
            self.nutrition,
            self.body_temperature_c,
            self.energy,
            self.morale,
        )
        self.hydration = _clamp(
            self.hydration + hydration, 0.0, HYDRATION_MAX
        )
        self.nutrition = _clamp(
            self.nutrition + nutrition, 0.0, NUTRITION_MAX
        )
        self.body_temperature_c = _clamp(
            self.body_temperature_c + temperature_delta,
            BODY_TEMPERATURE_MIN_C,
            BODY_TEMPERATURE_MAX_C,
        )
        self.energy = _clamp(self.energy + energy, 0.0, ENERGY_MAX)
        self.morale = _clamp(self.morale + morale, 0.0, MORALE_MAX)
        return before != (
            self.hydration,
            self.nutrition,
            self.body_temperature_c,
            self.energy,
            self.morale,
        )


def sleep_minimum_message(body: BodyState) -> str:
    """Readable Chinese error while the minimum sleep is not yet reached."""
    remaining = max(0.0, SLEEP_MIN_GAME_HOURS - body.sleep_elapsed)
    return (
        f"睡眠至少需要 {SLEEP_MIN_GAME_HOURS:.1f} 游戏小时，"
        f"还差 {remaining:.1f} 游戏小时"
    )


# --------------------------------------------------------------------- simulation


def advance_body_state(
    body: BodyState,
    seconds: float,
    environment: BodyEnvironment,
) -> None:
    """Advance *body* by *seconds* (deterministic, no RNG, no infection roll).

    Phase transitions (including starting ``flu``) are handled by
    :class:`BodyStore`; this helper is the pure needs/thermoregulation/strain
    integration over one constant-phase chunk.
    """
    if seconds <= 0:
        return
    _advance_chunk(body, seconds, environment, body.flu.phase if body.flu else None)


def _temperature_after(
    body: BodyState, hours: float, environment: BodyEnvironment
) -> float:
    """Directional heat exchange over *hours* (no fixed cold target)."""
    temperature = body.body_temperature_c
    flu = body.flu
    febrile = bool(
        flu is not None and flu.phase == "symptomatic" and flu.febrile
    )
    # Fever drive: only the typical febrile path, only while symptomatic.
    if febrile:
        if temperature < FLU_FEVER_TARGET_C:
            temperature = min(
                FLU_FEVER_TARGET_C,
                temperature + FEVER_RISE_C_PER_HOUR * hours,
            )
        elif temperature > FLU_FEVER_TARGET_C:
            temperature = max(
                FLU_FEVER_TARGET_C,
                temperature - FEVER_FALL_C_PER_HOUR * hours,
            )
    if not environment.warm:
        # Heat loss (cold tundra < snow < wet water; wetland only damp).
        cooling = 0.0
        if environment.cold:
            cooling += COLD_COOLING_C_PER_HOUR
        if environment.snow:
            cooling += SNOW_EXTRA_COOLING_C_PER_HOUR
        if environment.wet:
            cooling += WET_COOLING_C_PER_HOUR
        if environment.damp:
            cooling += DAMP_COOLING_C_PER_HOUR
        temperature -= cooling * hours
        # Shivering self-rewarming needs a neutral environment and core
        # temperature at/above SHIVERING_STOPS_C; below 31 C it fails.
        if (
            cooling == 0.0
            and SHIVERING_STOPS_C <= temperature < NORMAL_BODY_TEMPERATURE_C
        ):
            temperature = min(
                NORMAL_BODY_TEMPERATURE_C,
                temperature + SELF_REWARM_C_PER_HOUR * hours,
            )
    elif temperature < NORMAL_BODY_TEMPERATURE_C:
        # A lit campfire / warm shelter rewarms at ~0.75 C per game hour,
        # even at severe hypothermia (external heat, not shivering).
        temperature = min(
            NORMAL_BODY_TEMPERATURE_C,
            temperature + WARM_REWARM_C_PER_HOUR * hours,
        )
    # Natural defervescence when no fever drive holds the temperature up.
    if not febrile and temperature > NORMAL_BODY_TEMPERATURE_C:
        temperature = max(
            NORMAL_BODY_TEMPERATURE_C,
            temperature - FEVER_FALL_C_PER_HOUR * hours,
        )
    return _clamp(temperature, BODY_TEMPERATURE_MIN_C, BODY_TEMPERATURE_MAX_C)


def _advance_chunk(
    body: BodyState,
    seconds: float,
    environment: BodyEnvironment,
    phase: str | None,
) -> None:
    days = seconds / GAME_DAY_SECONDS
    hours = seconds / GAME_HOUR_SECONDS
    sleeping = body.sleeping
    # Sleeping and resting are exclusive (World enforces it); if both flags are
    # ever set at once, sleeping wins and the rest bonus is ignored.
    resting = environment.resting and not sleeping
    # A lit campfire shelters the actor from cold and wet exposure for the
    # tick; being wet still costs hydration (warmth does not dry clothes).
    cold_exposure = (environment.cold or environment.snow) and not environment.warm
    wet_exposure = environment.wet and not environment.warm
    quality = sleep_quality(environment)

    # --- thermoregulation: directional loss/gain (no 34.8 C floor) ----------
    body.body_temperature_c = _temperature_after(body, hours, environment)

    # --- sleep debt (game hours): awake grows, sleeping clears by quality ---
    if sleeping:
        # Only sleeping time counts toward the minimum sleep duration; the
        # same chunk hours drive debt, needs and energy below.
        body.sleep_elapsed += hours
        body.sleep_debt = max(
            0.0,
            body.sleep_debt - quality * SLEEP_DEBT_CLEAR_PER_HOUR * hours,
        )
    else:
        body.sleep_debt = min(
            SLEEP_DEBT_MAX_HOURS,
            body.sleep_debt + AWAKE_SLEEP_DEBT_PER_HOUR * hours,
        )

    # --- two-layer hunger: fast satiety, slow hidden reserve ---------------
    nutrition_loss = NUTRITION_DECAY_PER_DAY
    if cold_exposure:
        nutrition_loss += COLD_NUTRITION_DECAY_PER_DAY
    if phase == "symptomatic":
        nutrition_loss += FLU_APPETITE_LOSS_PER_DAY
    elif phase == "recovering":
        nutrition_loss += FLU_APPETITE_LOSS_PER_DAY * 0.5
    body.nutrition = _clamp(
        body.nutrition - nutrition_loss * days, 0.0, NUTRITION_MAX
    )
    if body.nutrition < RESERVE_DRAIN_SATIETY_THRESHOLD:
        body.reserve = _clamp(
            body.reserve - RESERVE_DRAIN_PER_DAY * days, 0.0, RESERVE_MAX
        )
    elif body.nutrition >= RESERVE_REFILL_SATIETY_THRESHOLD:
        body.reserve = _clamp(
            body.reserve + RESERVE_REFILL_PER_DAY * days, 0.0, RESERVE_MAX
        )

    # --- hydration: daily scale + wet/damp + fever-driven extra loss -------
    hydration_loss = HYDRATION_DECAY_PER_DAY
    if environment.wet:
        hydration_loss += WET_HYDRATION_DECAY_PER_DAY
    if environment.damp:
        hydration_loss += DAMP_HYDRATION_DECAY_PER_DAY
    if body.body_temperature_c > FEVER_HYDRATION_THRESHOLD_C:
        hydration_loss += FEVER_HYDRATION_LOSS_PER_C_PER_DAY * (
            body.body_temperature_c - NORMAL_BODY_TEMPERATURE_C
        )
    body.hydration = _clamp(
        body.hydration - hydration_loss * days, 0.0, HYDRATION_MAX
    )

    # --- energy: short-term fatigue (not calories) --------------------------
    stage = hypothermia_stage(body.body_temperature_c)
    energy_rate = -ENERGY_DECAY_PER_DAY
    if cold_exposure:
        energy_rate -= COLD_ENERGY_DECAY_PER_DAY
    if wet_exposure:
        energy_rate -= WET_ENERGY_DECAY_PER_DAY
    if stage is not None:
        energy_rate -= HYPOTHERMIA_ENERGY_DECAY_PER_DAY[stage]
    if sleeping:
        energy_rate *= SLEEP_ENERGY_DECAY_MULTIPLIER
    elif resting:
        energy_rate *= REST_ENERGY_DECAY_MULTIPLIER
    debt_ratio = body.sleep_debt / SLEEP_DEBT_MAX_HOURS
    recovery = 0.0
    if body.hydration >= COMFORT_THRESHOLD and body.nutrition >= COMFORT_THRESHOLD:
        if sleeping:
            # Sleep is its own strong recovery path: quality-driven and
            # deliberately independent of hidden health (low health must not
            # throttle it).  Per day = hourly rate * 24 * quality.
            recovery = SLEEP_ENERGY_RECOVERY_PER_HOUR * 24.0 * quality
        else:
            # Awake / campfire rest keeps the health-scaled formula.
            recovery = ENERGY_RECOVERY_PER_DAY * (
                0.25 + 0.75 * body.health / 100.0
            )
        if phase == "incubating":
            recovery *= 0.75
        elif phase == "symptomatic":
            recovery = 0.0
        elif phase == "recovering":
            recovery *= 0.5
        # ``resting`` is False while sleeping, so this only affects R rest.
        if resting:
            recovery *= REST_ENERGY_RECOVERY_MULTIPLIER
        # High sleep debt lowers both the recovery rate and its ceiling.
        recovery *= 1.0 - SLEEP_DEBT_RECOVERY_PENALTY * debt_ratio
    ceiling = ENERGY_MAX - SLEEP_DEBT_ENERGY_CEILING_PENALTY * debt_ratio
    before_energy = body.energy
    next_energy = _clamp(
        before_energy + (energy_rate + recovery) * days, 0.0, ENERGY_MAX
    )
    if next_energy > before_energy:
        next_energy = min(next_energy, max(before_energy, ceiling))
    body.energy = next_energy

    stress = (
        body.hydration < COMFORT_THRESHOLD
        or body.nutrition < COMFORT_THRESHOLD
        or body.body_temperature_c < HYPOTHERMIA_THRESHOLD_C
        or body.body_temperature_c > HYPERTHERMIA_THRESHOLD_C
        or phase is not None
        or cold_exposure
        or wet_exposure
    )
    if stress:
        loss = MORALE_DECAY_PER_DAY
        if phase == "symptomatic":
            loss += SYMPTOMATIC_MORALE_LOSS_PER_DAY
        body.morale = _clamp(body.morale - loss * days, 0.0, MORALE_MAX)
    else:
        morale_recovery = MORALE_RECOVERY_PER_DAY
        if resting:
            morale_recovery *= REST_MORALE_RECOVERY_MULTIPLIER
        body.morale = _clamp(body.morale + morale_recovery * days, 0.0, MORALE_MAX)

    # --- hidden health strain ------------------------------------------------
    # Visible satiety and short-term fatigue are signals, not health damage:
    # the hidden reserve absorbs low satiety first, and starvation damage only
    # starts once that reserve is depleted.
    damage = 0.0
    if body.hydration < DEFICIT_THRESHOLD:
        damage += HYDRATION_STRAIN_PER_DAY * (
            (DEFICIT_THRESHOLD - body.hydration) / DEFICIT_THRESHOLD
        )
    if body.reserve <= 0.0:
        damage += STARVATION_STRAIN_PER_DAY
    if stage is not None:
        damage += HYPOTHERMIA_STRAIN_PER_DAY[stage]
    if body.body_temperature_c > HYPERTHERMIA_STRAIN_THRESHOLD_C:
        damage += HYPERTHERMIA_STRAIN_PER_DAY * min(
            1.0,
            (
                body.body_temperature_c - HYPERTHERMIA_STRAIN_THRESHOLD_C
            ) / 2.0,
        )
    if phase is not None:
        damage += FLU_STRAIN_PER_DAY[phase]
    if damage > 0:
        body.strain = _clamp(body.strain + damage * days, 0.0, 100.0)
    else:
        strain_recovery = STRAIN_RECOVERY_PER_DAY
        if resting:
            strain_recovery *= REST_STRAIN_RECOVERY_MULTIPLIER
        body.strain = _clamp(
            body.strain - strain_recovery * days, 0.0, 100.0
        )


def accumulate_susceptibility(
    body: BodyState, seconds: float, environment: BodyEnvironment
) -> None:
    """Accumulate cold/fatigue susceptibility while no flu is active."""
    if seconds <= 0 or body.flu is not None:
        return
    days = seconds / GAME_DAY_SECONDS
    risk = 0.0
    if environment.cold and not environment.warm:
        risk += COLD_SUSCEPTIBILITY_PER_DAY
    if environment.snow and not environment.warm:
        risk += SNOW_SUSCEPTIBILITY_PER_DAY
    if environment.wet and not environment.warm:
        risk += WET_SUSCEPTIBILITY_PER_DAY
    if body.energy < FATIGUE_THRESHOLD:
        risk += FATIGUE_SUSCEPTIBILITY_PER_DAY
    if body.body_temperature_c < HYPOTHERMIA_THRESHOLD_C + 0.5:
        risk += LOW_TEMPERATURE_SUSCEPTIBILITY_PER_DAY
    if body.hydration < 25.0 or body.nutrition < 25.0:
        risk += DEPRIVATION_SUSCEPTIBILITY_PER_DAY
    if body.health < 50.0:
        risk += WEAK_SUSCEPTIBILITY_PER_DAY
    if risk > 0:
        body.susceptibility = _clamp(
            body.susceptibility + risk * days, 0.0, FLU_EXPOSURE_THRESHOLD
        )


def move_step_factor(health: float) -> float:
    """Fraction of requested move steps allowed at *health* (0..100)."""
    return MIN_HEALTH_STEP_FACTOR + (
        1.0 - MIN_HEALTH_STEP_FACTOR
    ) * _clamp(health, 0.0, 100.0) / 100.0


def effective_move_steps(requested: int, health: float) -> int:
    """Clamp *requested* steps down when hidden health is low (minimum 1)."""
    if requested <= 1:
        return requested
    limit = max(1, math.ceil(requested * move_step_factor(health) - 1e-9))
    return min(requested, limit)


def move_effort_multiplier(health: float) -> float:
    """Per-step fatigue multiplier: 1.0 at full health up to 3.0 at zero."""
    return 1.0 + EFFORT_COST_HEALTH_FACTOR * (
        1.0 - _clamp(health, 0.0, 100.0) / 100.0
    )


# --------------------------------------------------------------------- store


class BodyStore:
    """All actor bodies keyed by stable actor id, plus the flu rules."""

    def __init__(
        self,
        seed: str = "",
        bodies: Mapping[str, BodyState] | None = None,
        rng_factory: Callable[[str], random.Random] | None = None,
    ) -> None:
        self._seed = str(seed)
        self._bodies: dict[str, BodyState] = {}
        if bodies is not None:
            for actor_id, body in bodies.items():
                if not isinstance(actor_id, str) or not isinstance(body, BodyState):
                    raise TypeError("bodies must map actor ids to BodyState objects")
                self._bodies[actor_id] = body
        if rng_factory is not None and not callable(rng_factory):
            raise TypeError("rng_factory must be callable")
        self._rng_factory = rng_factory

    # -------------------------------------------------------------- lifecycle

    def ensure(self, actor_ids: Iterable[str]) -> None:
        """Give every listed actor a default body if it does not have one yet."""
        for actor_id in actor_ids:
            if not isinstance(actor_id, str) or actor_id == "":
                raise ValueError("actor id must be a non-empty string")
            self._bodies.setdefault(actor_id, BodyState())

    def has(self, actor_id: str) -> bool:
        return actor_id in self._bodies

    def get(self, actor_id: str) -> BodyState | None:
        return self._bodies.get(actor_id)

    def require(self, actor_id: str) -> BodyState:
        try:
            return self._bodies[actor_id]
        except KeyError as error:
            raise KeyError(f"unknown actor body {actor_id!r}") from error

    def actor_ids(self) -> tuple[str, ...]:
        return tuple(self._bodies)

    def pause(self, actor_id: str) -> None:
        """Freeze an actor's body: the next active advance starts a new anchor."""
        body = self._bodies.get(actor_id)
        if body is not None:
            body.anchor = None

    #: Alias used on reappearance; both directions reset the anchor.
    resume = pause

    # -------------------------------------------------------------- read helpers

    def public_snapshot(self, actor_id: str) -> dict[str, Any]:
        return self.require(actor_id).public_payload()

    def status(self, actor_id: str) -> dict[str, Any]:
        """Server-side read helper including the hidden health aggregate."""
        body = self.require(actor_id)
        payload = body.public_payload()
        payload.update(
            {
                "health": _round2(body.health),
                "downed": body.downed,
                "strain": _round2(body.strain),
                "susceptibility": round(float(body.susceptibility), 4),
                "fluChecks": body.flu_checks,
                # Hidden v1.1 server-side diagnostics (never public payloads).
                "reserve": _round2(body.reserve),
                "sleepDebt": _round2(body.sleep_debt),
                "sleeping": body.sleeping,
                "sleepElapsed": _round2(body.sleep_elapsed),
                "sleepCanWake": body.sleep_can_wake,
                "anchored": body.anchor is not None,
            }
        )
        return payload

    def is_downed(self, actor_id: str) -> bool:
        body = self._bodies.get(actor_id)
        return body is not None and body.downed

    def health(self, actor_id: str) -> float:
        return self.require(actor_id).health

    # -------------------------------------------------------------- effects

    def apply_effects(
        self,
        actor_id: str,
        *,
        hydration: float = 0.0,
        nutrition: float = 0.0,
        morale: float = 0.0,
        energy: float = 0.0,
        temperature_delta: float = 0.0,
    ) -> bool:
        body = self.require(actor_id)
        return body.apply_effects(
            hydration=hydration,
            nutrition=nutrition,
            morale=morale,
            energy=energy,
            temperature_delta=temperature_delta,
        )

    def effective_move_steps(self, actor_id: str, requested: int) -> int:
        return effective_move_steps(requested, self.require(actor_id).health)

    def apply_move_effort(self, actor_id: str, moved: int) -> bool:
        """Spend move effort for *moved* cells; low health raises the cost."""
        if moved <= 0:
            return False
        body = self.require(actor_id)
        multiplier = move_effort_multiplier(body.health)
        body.energy = _clamp(
            body.energy - MOVE_ENERGY_COST * moved * multiplier, 0.0, ENERGY_MAX
        )
        body.hydration = _clamp(
            body.hydration - MOVE_HYDRATION_COST * moved, 0.0, HYDRATION_MAX
        )
        body.nutrition = _clamp(
            body.nutrition - MOVE_NUTRITION_COST * moved, 0.0, NUTRITION_MAX
        )
        return True

    def force_flu(
        self,
        actor_id: str,
        *,
        incubation_seconds: float | None = None,
        symptomatic_seconds: float | None = None,
        recovering_seconds: float | None = None,
        febrile: bool | None = None,
    ) -> bool:
        """Deterministically start the flu condition (server/testing hook).

        Returns False when the actor already has the condition.  *febrile*
        selects the typical-fever path (default, matching old saves) or the
        mild / non-febrile path; natural infections choose with seeded RNG.
        """
        body = self.require(actor_id)
        if body.flu is not None:
            return False
        if febrile is None:
            febrile = True
        elif not isinstance(febrile, bool):
            raise ValueError("febrile must be a boolean")
        defaults = {
            "incubating": FLU_DEFAULT_INCUBATION_SECONDS,
            "symptomatic": FLU_DEFAULT_SYMPTOMATIC_SECONDS,
            "recovering": FLU_DEFAULT_RECOVERING_SECONDS,
        }
        supplied = {
            "incubating": incubation_seconds,
            "symptomatic": symptomatic_seconds,
            "recovering": recovering_seconds,
        }
        durations: dict[str, float] = {}
        for name in FLU_PHASES:
            value = supplied[name]
            if value is None:
                durations[name] = defaults[name]
            else:
                number = _finite_number(value, f"{name}_seconds")
                if number <= 0:
                    raise ValueError(f"{name}_seconds must be positive")
                durations[name] = number
        body.flu = FluCondition(
            phase="incubating",
            phase_elapsed=0.0,
            durations=durations,
            seed=0,
            febrile=febrile,
        )
        body.susceptibility = 0.0
        return True

    # -------------------------------------------------------------- clock

    def _make_rng(self, key: str) -> random.Random:
        seed_text = f"{self._seed}:{key}"
        if self._rng_factory is not None:
            return self._rng_factory(seed_text)
        return random.Random(seed_text)

    def _roll_flu(self, actor_id: str, body: BodyState) -> bool:
        """One deterministic infection roll after reaching the exposure threshold."""
        body.flu_checks += 1
        rng = self._make_rng(f"{actor_id}:flu:{body.flu_checks}")
        body.susceptibility = 0.0
        if rng.random() >= FLU_INFECTION_CHANCE:
            return False
        incubation_days = rng.uniform(*FLU_INCUBATION_DAYS)
        symptomatic_days = rng.uniform(*FLU_SYMPTOMATIC_DAYS)
        # Residual cough/fatigue runs until the 14-day post-onset window ends;
        # it never extends the acute burden, only the mild recovering phase.
        recovering_days = max(
            FLU_RECOVERING_DAYS[0],
            FLU_RESIDUAL_WINDOW_DAYS - incubation_days - symptomatic_days,
        )
        durations = {
            "incubating": incubation_days * GAME_DAY_SECONDS,
            "symptomatic": symptomatic_days * GAME_DAY_SECONDS,
            "recovering": recovering_days * GAME_DAY_SECONDS,
        }
        # Deterministic typical-fever vs mild/non-febrile path (seeded RNG).
        febrile = rng.random() < FLU_FEBRILE_CHANCE
        body.flu = FluCondition(
            phase="incubating",
            phase_elapsed=0.0,
            durations=durations,
            seed=rng.getrandbits(63),
            febrile=febrile,
        )
        return True

    def _end_phase(self, body: BodyState) -> None:
        flu = body.flu
        if flu is None:
            return
        duration = flu.phase_duration()
        overflow = flu.phase_elapsed - duration
        if overflow < 0:
            overflow = 0.0
        if flu.phase == "incubating":
            flu.phase = "symptomatic"
            flu.phase_elapsed = overflow
        elif flu.phase == "symptomatic":
            flu.phase = "recovering"
            flu.phase_elapsed = overflow
        else:
            body.flu = None
            body.susceptibility = 0.0

    def _advance_one(
        self,
        actor_id: str,
        body: BodyState,
        seconds: float,
        environment: BodyEnvironment,
    ) -> None:
        remaining = seconds
        # Guard against pathological float loops while phases keep completing.
        for _ in range(10000):
            if remaining <= 0:
                break
            flu = body.flu
            if flu is not None:
                left = flu.phase_duration() - flu.phase_elapsed
                if left <= 1e-9:
                    self._end_phase(body)
                    continue
                step = remaining if remaining < left else left
            else:
                step = remaining
            _advance_chunk(
                body, step, environment, flu.phase if flu is not None else None
            )
            if body.flu is not None:
                body.flu.phase_elapsed += step
                if body.flu.phase_elapsed >= body.flu.phase_duration() - 1e-9:
                    self._end_phase(body)
            else:
                accumulate_susceptibility(body, step, environment)
                if body.susceptibility >= FLU_EXPOSURE_THRESHOLD - 1e-12:
                    self._roll_flu(actor_id, body)
            remaining -= step

    def advance(
        self,
        now: float,
        active_actor_ids: Iterable[str],
        environments: Mapping[str, BodyEnvironment] | None = None,
    ) -> int:
        """Advance active actors to *now*; freeze everybody else.

        Returns the number of actors whose persisted body state changed.
        Actors not present in *active_actor_ids* keep their values and have
        their runtime anchor cleared.  An actor that has just become active
        (no anchor) simply establishes a new anchor and advances nothing, so
        elapsed hidden/offline wall time is never caught up.
        """
        current = _finite_number(now, "now")
        active = set(active_actor_ids)
        environments = environments or {}
        changed = 0
        for actor_id, body in self._bodies.items():
            if actor_id not in active:
                body.anchor = None
                continue
            anchor = body.anchor
            if anchor is None:
                body.anchor = current
                continue
            body.anchor = current
            seconds = current - anchor
            if not math.isfinite(seconds) or seconds <= 0:
                continue
            before = body.signature()
            environment = environments.get(actor_id)
            if environment is None:
                environment = BodyEnvironment()
            self._advance_one(actor_id, body, seconds, environment)
            if body.signature() != before:
                changed += 1
        return changed

    # -------------------------------------------------------------- persistence

    def to_payload(self, actor_ids: Iterable[str]) -> dict[str, Any]:
        return {
            actor_id: self.require(actor_id).to_payload()
            for actor_id in actor_ids
        }

    @classmethod
    def from_payload(
        cls,
        payload: Any,
        actor_ids: Iterable[str],
        *,
        seed: str = "",
        rng_factory: Callable[[str], random.Random] | None = None,
    ) -> "BodyStore":
        """Load the required body map for exactly the current actor ids."""
        ids = list(actor_ids)
        if not isinstance(payload, Mapping):
            raise ValueError("bodies must be an object")
        missing = [actor_id for actor_id in ids if actor_id not in payload]
        unknown = sorted(set(payload) - set(ids))
        if missing:
            raise ValueError(f"bodies missing actor entries: {', '.join(missing)}")
        if unknown:
            raise ValueError(f"bodies contain unknown actors: {', '.join(unknown)}")
        bodies: dict[str, BodyState] = {}
        for actor_id in ids:
            bodies[actor_id] = BodyState.from_payload(payload[actor_id])
        return cls(seed, bodies, rng_factory)


__all__ = [
    "BODY_TEMPERATURE_MAX_C",
    "BODY_TEMPERATURE_MIN_C",
    "BodyEnvironment",
    "BodyState",
    "BodyStore",
    "COLD_TERRAIN_KEYS",
    "DAMP_TERRAIN_KEYS",
    "FLU_FEBRILE_CHANCE",
    "FLU_FEBRILE_SYMPTOMS",
    "FLU_NONFEBRILE_SYMPTOMS",
    "FLU_DEFAULT_INCUBATION_SECONDS",
    "FLU_DEFAULT_RECOVERING_SECONDS",
    "FLU_DEFAULT_SYMPTOMATIC_SECONDS",
    "FLU_EXPOSURE_THRESHOLD",
    "FLU_INCUBATION_DAYS",
    "FLU_INFECTION_CHANCE",
    "FLU_KEY",
    "FLU_NAME",
    "FLU_PHASES",
    "FLU_RECOVERING_DAYS",
    "FLU_SYMPTOMATIC_DAYS",
    "FLU_SYMPTOMS",
    "FluCondition",
    "GAME_DAY_SECONDS",
    "GAME_HOUR_SECONDS",
    "HYPERTHERMIA_THRESHOLD_C",
    "HYPOTHERMIA_THRESHOLD_C",
    "HYDRATION_MAX",
    "NEED_KEYS",
    "NORMAL_BODY_TEMPERATURE_C",
    "RESERVE_MAX",
    "REST_ENERGY_DECAY_MULTIPLIER",
    "REST_ENERGY_RECOVERY_MULTIPLIER",
    "REST_MORALE_RECOVERY_MULTIPLIER",
    "REST_STRAIN_RECOVERY_MULTIPLIER",
    "SNOW_TERRAIN_KEYS",
    "SLEEP_DEBT_MAX_HOURS",
    "SLEEP_ENERGY_RECOVERY_PER_HOUR",
    "SLEEP_MIN_GAME_HOURS",
    "WET_TERRAIN_KEYS",
    "advance_body_state",
    "effective_move_steps",
    "flu_symptoms",
    "hypothermia_stage",
    "move_effort_multiplier",
    "move_step_factor",
    "sleep_minimum_message",
    "sleep_quality",
]
