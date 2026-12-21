"""P2 regional ecology manager: carrying capacity, forage, interest and agents.

This module is the P2 layer between P1's declarative core and the game world.
It owns:

* deterministic regional state for local (256x256) and macro (1024x1024)
  regions, derived from the world seed and region coordinates;
* finite forage fields with P0's aggregate logistic regeneration and a
  consumption hook for P5;
* regional population targets derived from forage production / prey
  production (never a fixed per-chunk or per-region quota);
* active-interest TTL/union and a deterministic cap on active local regions;
* the projection of region-owned individual agents into the existing
  ``creatures`` payload shape.

P4 (food-web sampling) can replace/extend the species-pool selection and
carrying-capacity inputs here.  P5 (agent energy, feeding, reproduction) can
consume :class:`ForageField` through :meth:`EcologyManager.consume_forage`
and replace the regional population targets with per-agent state.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..creatures import (
    CREATURE_VARIANTS,
    FACINGS,
    Creature,
    CreatureAgentPool,
    MovementTraits,
)
from ..terrain import chunk_key, parse_chunk_key
from ..terrain.root.derive import SeedTree
from .core.region import (
    SCALE_LOCAL,
    SCALE_MACRO,
    RegionKey,
    RegionRandom,
)
from .core.registry import EcologyRegistry
from .defaults import DEFAULT_ECOLOGY_REGISTRY, species_traits
from .forage import ForageField
from .interest import (
    DEFAULT_INTEREST_TTL_SECONDS,
    DEFAULT_MAX_ACTIVE_LOCAL_REGIONS,
    InterestTracker,
)
from .resources import RegionLandEstimator
from .traits import ForageTraits, PopulationTraits

ECOLOGY_VERSION = 1
#: Maximum placement attempts before falling back to the region land anchor.
MAX_AGENT_PLACEMENT_ATTEMPTS = 8


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


@dataclass(slots=True)
class EcologyConfig:
    """Runtime P2 configuration (all values are configurable)."""

    interest_ttl_seconds: float = DEFAULT_INTEREST_TTL_SECONDS
    max_active_local_regions: int = DEFAULT_MAX_ACTIVE_LOCAL_REGIONS
    local_land_sample_side: int = 4
    macro_land_sample_side: int = 6
    seconds_per_day: float = 86400.0

    def __post_init__(self) -> None:
        self.interest_ttl_seconds = _finite_number(
            self.interest_ttl_seconds, "interest_ttl_seconds"
        )
        if self.interest_ttl_seconds <= 0.0:
            raise ValueError("interest_ttl_seconds must be positive")
        self.max_active_local_regions = _positive_int(
            self.max_active_local_regions, "max_active_local_regions"
        )
        self.local_land_sample_side = _positive_int(
            self.local_land_sample_side, "local_land_sample_side"
        )
        self.macro_land_sample_side = _positive_int(
            self.macro_land_sample_side, "macro_land_sample_side"
        )
        self.seconds_per_day = _finite_number(
            self.seconds_per_day, "seconds_per_day"
        )
        if self.seconds_per_day <= 0.0:
            raise ValueError("seconds_per_day must be positive")


@dataclass(slots=True)
class RegionState:
    """Persisted state for one local or macro region."""

    key: RegionKey
    forage: dict[str, ForageField]
    populations: dict[str, int]
    agents: CreatureAgentPool | None
    last_update_at: float
    #: Macro regions only: species key -> local region hosting its projected agents.
    home_local: dict[str, RegionKey] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "x": self.key.x,
            "y": self.key.y,
            "forage": {
                key: self.forage[key].to_payload()
                for key in sorted(self.forage)
            },
            "populations": {
                key: int(self.populations[key])
                for key in sorted(self.populations)
            },
        }
        if self.agents is not None:
            payload["agents"] = self.agents.to_list()
        if self.home_local:
            payload["homeLocal"] = {
                key: chunk_key(value.x, value.y)
                for key, value in sorted(self.home_local.items())
            }
        return payload


@dataclass(frozen=True, slots=True)
class EcologyTickOutcome:
    """Summary of one active-region ecology tick."""

    creatures_changed: int = 0
    creatures_moved: int = 0
    generated_chunks: int = 0
    forage_changed: int = 0
    active_regions: int = 0
    regions_advanced: int = 0
    state_changed: bool = False


class EcologyManager:
    """Owns regional ecology state and active-interest simulation."""

    def __init__(
        self,
        world: Any,
        *,
        registry: EcologyRegistry | None = None,
        config: EcologyConfig | Mapping[str, Any] | None = None,
        clock: Callable[[], float] | None = None,
        state: Mapping[str, Any] | None = None,
    ) -> None:
        self._world = world
        self._registry = registry if registry is not None else DEFAULT_ECOLOGY_REGISTRY
        if not isinstance(self._registry, EcologyRegistry):
            raise TypeError("registry must be an EcologyRegistry")
        if config is None:
            self._config = EcologyConfig()
        elif isinstance(config, EcologyConfig):
            self._config = config
        elif isinstance(config, Mapping):
            self._config = EcologyConfig(**dict(config))
        else:
            raise TypeError("config must be an EcologyConfig, mapping or None")
        if clock is None:
            self._clock: Callable[[], float] = time.time
        else:
            if not callable(clock):
                raise TypeError("ecology clock must be callable")
            self._clock = clock
        self._interest = InterestTracker(
            ttl_seconds=self._config.interest_ttl_seconds,
            max_active_local_regions=self._config.max_active_local_regions,
        )
        self._seed_tree: SeedTree = world._seed_tree
        chunks = world.chunk_manager
        self._estimator = RegionLandEstimator(
            self._seed_tree, chunks.field_model.elevation
        )
        # Trait tables are built once from the data-driven registry.
        self._producers: dict[str, ForageTraits] = {}
        self._consumers: dict[str, PopulationTraits] = {}
        self._movement: dict[str, MovementTraits] = {}
        self._consumer_kinds: dict[str, str] = {}
        for module in self._registry.species_modules:
            spec = module.spec
            forage, population, movement = species_traits(module)
            if forage is not None:
                if not isinstance(forage, ForageTraits):
                    raise TypeError(f"species {spec.key!r} forage traits are invalid")
                self._producers[spec.key] = forage
            if population is not None:
                if not isinstance(population, PopulationTraits):
                    raise TypeError(
                        f"species {spec.key!r} population traits are invalid"
                    )
                self._consumers[spec.key] = population
                self._consumer_kinds[spec.key] = spec.render_key
                if movement is not None:
                    if not isinstance(movement, MovementTraits):
                        raise TypeError(
                            f"species {spec.key!r} movement traits are invalid"
                        )
                    self._movement[spec.render_key] = movement
        for key, traits in self._consumers.items():
            if traits.forage_species is not None and traits.forage_species not in self._producers:
                raise ValueError(
                    f"species {key!r} references unknown forage producer "
                    f"{traits.forage_species!r}"
                )
            if traits.prey_species is not None:
                prey = self._consumers.get(traits.prey_species)
                if prey is None or prey.forage_species is None:
                    raise ValueError(
                        f"species {key!r} references prey {traits.prey_species!r} "
                        "without forage population traits"
                    )
            if key not in self._consumer_kinds:
                raise ValueError(f"species {key!r} has no render kind")
            if self._consumer_kinds[key] not in self._movement:
                raise ValueError(
                    f"species {key!r} needs movement traits for render kind "
                    f"{self._consumer_kinds[key]!r}"
                )
        self._local_states: dict[RegionKey, RegionState] = {}
        self._macro_states: dict[RegionKey, RegionState] = {}
        # Runtime-only: regions that were active at the previous tick.  Used
        # to reset agent catch-up on activation without mutating state on a
        # read-only view/observe registration.
        self._last_active_keys: set[RegionKey] = set()
        if state is not None:
            self._load(state)

    # -------------------------------------------------------------- configuration / access

    @property
    def registry(self) -> EcologyRegistry:
        return self._registry

    @property
    def config(self) -> EcologyConfig:
        return self._config

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @clock.setter
    def clock(self, value: Callable[[], float]) -> None:
        if not callable(value):
            raise TypeError("ecology clock must be callable")
        self._clock = value

    def now(self) -> float:
        return float(self._clock())

    @property
    def interest_ttl_seconds(self) -> float:
        return self._interest.ttl_seconds

    @interest_ttl_seconds.setter
    def interest_ttl_seconds(self, value: object) -> None:
        self._interest.ttl_seconds = value
        self._config.interest_ttl_seconds = float(value)

    @property
    def max_active_local_regions(self) -> int:
        return self._interest.max_active_local_regions

    @max_active_local_regions.setter
    def max_active_local_regions(self, value: object) -> None:
        self._interest.max_active_local_regions = value
        self._config.max_active_local_regions = int(value)

    @property
    def local_land_sample_side(self) -> int:
        return self._config.local_land_sample_side

    @local_land_sample_side.setter
    def local_land_sample_side(self, value: object) -> None:
        self._config.local_land_sample_side = _positive_int(
            value, "local_land_sample_side"
        )

    @property
    def macro_land_sample_side(self) -> int:
        return self._config.macro_land_sample_side

    @macro_land_sample_side.setter
    def macro_land_sample_side(self, value: object) -> None:
        self._config.macro_land_sample_side = _positive_int(
            value, "macro_land_sample_side"
        )

    def active_local_regions(self, now: float | None = None) -> tuple[RegionKey, ...]:
        current = self.now() if now is None else _finite_number(now, "now")
        return self._interest.active_keys(current)

    def local_states(self) -> tuple[RegionState, ...]:
        return tuple(
            self._local_states[key] for key in sorted(self._local_states, key=self._key_order)
        )

    def macro_states(self) -> tuple[RegionState, ...]:
        return tuple(
            self._macro_states[key] for key in sorted(self._macro_states, key=self._key_order)
        )

    @staticmethod
    def _key_order(key: RegionKey) -> tuple[int, int]:
        return (key.x, key.y)

    # -------------------------------------------------------------- estimator helpers

    def land_fraction(self, region: RegionKey) -> float:
        side = (
            self._config.local_land_sample_side
            if region.scale == SCALE_LOCAL
            else self._config.macro_land_sample_side
        )
        return self._estimator.land_fraction(region, side)

    def carrying_capacity(self, region: RegionKey, species_key: str) -> float:
        current = self.now()
        state = self._ensure_state_for_region(region, current)
        return self._population_capacity(state, species_key)

    def population_target(self, region: RegionKey, species_key: str) -> int:
        current = self.now()
        state = self._ensure_state_for_region(region, current)
        return int(state.populations.get(species_key, 0))

    def region_state(self, region: RegionKey, *, now: float | None = None) -> RegionState:
        current = self.now() if now is None else _finite_number(now, "now")
        return self._ensure_state_for_region(region, current)

    def forage_field(
        self, region: RegionKey, forage_key: str, *, now: float | None = None
    ) -> ForageField:
        state = self.region_state(region, now=now)
        try:
            return state.forage[forage_key]
        except KeyError as error:
            raise ValueError(f"unknown forage field {forage_key!r}") from error

    def consume_forage(
        self,
        region: RegionKey,
        forage_key: str,
        amount: float,
        *,
        now: float | None = None,
    ) -> float:
        field_value = self.forage_field(region, forage_key, now=now)
        return field_value.consume(amount)

    # -------------------------------------------------------------- state creation

    def _new_forage_fields(self, region: RegionKey, land_fraction: float) -> dict[str, ForageField]:
        area = float(region.size * region.size)
        fields: dict[str, ForageField] = {}
        for key in sorted(self._producers):
            traits = self._producers[key]
            g_max = area * max(0.0, min(1.0, land_fraction)) * traits.land_cover * traits.max_biomass_per_cell
            fields[key] = ForageField(
                key=key,
                g_max=g_max,
                biomass=g_max * traits.initial_fraction,
                regeneration_rate=traits.regeneration_rate,
            )
        return fields

    def _forage_capacity(
        self,
        field_value: ForageField,
        producer_traits: ForageTraits,
        consumer_traits: PopulationTraits,
    ) -> float:
        if field_value.g_max <= 0.0 or consumer_traits.daily_demand <= 0.0:
            return 0.0
        production = field_value.g_max * producer_traits.regeneration_rate
        return production * consumer_traits.efficiency / consumer_traits.daily_demand

    def _population_capacity(self, state: RegionState, species_key: str) -> float:
        try:
            traits = self._consumers[species_key]
        except KeyError as error:
            raise ValueError(f"unknown consumer species {species_key!r}") from error
        if traits.forage_species is not None:
            producer = self._producers.get(traits.forage_species)
            field_value = state.forage.get(traits.forage_species)
            if producer is None or field_value is None:
                return 0.0
            return self._forage_capacity(field_value, producer, traits)
        prey_key = traits.prey_species
        prey_traits = self._consumers.get(prey_key) if prey_key else None
        if prey_traits is None or prey_traits.forage_species is None:
            return 0.0
        producer = self._producers.get(prey_traits.forage_species)
        field_value = state.forage.get(prey_traits.forage_species)
        if producer is None or field_value is None:
            return 0.0
        prey_capacity = self._forage_capacity(field_value, producer, prey_traits)
        prey_production = prey_capacity * prey_traits.turnover_rate
        if traits.daily_demand <= 0.0:
            return 0.0
        return prey_production * traits.efficiency / traits.daily_demand

    def _target_units(
        self,
        state: RegionState,
        region: RegionKey,
        species_key: str,
        capacity: float,
    ) -> int:
        traits = self._consumers[species_key]
        rng = RegionRandom(self._seed_tree, region)
        occupancy_roll = rng.unit(
            "ecology-p2/population/occupancy", _species_salt(species_key)
        )
        rounding_roll = rng.unit(
            "ecology-p2/population/rounding", _species_salt(species_key)
        )
        fraction = traits.occupancy_min + (
            traits.occupancy_max - traits.occupancy_min
        ) * occupancy_roll
        expected = max(0.0, float(capacity)) * fraction
        return max(0, int(expected + rounding_roll)) if expected > 0.0 else 0

    def _compute_populations(
        self,
        state: RegionState,
        region: RegionKey,
        land_anchor: tuple[int, int] | None,
    ) -> None:
        for species_key in sorted(self._consumers):
            traits = self._consumers[species_key]
            if traits.region_scale != region.scale:
                continue
            capacity = self._population_capacity(state, species_key)
            target = self._target_units(state, region, species_key, capacity)
            state.populations[species_key] = target
            if region.scale == SCALE_MACRO and target > 0:
                anchor = land_anchor
                if anchor is None:
                    anchor = region.origin
                state.home_local[species_key] = RegionKey.local(anchor[0], anchor[1])

    def _ensure_state_for_region(self, region: RegionKey, now: float) -> RegionState:
        if not isinstance(region, RegionKey):
            raise TypeError("region must be a RegionKey")
        if region.scale == SCALE_LOCAL:
            return self._ensure_local_state(region, now)
        return self._ensure_macro_state(region, now)

    def _ensure_macro_state(self, region: RegionKey, now: float) -> RegionState:
        state = self._macro_states.get(region)
        if state is not None:
            return state
        estimate = self._estimator.land_estimate(
            region, self._config.macro_land_sample_side
        )
        state = RegionState(
            key=region,
            forage=self._new_forage_fields(region, estimate.land_fraction),
            populations={},
            agents=None,
            last_update_at=now,
        )
        self._macro_states[region] = state
        self._compute_populations(state, region, estimate.anchor)
        return state

    def _ensure_local_state(self, region: RegionKey, now: float) -> RegionState:
        state = self._local_states.get(region)
        if state is not None:
            return state
        estimate = self._estimator.land_estimate(
            region, self._config.local_land_sample_side
        )
        agents = CreatureAgentPool(self._seed_tree, self._movement)
        state = RegionState(
            key=region,
            forage=self._new_forage_fields(region, estimate.land_fraction),
            populations={},
            agents=agents,
            last_update_at=now,
        )
        self._local_states[region] = state
        self._compute_populations(state, region, estimate.anchor)
        used_cells: set[tuple[int, int]] = set()
        for species_key in sorted(self._consumers):
            traits = self._consumers[species_key]
            if traits.region_scale != SCALE_LOCAL:
                continue
            units = int(state.populations.get(species_key, 0))
            if units > 0:
                self._create_agents(
                    state,
                    region,
                    species_key,
                    units,
                    estimate.anchor,
                    used_cells,
                )
        # Macro-region predators project their individuals into one host local
        # region (P8 will add migration/offline macro handling).
        macro_key = RegionKey.macro(region.origin[0], region.origin[1])
        macro_state = self._ensure_macro_state(macro_key, now)
        for species_key, home in sorted(macro_state.home_local.items()):
            if home != region:
                continue
            units = int(macro_state.populations.get(species_key, 0))
            if units > 0:
                self._create_agents(
                    state,
                    region,
                    species_key,
                    units,
                    estimate.anchor,
                    used_cells,
                )
        return state

    def _place_agent(
        self,
        region: RegionKey,
        species_key: str,
        unit_index: int,
        member_index: int,
        anchor: tuple[int, int] | None,
        used_cells: set[tuple[int, int]],
    ) -> tuple[int, int]:
        rng = RegionRandom(self._seed_tree, region)
        origin_x, origin_y = region.origin
        occupied = set()
        try:
            occupied = self._world._actor_positions()
        except Exception:  # noqa: BLE001 - actor probe is optional for tests
            occupied = set()
        for attempt in range(MAX_AGENT_PLACEMENT_ATTEMPTS):
            x = origin_x + int(
                rng.unit(
                    "ecology-p2/agent/x", _species_salt(species_key), unit_index, member_index, attempt
                )
                * region.size
            )
            y = origin_y + int(
                rng.unit(
                    "ecology-p2/agent/y", _species_salt(species_key), unit_index, member_index, attempt
                )
                * region.size
            )
            x = min(origin_x + region.size - 1, max(origin_x, x))
            y = min(origin_y + region.size - 1, max(origin_y, y))
            cell = (x, y)
            if cell in occupied or cell in used_cells:
                continue
            if self._estimator.is_land(x, y):
                used_cells.add(cell)
                return cell
        if anchor is not None and anchor not in used_cells:
            used_cells.add(anchor)
            return anchor
        fallback = (origin_x + region.size // 2, origin_y + region.size // 2)
        used_cells.add(fallback)
        return fallback

    def _create_agents(
        self,
        state: RegionState,
        region: RegionKey,
        species_key: str,
        units: int,
        anchor: tuple[int, int] | None,
        used_cells: set[tuple[int, int]],
    ) -> None:
        if state.agents is None or units <= 0:
            return
        traits = self._consumers[species_key]
        kind = self._consumer_kinds[species_key]
        rng = RegionRandom(self._seed_tree, region)
        salt = _species_salt(species_key)
        for unit_index in range(units):
            for member_index in range(traits.units_per_individual):
                x, y = self._place_agent(
                    region,
                    species_key,
                    unit_index,
                    member_index,
                    anchor,
                    used_cells,
                )
                variant = int(
                    rng.unit(
                        "ecology-p2/agent/variant", salt, unit_index, member_index
                    )
                    * CREATURE_VARIANTS[kind]
                )
                facing_roll = rng.unit(
                    "ecology-p2/agent/facing", salt, unit_index, member_index
                )
                facing = FACINGS[int(facing_roll * len(FACINGS)) % len(FACINGS)]
                creature = Creature(
                    f"{species_key}:{region.x}:{region.y}:{unit_index}:{member_index}",
                    kind,
                    x,
                    y,
                    variant,
                    facing,
                    next_move_at=0.0,
                    sequence=0,
                )
                state.agents.add(creature)

    # -------------------------------------------------------------- interest / active regions

    def note_interest_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        now: float | None = None,
    ) -> bool:
        """Register a view/observe rectangle; return whether region state changed."""
        current = self.now() if now is None else _finite_number(now, "now")
        keys = self._interest.interest_rect_keys(x0, y0, x1, y1)
        before = set(self._interest.records(current))
        state_changed = False
        for key in keys:
            existed = key in self._local_states
            state = self._ensure_local_state(key, current)
            if not existed:
                state_changed = True
            elif key not in before:
                # Reactivated after freeze/eviction: do not integrate the
                # inactive wall-clock gap into forage.  Agent catch-up is
                # bounded on the first active tick, not here, so a read-only
                # view registration does not mutate agent schedules.
                state.last_update_at = current
                state_changed = True
            if key not in before:
                self._last_active_keys.discard(key)
        self._interest.touch(keys, current)
        return state_changed

    def register_interest_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        now: float | None = None,
    ) -> tuple[RegionKey, ...]:
        """Register interest and return the local regions now active."""
        current = self.now() if now is None else _finite_number(now, "now")
        self.note_interest_rect(x0, y0, x1, y1, now=current)
        return self._interest.active_keys(current)

    # -------------------------------------------------------------- tick

    def advance(
        self,
        now: float,
        probe: Callable[[int, int], tuple[bool, bool]],
    ) -> EcologyTickOutcome:
        """Advance only the currently active local regions."""
        current = _finite_number(now, "now")
        active = self._interest.active_keys(current)
        active_set = set(active)
        self._last_active_keys &= active_set
        newly_active = active_set - self._last_active_keys
        creatures_changed = 0
        creatures_moved = 0
        generated = 0
        forage_changed = 0
        regions_advanced = 0
        for key in active:
            state = self._local_states.get(key)
            if state is None:
                state = self._ensure_local_state(key, current)
            if key in newly_active and state.agents is not None:
                # Bound catch-up for a region that just became active again;
                # the frozen gap must not turn into a burst of agent moves.
                state.agents.reduce_backlog(current)
            delta = current - state.last_update_at
            days = 0.0 if delta <= 0.0 else delta / self._config.seconds_per_day
            if days > 0.0:
                for forage_key in sorted(state.forage):
                    field_value = state.forage[forage_key]
                    if field_value.regrow(days) != 0.0:
                        forage_changed += 1
            state.last_update_at = current
            regions_advanced += 1
            if state.agents is not None:
                outcome = state.agents.advance(current, probe)
                creatures_changed += outcome.changed
                creatures_moved += outcome.moved
                generated += outcome.generated
        self._last_active_keys = active_set
        return EcologyTickOutcome(
            creatures_changed=creatures_changed,
            creatures_moved=creatures_moved,
            generated_chunks=generated,
            forage_changed=forage_changed,
            active_regions=len(active),
            regions_advanced=regions_advanced,
            state_changed=regions_advanced > 0,
        )

    # -------------------------------------------------------------- projection

    @property
    def creatures(self) -> tuple[Creature, ...]:
        collected: list[Creature] = []
        for key in sorted(self._local_states, key=self._key_order):
            state = self._local_states[key]
            if state.agents is not None:
                collected.extend(state.agents.creatures)
        collected.sort(key=lambda creature: creature.creature_id)
        return tuple(collected)

    def get(self, creature_id: str) -> Creature | None:
        for state in self._local_states.values():
            if state.agents is not None:
                found = state.agents.get(creature_id)
                if found is not None:
                    return found
        return None

    def at(self, x: int, y: int) -> tuple[Creature, ...]:
        collected: list[Creature] = []
        for state in self._local_states.values():
            if state.agents is not None:
                collected.extend(state.agents.at(x, y))
        collected.sort(key=lambda creature: creature.creature_id)
        return tuple(collected)

    def creatures_in_rect(
        self, x0: int, y0: int, x1: int, y1: int
    ) -> list[Creature]:
        collected: list[Creature] = []
        for state in self._local_states.values():
            if state.agents is not None:
                collected.extend(state.agents.in_rect(x0, y0, x1, y1))
        collected.sort(key=lambda creature: creature.creature_id)
        return collected

    # -------------------------------------------------------------- persistence

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": ECOLOGY_VERSION,
            "local": [
                self._local_states[key].to_payload()
                for key in sorted(self._local_states, key=self._key_order)
            ],
            "macro": [
                self._macro_states[key].to_payload()
                for key in sorted(self._macro_states, key=self._key_order)
            ],
        }

    def _load(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("ecology state must be an object")
        version = state.get("version")
        if isinstance(version, bool) or version != ECOLOGY_VERSION:
            raise ValueError(
                f"unsupported ecology version {version!r}; current is {ECOLOGY_VERSION}"
            )
        raw_local = state.get("local", [])
        raw_macro = state.get("macro", [])
        if not isinstance(raw_local, list) or not isinstance(raw_macro, list):
            raise ValueError("ecology local/macro must be lists")
        for entry in raw_local:
            region_state = self._load_region_state(entry, SCALE_LOCAL)
            if region_state.key in self._local_states:
                raise ValueError(f"duplicate local ecology region {region_state.key!r}")
            self._local_states[region_state.key] = region_state
        for entry in raw_macro:
            region_state = self._load_region_state(entry, SCALE_MACRO)
            if region_state.key in self._macro_states:
                raise ValueError(f"duplicate macro ecology region {region_state.key!r}")
            self._macro_states[region_state.key] = region_state

    def _load_region_state(self, entry: Any, scale: str) -> RegionState:
        if not isinstance(entry, Mapping):
            raise ValueError("ecology region entry must be an object")
        x = entry.get("x")
        y = entry.get("y")
        if isinstance(x, bool) or not isinstance(x, int):
            raise ValueError("ecology region x must be an integer")
        if isinstance(y, bool) or not isinstance(y, int):
            raise ValueError("ecology region y must be an integer")
        key = RegionKey(scale, x, y)
        raw_forage = entry.get("forage", {})
        if not isinstance(raw_forage, Mapping):
            raise ValueError(f"ecology region {key!r} forage must be an object")
        forage: dict[str, ForageField] = {}
        for forage_key, payload in raw_forage.items():
            if not isinstance(forage_key, str) or not forage_key:
                raise ValueError("ecology forage keys must be non-empty strings")
            default_rate = (
                self._producers.get(forage_key).regeneration_rate
                if forage_key in self._producers
                else 0.0
            )
            forage[forage_key] = ForageField.from_payload(
                forage_key, payload, default_regeneration_rate=default_rate
            )
        raw_populations = entry.get("populations", {})
        if not isinstance(raw_populations, Mapping):
            raise ValueError(f"ecology region {key!r} populations must be an object")
        populations: dict[str, int] = {}
        for species_key, value in raw_populations.items():
            if not isinstance(species_key, str) or not species_key:
                raise ValueError("ecology population keys must be non-empty strings")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(
                    f"ecology population {species_key!r} must be a non-negative integer"
                )
            populations[species_key] = value
        raw_updated = entry.get("updatedAt", 0.0)
        updated_at = _finite_number(raw_updated, "ecology updatedAt")
        agents: CreatureAgentPool | None = None
        if scale == SCALE_LOCAL:
            raw_agents = entry.get("agents", [])
            if not isinstance(raw_agents, list):
                raise ValueError(f"ecology region {key!r} agents must be a list")
            agents = CreatureAgentPool.from_list(
                self._seed_tree, self._movement, raw_agents
            )
        home_local: dict[str, RegionKey] = {}
        raw_home = entry.get("homeLocal", {})
        if not isinstance(raw_home, Mapping):
            raise ValueError(f"ecology region {key!r} homeLocal must be an object")
        for species_key, value in raw_home.items():
            if not isinstance(species_key, str) or not species_key:
                raise ValueError("ecology homeLocal keys must be non-empty strings")
            try:
                home_x, home_y = parse_chunk_key(value)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid ecology homeLocal {value!r} for {species_key!r}"
                ) from error
            home_local[species_key] = RegionKey("local", home_x, home_y)
        return RegionState(
            key=key,
            forage=forage,
            populations=populations,
            agents=agents,
            last_update_at=updated_at,
            home_local=home_local,
        )


def _species_salt(species_key: str) -> int:
    """Stable 31-bit-ish salt for RegionRandom stream parts."""
    value = 2166136261
    for character in species_key:
        value ^= ord(character)
        value = (value * 16777619) & 0xFFFFFFFF
    return value


__all__ = [
    "ECOLOGY_VERSION",
    "EcologyConfig",
    "EcologyManager",
    "EcologyTickOutcome",
    "RegionState",
]
