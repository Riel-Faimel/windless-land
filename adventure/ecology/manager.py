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
from dataclasses import dataclass, field, replace
from typing import Any

from ..creatures import (
    CREATURE_VARIANTS,
    FACING_DELTAS,
    FACINGS,
    Creature,
    CreatureAgentPool,
    MovementTraits,
)
from ..native import life as native_life
from ..seeds import seed_value
from ..terrain import chunk_key, parse_chunk_key
from ..terrain.root.derive import SeedTree, unit_from_seed
from .core.region import (
    LOCAL_REGION_SIZE,
    MACRO_REGION_SIZE,
    SCALE_LOCAL,
    SCALE_MACRO,
    RegionKey,
    RegionRandom,
)
from .core.registry import EcologyRegistry
from .core.spec import SpeciesSpec
from .defaults import (
    DEFAULT_ECOLOGY_REGISTRY,
    flock_traits,
    life_history_traits,
    species_traits,
)
from .foodweb import (
    FoodWeb,
    FoodWebConfig,
    RegionHabitat,
    sample_food_web,
)
from .forage import ForageField
from .interest import (
    DEFAULT_INTEREST_TTL_SECONDS,
    DEFAULT_MAX_ACTIVE_LOCAL_REGIONS,
    InterestTracker,
)
from .lifecycle import (
    gene_value,
    inherit_genes,
    initial_gene_values,
    validate_gene_values,
)
from .resources import RegionLandEstimator
from .traits import FlockTraits, ForageTraits, LifeHistoryTraits, PopulationTraits

#: P8 adds updatedAt/interest/migration cooldown; older v1-v4 saves migrate.
ECOLOGY_VERSION = 5
SUPPORTED_ECOLOGY_VERSIONS = (1, 2, 3, 4, 5)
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
    #: Optional P4 sampler settings for newly created regions.
    food_web_config: FoodWebConfig | None = None
    #: P8: inactive-region coarse catch-up is lazy, bounded and deterministic.
    offline_agent_budget: int = 128
    offline_max_births_per_region: int = 16
    offline_max_predation_kills_per_region: int = 8
    #: P8: one macro fox migration attempt per macro at most this often.
    predator_migration_cooldown_seconds: float = 1800.0

    def __post_init__(self) -> None:
        self.interest_ttl_seconds = _finite_number(
            self.interest_ttl_seconds, "interest_ttl_seconds"
        )
        if self.interest_ttl_seconds <= 0.0:
            raise ValueError("interest_ttl_seconds must be positive")
        if isinstance(self.food_web_config, Mapping):
            self.food_web_config = FoodWebConfig(**dict(self.food_web_config))
        elif self.food_web_config is not None and not isinstance(
            self.food_web_config, FoodWebConfig
        ):
            raise TypeError("food_web_config must be a FoodWebConfig or mapping")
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
        self.offline_agent_budget = _positive_int(
            self.offline_agent_budget, "offline_agent_budget"
        )
        self.offline_max_births_per_region = _positive_int(
            self.offline_max_births_per_region,
            "offline_max_births_per_region",
        )
        self.offline_max_predation_kills_per_region = _positive_int(
            self.offline_max_predation_kills_per_region,
            "offline_max_predation_kills_per_region",
        )
        self.predator_migration_cooldown_seconds = _finite_number(
            self.predator_migration_cooldown_seconds,
            "predator_migration_cooldown_seconds",
        )
        if self.predator_migration_cooldown_seconds < 0.0:
            raise ValueError(
                "predator_migration_cooldown_seconds must be non-negative"
            )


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
    #: P4b: the persisted regional food web (None only for legacy P2 regions).
    food_web: FoodWeb | None = None
    #: Runtime-only habitat estimate used to sample the web (never re-sampled).
    habitat: RegionHabitat | None = None
    #: P8 macro species -> wall-clock before the next migration attempt.
    migration_cooldown: dict[str, float] = field(default_factory=dict)
    #: Runtime-only: True once a real tick/catch-up or a v5 payload supplies
    #: the updatedAt clock.  New view-created regions stay unsaved-timestamp
    #: until their first tick, preserving pre-P8 seed determinism of reads.
    has_offline_timestamp: bool = False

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
        if self.has_offline_timestamp:
            payload["updatedAt"] = self.last_update_at
        if self.migration_cooldown:
            payload["migrationCooldown"] = {
                key: float(self.migration_cooldown[key])
                for key in sorted(self.migration_cooldown)
            }
        if self.food_web is not None:
            payload["foodWeb"] = self.food_web.to_payload()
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
    creatures_born: int = 0
    creatures_died: int = 0
    predation_kills: int = 0
    #: P8 lazy offline catch-up and macro-predator migration counters.
    offline_regions_advanced: int = 0
    offline_agent_steps: int = 0
    offline_births: int = 0
    offline_deaths: int = 0
    offline_predation_kills: int = 0
    predator_migrations: int = 0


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
            self._seed_tree,
            chunks.field_model.elevation,
            chunks.field_model.climate,
        )
        # Trait tables are built once from the data-driven registry.
        self._producers: dict[str, ForageTraits] = {}
        self._consumers: dict[str, PopulationTraits] = {}
        self._movement: dict[str, MovementTraits] = {}
        self._consumer_kinds: dict[str, str] = {}
        self._species_specs: dict[str, SpeciesSpec] = {}
        self._life: dict[str, LifeHistoryTraits] = {}
        self._flock: dict[str, FlockTraits] = {}
        for module in self._registry.species_modules:
            spec = module.spec
            self._species_specs[spec.key] = spec
            forage, population, movement = species_traits(module)
            life = life_history_traits(module)
            flock = flock_traits(module)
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
            if life is not None:
                if not isinstance(life, LifeHistoryTraits):
                    raise TypeError(
                        f"species {spec.key!r} life_history traits are invalid"
                    )
                if spec.role != "consumer" or spec.representation != "agent":
                    raise ValueError(
                        f"species {spec.key!r} with life_history must be a consumer agent"
                    )
                if population is None:
                    raise ValueError(
                        f"species {spec.key!r} with life_history needs population traits"
                    )
                if spec.energy is None or spec.reproduction is None:
                    raise ValueError(
                        f"species {spec.key!r} with life_history needs "
                        "EnergySpec and ReproductionSpec"
                    )
                self._life[spec.key] = life
            if flock is not None:
                if not isinstance(flock, FlockTraits):
                    raise TypeError(
                        f"species {spec.key!r} flock traits are invalid"
                    )
                if spec.key not in self._life:
                    raise ValueError(
                        f"species {spec.key!r} with flock traits needs life_history"
                    )
                self._flock[spec.key] = flock
        # Movement profiles fall back to the built-in render kinds so a save
        # can still load its existing agents under a narrower custom registry.
        for default_module in DEFAULT_ECOLOGY_REGISTRY.species_modules:
            _, _, default_movement = species_traits(default_module)
            if default_movement is not None:
                self._movement.setdefault(
                    default_module.spec.render_key, default_movement
                )
        # P4 scale pools are built from PopulationTraits/forage/prey and diet
        # dependencies; they are fixed for this manager, so adding species to
        # the registry only changes regions created after the change.
        self._scale_registries: dict[str, EcologyRegistry] = {
            SCALE_LOCAL: self._build_scale_registry(SCALE_LOCAL),
            SCALE_MACRO: self._build_scale_registry(SCALE_MACRO),
        }
        self._local_states: dict[RegionKey, RegionState] = {}
        self._macro_states: dict[RegionKey, RegionState] = {}
        # Runtime-only: regions that were active at the previous tick.  Used
        # to reset agent catch-up on activation without mutating state on a
        # read-only view/observe registration.
        self._last_active_keys: set[RegionKey] = set()
        self._seen_active: set[RegionKey] = set()
        # Lifetime P8 debug counters (not part of the save payload).
        self._offline_catchups = 0
        self._offline_agent_steps = 0
        self._offline_births = 0
        self._offline_deaths = 0
        self._offline_predation_kills = 0
        self._predator_migrations = 0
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

    def clear_interest(self, *, now: float | None = None) -> int:
        """Clear persisted local interest records (no simulation mutation)."""
        current = self.now() if now is None else _finite_number(now, "now")
        removed = self._interest.clear()
        self._last_active_keys.clear()
        current  # keep explicit-now validation/order semantics
        return removed

    def debug_summary(self, *, now: float | None = None) -> dict[str, Any]:
        """Read-only P8 diagnostics for UI/server tooling (no HTTP change)."""
        current = self.now() if now is None else _finite_number(now, "now")
        active = set(self._interest.peek_active_keys(current))
        local_keys = set(self._local_states)
        inactive = local_keys - active
        pending = sum(
            1
            for key in inactive
            if self._local_states[key].has_offline_timestamp
            and current > self._local_states[key].last_update_at
        )
        cooldowns = sum(
            1
            for state in self._macro_states.values()
            for until in state.migration_cooldown.values()
            if until > current
        )
        return {
            "version": ECOLOGY_VERSION,
            "knownLocalRegions": len(self._local_states),
            "macroRegions": len(self._macro_states),
            "activeLocalRegions": len(active & local_keys),
            "inactiveLocalRegions": len(inactive),
            "offlinePendingRegions": pending,
            "interestRecords": len(self._interest.peek_records(current)),
            "interestSequence": self._interest.sequence,
            "interestEvictions": self._interest.evictions,
            "offlineCatchups": self._offline_catchups,
            "offlineAgentSteps": self._offline_agent_steps,
            "offlineBirths": self._offline_births,
            "offlineDeaths": self._offline_deaths,
            "offlinePredationKills": self._offline_predation_kills,
            "predatorMigrations": self._predator_migrations,
            "migrationCooldowns": cooldowns,
        }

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

    def _build_scale_registry(self, scale: str) -> EcologyRegistry:
        """Build the data-driven P4 species pool for one region scale.

        Start from consumers whose ``PopulationTraits.region_scale`` matches
        the scale, then close over their forage species, prey species and
        dietary declarations.  No species key is hard-coded here.
        """
        modules = {module.spec.key: module for module in self._registry.species_modules}
        included: set[str] = set()
        for key, module in modules.items():
            population = getattr(module, "population", None)
            if (
                isinstance(population, PopulationTraits)
                and population.region_scale == scale
            ):
                included.add(key)
        changed = True
        while changed:
            changed = False
            for key in sorted(included):
                module = modules[key]
                population = getattr(module, "population", None)
                dependencies: list[str | None] = []
                if isinstance(population, PopulationTraits):
                    dependencies.extend(
                        (population.forage_species, population.prey_species)
                    )
                spec = module.spec
                dependencies.extend(spec.diet_species)
                for dependency in dependencies:
                    if (
                        dependency is not None
                        and dependency in modules
                        and dependency not in included
                    ):
                        included.add(dependency)
                        changed = True
                for tag in spec.diet_tags:
                    for other_key, other in modules.items():
                        if (
                            other_key != key
                            and tag in other.spec.food_tags
                            and other_key not in included
                        ):
                            included.add(other_key)
                            changed = True
        selected = tuple(modules[key] for key in sorted(included))
        return EcologyRegistry(selected, self._registry.behaviors)

    def scale_registry(self, scale: str) -> EcologyRegistry:
        """Return the P4 sampling registry for one region scale."""
        try:
            return self._scale_registries[scale]
        except KeyError as error:
            raise ValueError(f"unknown ecology scale {scale!r}") from error

    def scale_species_keys(self, scale: str) -> tuple[str, ...]:
        return tuple(spec.key for spec in self.scale_registry(scale).species_specs)

    # -------------------------------------------------------------- estimator / food web helpers

    def _habitat_for_region(
        self, region: RegionKey, estimate: Any | None = None
    ) -> RegionHabitat:
        if estimate is None:
            side = (
                self._config.local_land_sample_side
                if region.scale == SCALE_LOCAL
                else self._config.macro_land_sample_side
            )
            estimate = self._estimator.land_estimate(region, side)
        return self._estimator.habitat(region, estimate)

    def _sample_region_food_web(
        self, region: RegionKey, habitat: RegionHabitat
    ) -> FoodWeb:
        registry = self._scale_registries[region.scale]
        return sample_food_web(
            registry,
            region,
            habitat,
            RegionRandom(self._seed_tree, region),
            config=self._config.food_web_config,
        )

    def region_habitat(
        self, region: RegionKey, *, now: float | None = None
    ) -> RegionHabitat:
        """Return the sparse region habitat estimate (P4 input)."""
        state = self.region_state(region, now=now)
        if state.habitat is None:
            state.habitat = self._habitat_for_region(region)
        return state.habitat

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

    def _new_forage_fields(
        self,
        region: RegionKey,
        land_fraction: float,
        food_web: FoodWeb | None = None,
    ) -> dict[str, ForageField]:
        area = float(region.size * region.size)
        allowed = None if food_web is None else set(food_web.species)
        fields: dict[str, ForageField] = {}
        for key in sorted(self._producers):
            if allowed is not None and key not in allowed:
                continue
            traits = self._producers[key]
            g_max = area * max(0.0, min(1.0, land_fraction)) * traits.land_cover * traits.max_biomass_per_cell
            fields[key] = ForageField(
                key=key,
                g_max=g_max,
                biomass=g_max * traits.initial_fraction,
                regeneration_rate=traits.regeneration_rate,
            )
        return fields

    @staticmethod
    def _has_food_link(food_web: FoodWeb | None, prey: str, consumer: str) -> bool:
        """Whether the saved web actually feeds *consumer* from *prey*."""
        if food_web is None:
            return True
        return any(
            link.prey == prey and link.consumer == consumer
            for link in food_web.links
        )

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

    def _population_capacity(
        self,
        state: RegionState,
        species_key: str,
        visiting: set[str] | None = None,
    ) -> float:
        traits = self._consumers.get(species_key)
        if traits is None:
            # A species absent from the active registry/web has no regional
            # carrying capacity (rather than being an error for diagnostics).
            return 0.0
        food_web = state.food_web
        if food_web is not None and species_key not in food_web.species:
            return 0.0
        if visiting is None:
            visiting = set()
        if species_key in visiting:
            return 0.0
        visiting.add(species_key)
        try:
            if traits.forage_species is not None:
                producer = self._producers.get(traits.forage_species)
                field_value = state.forage.get(traits.forage_species)
                if producer is None or field_value is None:
                    return 0.0
                if not self._has_food_link(
                    food_web, traits.forage_species, species_key
                ):
                    return 0.0
                return self._forage_capacity(field_value, producer, traits)
            prey_key = traits.prey_species
            prey_traits = self._consumers.get(prey_key) if prey_key else None
            if prey_traits is None:
                return 0.0
            if food_web is not None and prey_key not in food_web.species:
                return 0.0
            if not self._has_food_link(food_web, prey_key, species_key):
                return 0.0
            prey_capacity = self._population_capacity(state, prey_key, visiting)
            if prey_capacity <= 0.0:
                return 0.0
            prey_production = prey_capacity * prey_traits.turnover_rate
            if traits.daily_demand <= 0.0:
                return 0.0
            return prey_production * traits.efficiency / traits.daily_demand
        finally:
            visiting.discard(species_key)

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
            if state.food_web is not None and species_key not in state.food_web.species:
                # Only consumers present in the sampled regional web exist.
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
            if state.habitat is None:
                state.habitat = self._habitat_for_region(region)
            return state
        estimate = self._estimator.land_estimate(
            region, self._config.macro_land_sample_side
        )
        habitat = self._habitat_for_region(region, estimate)
        food_web = self._sample_region_food_web(region, habitat)
        state = RegionState(
            key=region,
            forage=self._new_forage_fields(
                region, estimate.land_fraction, food_web
            ),
            populations={},
            agents=None,
            last_update_at=now,
            food_web=food_web,
            habitat=habitat,
        )
        self._macro_states[region] = state
        self._compute_populations(state, region, estimate.anchor)
        return state

    def _ensure_local_state(self, region: RegionKey, now: float) -> RegionState:
        state = self._local_states.get(region)
        if state is not None:
            if state.habitat is None:
                state.habitat = self._habitat_for_region(region)
            return state
        estimate = self._estimator.land_estimate(
            region, self._config.local_land_sample_side
        )
        habitat = self._habitat_for_region(region, estimate)
        food_web = self._sample_region_food_web(region, habitat)
        agents = CreatureAgentPool(self._seed_tree, self._movement)
        state = RegionState(
            key=region,
            forage=self._new_forage_fields(
                region, estimate.land_fraction, food_web
            ),
            populations={},
            agents=agents,
            last_update_at=now,
            food_web=food_web,
            habitat=habitat,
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
                    now,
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
                    now,
                )
        # P7: bird target units are pairs; saved ``populations`` now reports
        # live individuals (2 per initial pair), matching rabbit/fox semantics.
        self._sync_life_populations(state, region)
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
        now: float = 0.0,
    ) -> None:
        if state.agents is None or units <= 0:
            return
        traits = self._consumers[species_key]
        kind = self._consumer_kinds[species_key]
        life = self._life.get(species_key)
        spec = self._species_specs.get(species_key)
        # Population targets may exist for custom web species whose render kind
        # has no client projection yet; those stay regional counts for now.
        if kind not in CREATURE_VARIANTS or kind not in self._movement:
            return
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
                creature_id = (
                    f"{species_key}:{region.x}:{region.y}:{unit_index}:{member_index}"
                )
                life_fields: dict[str, Any] = {}
                if life is not None and spec is not None:
                    # Founder lastUpdateAt is deterministic (0) so two worlds
                    # with the same seed are byte-identical before their first
                    # active tick; ticks stamp the real/simulated event time.
                    life_fields = self._initial_life_fields(
                        species_key, creature_id, 0.0
                    )
                    if species_key in self._flock:
                        life_fields.update(
                            self._initial_flock_fields(
                                species_key, region, creature_id,
                                x, y, anchor or (x, y), 0.0,
                            )
                        )
                creature = Creature(
                    creature_id,
                    kind,
                    x,
                    y,
                    variant,
                    facing,
                    next_move_at=0.0,
                    sequence=0,
                    species_key=species_key,
                    **life_fields,
                )
                state.agents.add(creature)

    # -------------------------------------------------------------- P5 life histories

    def _initial_life_fields(
        self, species_key: str, creature_id: str, now: float
    ) -> dict[str, Any]:
        """Deterministic founder/migration state: reserves, age, genes."""
        life = self._life[species_key]
        spec = self._species_specs[species_key]
        energy_spec = spec.energy
        reproduction = spec.reproduction
        if energy_spec is None or reproduction is None:
            raise ValueError(f"life species {species_key!r} lacks energy/reproduction")
        age_roll = unit_from_seed(
            self._seed_tree.derive(
                "ecology-p5/initial-age", seed_value(creature_id)
            )
        )
        fraction = life.initial_age_fraction_min + (
            life.initial_age_fraction_max - life.initial_age_fraction_min
        ) * age_roll
        genes = initial_gene_values(self._seed_tree, spec, creature_id)
        return {
            "energy": energy_spec.max_reserve * life.initial_energy_fraction,
            "age": reproduction.min_age * fraction,
            "genes": genes,
            "next_reproduce_at": 0.0,
            "next_feed_at": 0.0,
            "last_update_at": now,
        }

    def _nearest_land_cell(
        self, region: RegionKey, x: int, y: int
    ) -> tuple[int, int]:
        if self._estimator.is_land(x, y):
            return x, y
        for radius in range(1, 9):
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    if max(abs(dx), abs(dy)) != radius:
                        continue
                    nx, ny = x + dx, y + dy
                    if not (
                        region.origin[0] <= nx < region.origin[0] + region.size
                        and region.origin[1] <= ny < region.origin[1] + region.size
                    ):
                        continue
                    if self._estimator.is_land(nx, ny):
                        return nx, ny
        return region.origin

    def _flock_duration(
        self,
        low: float,
        high: float,
        creature_id: str,
        now: float,
        label: str,
    ) -> float:
        if high <= low:
            return float(low)
        roll = unit_from_seed(
            self._seed_tree.derive(
                f"ecology-p7/{label}",
                seed_value(creature_id),
                int(now * 1000.0),
            )
        )
        return float(low + (high - low) * roll)

    def _initial_flock_fields(
        self,
        species_key: str,
        region: RegionKey,
        creature_id: str,
        x: int,
        y: int,
        home: tuple[int, int],
        now: float,
    ) -> dict[str, Any]:
        flock = self._flock[species_key]
        perch_x, perch_y = self._nearest_land_cell(region, x, y)
        home_x, home_y = self._nearest_land_cell(region, home[0], home[1])
        return {
            "flock_id": f"{species_key}:{region.x}:{region.y}",
            "home_x": home_x,
            "home_y": home_y,
            "perch_x": perch_x,
            "perch_y": perch_y,
            "behavior_state": "perched",
            "state_until": now + self._flock_duration(
                flock.perch_duration_min_seconds,
                flock.perch_duration_max_seconds,
                creature_id,
                now,
                "perch",
            ),
        }

    @staticmethod
    def _gene_factor(
        creature: Creature, key: str, life: LifeHistoryTraits
    ) -> float:
        """Data-driven phenotype multiplier from one 0..1 gene."""
        value = max(0.0, min(1.0, gene_value(creature.genes, key)))
        return life.gene_effect_floor + life.gene_effect_span * value

    def _activity_factor(self, creature: Creature, life: LifeHistoryTraits) -> float:
        return self._gene_factor(creature, life.activity_gene, life)

    def _effective_assimilation(
        self, creature: Creature, life: LifeHistoryTraits
    ) -> float:
        efficiency = life.assimilation_efficiency * self._gene_factor(
            creature, life.foraging_gene, life
        )
        return max(0.001, min(1.0, efficiency))

    @staticmethod
    def _behavior_factors(
        creature: Creature, life: LifeHistoryTraits
    ) -> tuple[float, float]:
        """Hot-path pair: activity multiplier and effective assimilation.

        Genes are validated at construction/birth and immutable afterwards;
        read both loci without repeating generic mapping validation.
        """
        genes = creature.genes
        activity = genes.get(life.activity_gene, 0.5)
        activity = 0.0 if activity < 0.0 else 1.0 if activity > 1.0 else activity
        foraging = genes.get(life.foraging_gene, 0.5)
        foraging = 0.0 if foraging < 0.0 else 1.0 if foraging > 1.0 else foraging
        activity_factor = (
            life.gene_effect_floor + life.gene_effect_span * activity
        )
        efficiency = life.assimilation_efficiency * (
            life.gene_effect_floor + life.gene_effect_span * foraging
        )
        return activity_factor, max(0.001, min(1.0, efficiency))

    def _life_web(
        self, state: RegionState, region: RegionKey, species_key: str
    ) -> FoodWeb | None:
        traits = self._consumers.get(species_key)
        if traits is None:
            return None
        if traits.region_scale == SCALE_LOCAL:
            return state.food_web
        macro_state = self._macro_states.get(
            RegionKey.macro(region.origin[0], region.origin[1])
        )
        if macro_state is None:
            return None
        return macro_state.food_web

    def _life_link_ok(
        self,
        state: RegionState,
        region: RegionKey,
        species_key: str,
        food_species: str,
    ) -> bool:
        return self._has_food_link(
            self._life_web(state, region, species_key), food_species, species_key
        )

    @staticmethod
    def _prey_body_energy(
        prey: Creature,
        life: LifeHistoryTraits,
        specs: Mapping[str, SpeciesSpec],
    ) -> float:
        # Actual prey reserve is the real energy payoff.  A non-life proxy
        # (for example a future bird prey) uses its declared body reserve as a
        # fallback, never regional production.
        if prey.energy is not None:
            return float(prey.energy)
        spec = specs.get(prey.species_key or "")
        if spec is None or spec.energy is None:
            return 0.0
        return spec.energy.max_reserve * life.carcass_energy_fraction

    def _offspring_position(
        self, region: RegionKey, parent: Creature, index: int
    ) -> tuple[int, int]:
        occupied = set()
        try:
            occupied = self._world._actor_positions()
        except Exception:  # noqa: BLE001 - actor probe is optional for tests
            occupied = set()
        offsets = (
            (0, 0),
            (1, 0),
            (-1, 0),
            (0, 1),
            (0, -1),
            (1, 1),
            (-1, 1),
            (1, -1),
            (-1, -1),
        )
        start = index % len(offsets)
        for step in range(len(offsets)):
            dx, dy = offsets[(start + step) % len(offsets)]
            x, y = parent.x + dx, parent.y + dy
            if not (
                region.origin[0] <= x < region.origin[0] + region.size
                and region.origin[1] <= y < region.origin[1] + region.size
            ):
                continue
            if (x, y) in occupied:
                continue
            if self._estimator.is_land(x, y):
                return x, y
        return parent.x, parent.y

    def _offspring_id(
        self,
        species_key: str,
        region: RegionKey,
        parent_a: Creature,
        parent_b: Creature,
        now: float,
        index: int,
    ) -> str:
        digest = seed_value(
            f"{parent_a.creature_id}|{parent_b.creature_id}|{now!r}"
        )
        return (
            f"{species_key}:{region.x}:{region.y}:born:"
            f"{digest:x}:{index}"
        )

    def _sync_life_populations(
        self, state: RegionState, region: RegionKey
    ) -> None:
        """Keep saved population counts equal to actual live individuals."""
        if state.agents is None:
            return
        counts: dict[str, int] = {}
        for creature in state.agents.creatures:
            if creature.energy is not None:
                counts[creature.species_key or creature.kind] = (
                    counts.get(creature.species_key or creature.kind, 0) + 1
                )
        for species_key, traits in self._consumers.items():
            if species_key not in self._life:
                continue
            if traits.region_scale == SCALE_LOCAL:
                if species_key in state.populations or counts.get(species_key, 0) > 0:
                    state.populations[species_key] = counts.get(species_key, 0)
            elif region.scale == SCALE_LOCAL:
                macro_state = self._macro_states.get(
                    RegionKey.macro(region.origin[0], region.origin[1])
                )
                if macro_state is not None and macro_state.home_local.get(
                    species_key
                ) == region:
                    macro_state.populations[species_key] = counts.get(species_key, 0)

    def _simulate_life(
        self,
        state: RegionState,
        region: RegionKey,
        now: float,
        dt_days: float,
        moved_ids: set[str],
    ) -> tuple[int, int, int, int]:
        """Central P5 scheduler: metabolism/feeding, births, starvation.

        Returns ``(changed, born, died, predation_kills)``.  All randomness is
        limited to deterministic birth-time inheritance/mutation; ticks re-use
        the stored web and never resample it.
        """
        if dt_days <= 0.0 or state.agents is None or not self._life:
            return 0, 0, 0, 0
        seconds_per_day = self._config.seconds_per_day
        changed = born = died = kills = 0
        live_species = sorted(
            {
                creature.species_key or creature.kind
                for creature in state.agents.creatures
                if creature.energy is not None
                and (creature.species_key or creature.kind) in self._life
            }
        )
        # Trophic order: forage consumers before predators, using the same
        # stored PopulationTraits/links as the rest of the ecology.
        live_species.sort(
            key=lambda key: (
                0
                if self._consumers[key].forage_species is not None
                else 1,
                key,
            )
        )

        native_result = native_life.run_pass1(
            self,
            state,
            live_species,
            now=now,
            dt_days=dt_days,
            moved_ids=moved_ids,
        )
        if native_result is not None:
            changed += native_result[0]
            died += native_result[1]
            kills += native_result[2]
        else:
            # 1. Maintenance/activity, real feeding, ageing and starvation.
            for species_key in live_species:
                population = self._consumers[species_key]
                life = self._life[species_key]
                spec = self._species_specs[species_key]
                energy_spec = spec.energy
                reproduction = spec.reproduction
                if energy_spec is None or reproduction is None:
                    continue
                flock = self._flock.get(species_key)
                metabolic = life.metabolic_scale
                maintenance_per_day = energy_spec.maintenance * metabolic
                activity_per_day = energy_spec.activity * metabolic
                forage_species = population.forage_species
                prey_species = population.prey_species
                forage_field = (
                    state.forage.get(forage_species)
                    if forage_species is not None
                    else None
                )
                forage_link_ok = (
                    forage_species is not None
                    and forage_field is not None
                    and self._life_link_ok(
                        state, region, species_key, forage_species
                    )
                )
                prey_link_ok = (
                    prey_species is not None
                    and self._life_link_ok(
                        state, region, species_key, prey_species
                    )
                )
                # Pool order is already sorted by stable creature_id.
                candidates = [
                    creature
                    for creature in state.agents.creatures
                    if (creature.species_key or creature.kind) == species_key
                    and creature.energy is not None
                ]
                for candidate in candidates:
                    creature = state.agents.get(candidate.creature_id)
                    if creature is None or creature.energy is None:
                        # Already killed by an earlier predator in this tick.
                        continue
                    activity_factor, assimilation = self._behavior_factors(creature, life)
                    moved = creature.creature_id in moved_ids
                    if flock is not None:
                        bird_state = creature.behavior_state or "perched"
                        if bird_state == "perched":
                            activity_multiplier = flock.perch_activity_fraction
                        elif bird_state == "foraging":
                            activity_multiplier = flock.foraging_activity_fraction
                        else:
                            activity_multiplier = flock.flight_activity_fraction
                    else:
                        bird_state = None
                        activity_multiplier = (
                            1.0 if moved else life.rest_activity_fraction
                        )
                    energy = creature.energy - (
                        maintenance_per_day * dt_days
                        + activity_per_day
                        * activity_factor
                        * dt_days
                        * activity_multiplier
                    )
                    next_feed_at = creature.next_feed_at

                    if forage_species is not None and (
                        flock is None or bird_state == "foraging"
                    ):
                        if forage_link_ok and forage_field is not None:
                            efficiency = assimilation
                            gross_cap = (
                                life.max_intake_multiplier
                                * (
                                    maintenance_per_day
                                    + activity_per_day * activity_factor
                                )
                                * activity_factor
                                * dt_days
                                / max(efficiency, 0.001)
                            )
                            deficit = max(0.0, energy_spec.max_reserve - energy)
                            request = min(gross_cap, deficit / max(efficiency, 0.001))
                            if request > 0.0:
                                taken = forage_field.consume(request)
                                energy += taken * efficiency
                    elif prey_species is not None:
                        if (
                            now >= creature.next_feed_at
                            and energy
                            < energy_spec.max_reserve * life.hunger_fraction
                        ) and prey_link_ok:
                            prey = [
                                item
                                for item in state.agents.creatures
                                if (item.species_key or item.kind)
                                == prey_species
                                and item.creature_id != creature.creature_id
                                and item.energy != 0.0
                            ]
                            if prey:
                                prey.sort(
                                    key=lambda item: (
                                        abs(item.x - creature.x)
                                        + abs(item.y - creature.y),
                                        item.creature_id,
                                    )
                                )
                                victim = prey[0]
                                body_energy = self._prey_body_energy(
                                    victim, life, self._species_specs
                                )
                                state.agents.remove(victim.creature_id)
                                died += 1
                                kills += 1
                                changed += 1
                                if body_energy > 0.0:
                                    energy = min(
                                        energy_spec.max_reserve,
                                        energy
                                        + body_energy * assimilation,
                                    )
                                interval_days = (
                                    life.feeding_interval_days
                                    / max(activity_factor, 0.1)
                                )
                                next_feed_at = now + interval_days * seconds_per_day

                    age = creature.age + dt_days
                    if energy <= 0.0:
                        state.agents.remove(creature.creature_id)
                        died += 1
                        changed += 1
                    else:
                        updated = creature._fast_replace(
                            energy=energy,
                            age=age,
                            next_feed_at=next_feed_at,
                            last_update_at=now,
                        )
                        state.agents.update(updated)
                        changed += 1

        # 2. Reproduction: only two different, mature, energy-qualified parents.
        for species_key in sorted(self._life):
            population = self._consumers.get(species_key)
            life = self._life[species_key]
            spec = self._species_specs[species_key]
            reproduction = spec.reproduction
            energy_spec = spec.energy
            if reproduction is None or energy_spec is None:
                continue
            candidates = [
                creature
                for creature in state.agents.creatures
                if (creature.species_key or creature.kind) == species_key
                and creature.energy is not None
                and creature.age >= reproduction.min_age
                and creature.energy >= reproduction.energy_threshold
                and now >= creature.next_reproduce_at
            ]
            flock = self._flock.get(species_key)
            flock_slots: int | None = None
            if flock is not None:
                live_count = sum(
                    1
                    for creature in state.agents.creatures
                    if (creature.species_key or creature.kind) == species_key
                )
                flock_slots = max(0, flock.max_group_size - live_count)
            for pair_index in range(0, len(candidates) - 1, 2):
                if flock_slots is not None and flock_slots <= 0:
                    break
                parent_a = state.agents.get(candidates[pair_index].creature_id)
                parent_b = state.agents.get(candidates[pair_index + 1].creature_id)
                if (
                    parent_a is None
                    or parent_b is None
                    or parent_a.creature_id == parent_b.creature_id
                    or parent_a.energy is None
                    or parent_b.energy is None
                ):
                    continue
                cost = life.reproduction_cost
                if (
                    parent_a.energy < reproduction.energy_threshold
                    or parent_b.energy < reproduction.energy_threshold
                ):
                    continue
                kind = self._consumer_kinds[species_key]
                variants = CREATURE_VARIANTS.get(kind, 1)
                litter = reproduction.litter_size
                if flock_slots is not None:
                    litter = min(litter, flock_slots)
                if litter <= 0:
                    break
                for offspring_index in range(litter):
                    offspring_id = self._offspring_id(
                        species_key,
                        region,
                        parent_a,
                        parent_b,
                        now,
                        offspring_index,
                    )
                    x, y = self._offspring_position(
                        region, parent_a, offspring_index
                    )
                    variant = int(
                        unit_from_seed(
                            self._seed_tree.derive(
                                "ecology-p5/born/variant",
                                seed_value(offspring_id),
                            )
                        )
                        * variants
                    )
                    genes = inherit_genes(
                        self._seed_tree,
                        spec,
                        parent_a.genes,
                        parent_b.genes,
                        offspring_id,
                        combine=life.gene_combine,
                    )
                    baby_fields: dict[str, Any] = {}
                    if species_key in self._flock:
                        parent_home = (
                            (parent_a.home_x, parent_a.home_y)
                            if parent_a.home_x is not None
                            and parent_a.home_y is not None
                            else (parent_a.x, parent_a.y)
                        )
                        baby_fields = self._initial_flock_fields(
                            species_key,
                            region,
                            offspring_id,
                            x,
                            y,
                            parent_home,
                            now,
                        )
                    baby = Creature(
                        offspring_id,
                        kind,
                        x,
                        y,
                        variant,
                        parent_a.facing,
                        next_move_at=now,
                        sequence=0,
                        species_key=species_key,
                        energy=energy_spec.max_reserve
                        * life.newborn_energy_fraction,
                        age=0.0,
                        genes=genes,
                        next_reproduce_at=0.0,
                        next_feed_at=0.0,
                        last_update_at=now,
                        **baby_fields,
                    )
                    state.agents.add(baby)
                    born += 1
                    changed += 1
                    if flock_slots is not None:
                        flock_slots -= 1

                next_reproduce_at = (
                    now + reproduction.interval * seconds_per_day
                )
                for parent in (parent_a, parent_b):
                    remaining = max(0.0, parent.energy - cost)
                    updated_parent = parent._fast_replace(
                        energy=remaining,
                        next_reproduce_at=next_reproduce_at,
                        last_update_at=now,
                    )
                    if remaining <= 0.0:
                        state.agents.remove(parent.creature_id)
                        died += 1
                    else:
                        state.agents.update(updated_parent)
                    changed += 1

        self._sync_life_populations(state, region)
        return changed, born, died, kills

    # -------------------------------------------------------------- P7 birds: boids / states

    def _boids_direction(
        self,
        bird: Creature,
        birds: tuple[Creature, ...],
        flock: FlockTraits,
        now: float,
    ) -> tuple[int, int]:
        separation_x = separation_y = 0.0
        alignment_x = alignment_y = 0.0
        cohesion_x = cohesion_y = 0.0
        neighbors = 0
        for other in birds:
            if other.creature_id == bird.creature_id:
                continue
            ox, oy = other.x - bird.x, other.y - bird.y
            distance = math.hypot(ox, oy)
            if distance > flock.neighborhood_radius:
                continue
            neighbors += 1
            fdx, fdy = FACING_DELTAS[other.facing]
            alignment_x += fdx
            alignment_y += fdy
            cohesion_x += ox
            cohesion_y += oy
            if distance <= flock.separation_radius:
                if distance <= 1e-9:
                    # Deterministic tie break for two co-located birds.
                    sign = 1.0 if bird.creature_id > other.creature_id else -1.0
                    separation_x += sign
                else:
                    strength = (
                        flock.separation_radius - distance
                    ) / flock.separation_radius
                    separation_x += (-ox / distance) * strength
                    separation_y += (-oy / distance) * strength
        steer_x = flock.separation_weight * separation_x
        steer_y = flock.separation_weight * separation_y
        if neighbors:
            steer_x += flock.alignment_weight * (alignment_x / neighbors)
            steer_y += flock.alignment_weight * (alignment_y / neighbors)
            steer_x += flock.cohesion_weight * (cohesion_x / neighbors)
            steer_y += flock.cohesion_weight * (cohesion_y / neighbors)
        home_x = bird.home_x if bird.home_x is not None else bird.x
        home_y = bird.home_y if bird.home_y is not None else bird.y
        hx, hy = home_x - bird.x, home_y - bird.y
        home_distance = math.hypot(hx, hy)
        if home_distance > flock.home_radius:
            steer_x += flock.home_weight * (hx / home_distance)
            steer_y += flock.home_weight * (hy / home_distance)

        # Deterministic wander per individual/sequence/tick time.
        base = (
            seed_value(bird.creature_id),
            bird.sequence,
            int(now * 1000.0),
        )
        wx = (
            unit_from_seed(self._seed_tree.derive("ecology-p7/wander-x", *base))
            * 2.0
            - 1.0
        )
        wy = (
            unit_from_seed(self._seed_tree.derive("ecology-p7/wander-y", *base))
            * 2.0
            - 1.0
        )
        steer_x += flock.wander_weight * wx
        steer_y += flock.wander_weight * wy
        if abs(steer_x) < 1e-12 and abs(steer_y) < 1e-12:
            return FACING_DELTAS[bird.facing]
        if abs(steer_x) >= abs(steer_y):
            return (1 if steer_x >= 0.0 else -1, 0)
        return (0, 1 if steer_y >= 0.0 else -1)

    def _simulate_flock(
        self, state: RegionState, region: RegionKey, now: float
    ) -> set[str]:
        """Central bird state machine + real local boids movement."""
        if state.agents is None or not self._flock:
            return set()
        birds = tuple(
            creature
            for creature in state.agents.creatures
            if (creature.species_key or creature.kind) in self._flock
        )
        if not birds:
            return set()

        # 1. Energy/timer-driven flight, perch and forage state transitions.
        for bird in sorted(birds, key=lambda item: item.creature_id):
            species_key = bird.species_key or bird.kind
            flock = self._flock[species_key]
            spec = self._species_specs[species_key]
            energy_spec = spec.energy
            if energy_spec is None or bird.energy is None:
                continue
            energy = bird.energy
            max_reserve = energy_spec.max_reserve
            current = bird
            state_name = current.behavior_state or "perched"
            if state_name == "perched":
                if now >= current.state_until:
                    if energy < flock.hunger_fraction * max_reserve:
                        current = current._fast_replace(
                            behavior_state="foraging",
                            state_until=0.0,
                            next_move_at=now,
                        )
                    else:
                        current = current._fast_replace(
                            behavior_state="flying",
                            state_until=now
                            + self._flock_duration(
                                flock.flight_duration_min_seconds,
                                flock.flight_duration_max_seconds,
                                current.creature_id,
                                now,
                                "flight",
                            ),
                            next_move_at=now,
                        )
            elif state_name == "flying":
                if energy < flock.hunger_fraction * max_reserve:
                    current = current._fast_replace(
                        behavior_state="foraging",
                        state_until=0.0,
                        next_move_at=now,
                    )
                elif now >= current.state_until:
                    x = current.perch_x if current.perch_x is not None else current.x
                    y = current.perch_y if current.perch_y is not None else current.y
                    current = current._fast_replace(
                        x=x,
                        y=y,
                        behavior_state="perched",
                        state_until=now
                        + self._flock_duration(
                            flock.perch_duration_min_seconds,
                            flock.perch_duration_max_seconds,
                            current.creature_id,
                            now,
                            "perch",
                        ),
                        next_move_at=now,
                    )
            elif state_name == "foraging":
                if energy >= flock.satiety_fraction * max_reserve:
                    x = current.perch_x if current.perch_x is not None else current.x
                    y = current.perch_y if current.perch_y is not None else current.y
                    current = current._fast_replace(
                        x=x,
                        y=y,
                        behavior_state="perched",
                        state_until=now
                        + self._flock_duration(
                            flock.perch_duration_min_seconds,
                            flock.perch_duration_max_seconds,
                            current.creature_id,
                            now,
                            "perch",
                        ),
                        next_move_at=now,
                    )
            else:
                current = current._fast_replace(behavior_state="perched", state_until=now)
            if current != bird:
                state.agents.update(current)

        # 2. Boids movement for flying/foraging birds; parallel snapshot update.
        snapshot = tuple(
            state.agents.get(bird.creature_id)
            for bird in birds
            if state.agents.get(bird.creature_id) is not None
        )
        snapshot = tuple(item for item in snapshot if item is not None)
        updates: list[tuple[Creature, Creature]] = []
        for bird in snapshot:
            species_key = bird.species_key or bird.kind
            flock = self._flock[species_key]
            state_name = bird.behavior_state or "perched"
            if state_name == "perched" or now < bird.next_move_at:
                continue
            dx, dy = self._boids_direction(bird, snapshot, flock, now)
            nx = max(
                region.origin[0],
                min(region.origin[0] + region.size - 1, bird.x + dx),
            )
            ny = max(
                region.origin[1],
                min(region.origin[1] + region.size - 1, bird.y + dy),
            )
            facing = "east"
            for candidate, (fx, fy) in FACING_DELTAS.items():
                if (fx, fy) == (dx, dy):
                    facing = candidate
                    break
            cadence = state.agents.cadence_for(bird)
            updated = bird._fast_replace(
                x=nx,
                y=ny,
                facing=facing,
                next_move_at=max(now, bird.next_move_at) + cadence,
                sequence=bird.sequence + 1,
            )
            updates.append((bird, updated))
        moved_ids: set[str] = set()
        for before, updated in updates:
            state.agents.update(updated)
            if (updated.x, updated.y) != (before.x, before.y):
                moved_ids.add(updated.creature_id)
        return moved_ids

    # -------------------------------------------------------------- P8 lazy offline model

    def _offline_live(self, state: RegionState, species_key: str) -> list[Creature]:
        if state.agents is None:
            return []
        return sorted(
            (
                creature
                for creature in state.agents.creatures
                if (creature.species_key or creature.kind) == species_key
                and creature.energy is not None
            ),
            key=lambda creature: creature.creature_id,
        )

    def _offline_catch_up(
        self, state: RegionState, region: RegionKey, now: float
    ) -> bool:
        """Advance an inactive region once with a bounded coarse step.

        This is intentionally not a replay of the active 0.25s simulation:
        there is one closed-form metabolism/forage step for the whole gap,
        at most ``offline_agent_budget`` agents, at most one coarse litter per
        eligible pair and a small predation budget.  Extinction stays extinct
        and no target is ever assigned.  Retained agents keep their real gene
        mappings (no fake convergence); only their reserve/age and a bounded
        number of descendants change.  Different deterministic coarse steps
        can produce different drift, as in the active model.
        """
        current = _finite_number(now, "now")
        delta = current - state.last_update_at
        if delta <= 0.0:
            return False
        days = delta / self._config.seconds_per_day
        changed = False
        for field_value in state.forage.values():
            if field_value.regrow(days) != 0.0:
                changed = True
        state.last_update_at = current
        state.has_offline_timestamp = True
        if state.agents is None:
            self._offline_catchups += 1
            return changed

        creatures = list(state.agents.creatures)
        budget = self._config.offline_agent_budget
        if len(creatures) > budget:
            # Explicit bounded work; extras are deterministic removed (the
            # compact inactive model may not retain every individual).
            for extra in creatures[budget:]:
                state.agents.remove(extra.creature_id)
                self._offline_deaths += 1
                changed = True
            creatures = creatures[:budget]

        processed = 0
        # Pass 1: non-predator consumers/macro-predator agents pay rest
        # metabolism over the whole gap and eat a bounded amount of real forage.
        for creature in creatures:
            species_key = creature.species_key or creature.kind
            life = self._life.get(species_key)
            spec = self._species_specs.get(species_key)
            if life is None or spec is None or spec.energy is None:
                continue
            if creature.energy is None:
                continue
            population = self._consumers.get(species_key)
            if population is not None and population.prey_species is not None:
                continue
            energy_spec = spec.energy
            activity_factor, eff = self._behavior_factors(creature, life)
            metabolic = life.metabolic_scale
            maintenance_per_day = energy_spec.maintenance * metabolic
            activity_per_day = energy_spec.activity * metabolic
            energy = creature.energy - (
                maintenance_per_day
                + activity_per_day
                * activity_factor
                * life.rest_activity_fraction
            ) * days
            if population is not None and population.forage_species is not None:
                field_value = state.forage.get(population.forage_species)
                if field_value is not None and self._life_link_ok(
                    state, region, species_key, population.forage_species
                ):
                    cap_gross = (
                        life.max_intake_multiplier
                        * (
                            maintenance_per_day
                            + activity_per_day * activity_factor
                        )
                        * activity_factor
                        * days
                        / max(eff, 0.001)
                    )
                    gross_need = max(0.0, energy_spec.max_reserve - energy) / max(
                        eff, 0.001
                    )
                    actual = field_value.consume(min(cap_gross, gross_need))
                    energy += actual * eff
                    changed = True
            energy = min(energy_spec.max_reserve, energy)
            processed += 1
            if energy <= 0.0:
                state.agents.remove(creature.creature_id)
                self._offline_deaths += 1
                changed = True
                continue
            state.agents.update(
                creature._fast_replace(
                    energy=energy,
                    age=creature.age + days,
                    last_update_at=current,
                )
            )

        # Pass 2: predators may eat real prey agents (never birds for fox);
        # each kill has the same energy/assimilation meaning as active P5.
        kills_left = self._config.offline_max_predation_kills_per_region
        for creature in sorted(
            creatures, key=lambda item: item.creature_id
        ):
            current_creature = state.agents.get(creature.creature_id)
            if current_creature is None:
                continue
            species_key = current_creature.species_key or current_creature.kind
            life = self._life.get(species_key)
            spec = self._species_specs.get(species_key)
            population = self._consumers.get(species_key)
            if (
                life is None
                or spec is None
                or spec.energy is None
                or current_creature.energy is None
                or population is None
                or population.prey_species is None
            ):
                continue
            energy_spec = spec.energy
            activity_factor, eff = self._behavior_factors(current_creature, life)
            metabolic = life.metabolic_scale
            energy = current_creature.energy - (
                energy_spec.maintenance * metabolic
                + energy_spec.activity
                * metabolic
                * activity_factor
                * life.rest_activity_fraction
            ) * days
            prey_species = population.prey_species
            accessible = self._life_link_ok(
                state, region, species_key, prey_species
            )
            killed = 0
            while (
                accessible
                and kills_left > 0
                and energy
                < energy_spec.max_reserve * life.hunger_fraction
            ):
                prey = self._offline_live(state, prey_species)
                if not prey:
                    break
                victim = min(
                    prey,
                    key=lambda item: (
                        abs(item.x - current_creature.x)
                        + abs(item.y - current_creature.y),
                        item.creature_id,
                    ),
                )
                state.agents.remove(victim.creature_id)
                self._offline_deaths += 1
                self._offline_predation_kills += 1
                kills_left -= 1
                killed += 1
                energy = min(
                    energy_spec.max_reserve,
                    energy + max(0.0, victim.energy or 0.0) * eff,
                )
            energy = min(energy_spec.max_reserve, energy)
            if energy <= 0.0:
                state.agents.remove(current_creature.creature_id)
                self._offline_deaths += 1
                changed = True
                continue
            if killed or energy != current_creature.energy:
                changed = True
            state.agents.update(
                current_creature._fast_replace(
                    energy=energy,
                    age=current_creature.age + days,
                    next_feed_at=current + life.feeding_interval_days * self._config.seconds_per_day
                    if killed
                    else current_creature.next_feed_at,
                    last_update_at=current,
                )
            )

        # Pass 3: at most one coarse litter per eligible pair per catch-up.
        births_left = min(
            self._config.offline_max_births_per_region,
            max(0, budget - len(state.agents.creatures)),
        )
        for species_key in sorted(self._life):
            if births_left <= 0:
                break
            spec = self._species_specs.get(species_key)
            if spec is None or spec.energy is None or spec.reproduction is None:
                continue
            reproduction = spec.reproduction
            life = self._life[species_key]
            flock = self._flock.get(species_key)
            live_count = len(self._offline_live(state, species_key))
            if flock is not None:
                flock_slots = max(0, flock.max_group_size - live_count)
            else:
                flock_slots = None
            candidates = sorted(
                (
                    creature
                    for creature in self._offline_live(state, species_key)
                    if creature.age >= reproduction.min_age
                    and creature.energy >= reproduction.energy_threshold
                    and current >= creature.next_reproduce_at
                ),
                key=lambda creature: creature.creature_id,
            )
            for pair_index in range(0, len(candidates) - 1, 2):
                if births_left <= 0:
                    break
                if flock_slots is not None and flock_slots <= 0:
                    break
                parent_a = state.agents.get(candidates[pair_index].creature_id)
                parent_b = state.agents.get(
                    candidates[pair_index + 1].creature_id
                )
                if (
                    parent_a is None
                    or parent_b is None
                    or parent_a.energy is None
                    or parent_b.energy is None
                    or parent_a.energy < reproduction.energy_threshold
                    or parent_b.energy < reproduction.energy_threshold
                ):
                    continue
                litter = min(reproduction.litter_size, births_left)
                if flock_slots is not None:
                    litter = min(litter, flock_slots)
                if litter <= 0:
                    continue
                kind = self._consumer_kinds[species_key]
                variants = CREATURE_VARIANTS.get(kind, 1)
                for offspring_index in range(litter):
                    offspring_id = self._offspring_id(
                        species_key,
                        region,
                        parent_a,
                        parent_b,
                        current,
                        offspring_index,
                    )
                    x, y = self._offspring_position(
                        region, parent_a, offspring_index
                    )
                    variant = int(
                        unit_from_seed(
                            self._seed_tree.derive(
                                "ecology-p5/born/variant",
                                seed_value(offspring_id),
                            )
                        )
                        * variants
                    )
                    genes = inherit_genes(
                        self._seed_tree,
                        spec,
                        parent_a.genes,
                        parent_b.genes,
                        offspring_id,
                        combine=life.gene_combine,
                    )
                    baby_fields: dict[str, Any] = {}
                    if flock is not None:
                        parent_home = (
                            (parent_a.home_x, parent_a.home_y)
                            if parent_a.home_x is not None
                            and parent_a.home_y is not None
                            else (parent_a.x, parent_a.y)
                        )
                        baby_fields = self._initial_flock_fields(
                            species_key,
                            region,
                            offspring_id,
                            x,
                            y,
                            parent_home,
                            current,
                        )
                    baby = Creature(
                        offspring_id,
                        kind,
                        x,
                        y,
                        variant,
                        parent_a.facing,
                        next_move_at=current,
                        sequence=0,
                        species_key=species_key,
                        energy=spec.energy.max_reserve
                        * life.newborn_energy_fraction,
                        age=0.0,
                        genes=genes,
                        next_reproduce_at=0.0,
                        next_feed_at=0.0,
                        last_update_at=current,
                        **baby_fields,
                    )
                    state.agents.add(baby)
                    self._offline_births += 1
                    births_left -= 1
                    changed = True
                    if flock_slots is not None:
                        flock_slots -= 1
                next_reproduce_at = (
                    current + reproduction.interval * self._config.seconds_per_day
                )
                for parent in (parent_a, parent_b):
                    remaining = max(0.0, parent.energy - life.reproduction_cost)
                    updated_parent = parent._fast_replace(
                        energy=remaining,
                        next_reproduce_at=next_reproduce_at,
                        last_update_at=current,
                    )
                    if remaining <= 0.0:
                        state.agents.remove(parent.creature_id)
                        self._offline_deaths += 1
                    else:
                        state.agents.update(updated_parent)
                changed = True

        self._offline_agent_steps += processed
        self._offline_catchups += 1
        self._sync_life_populations(state, region)
        return changed

    # -------------------------------------------------------------- P8 macro fox migration

    def _macro_local_keys(self, macro_key: RegionKey) -> tuple[RegionKey, ...]:
        ratio = MACRO_REGION_SIZE // LOCAL_REGION_SIZE
        return tuple(
            RegionKey("local", macro_key.x * ratio + dx, macro_key.y * ratio + dy)
            for dy in range(ratio)
            for dx in range(ratio)
        )

    @staticmethod
    def _live_species_count(state: RegionState, species_key: str) -> int:
        if state.agents is None:
            return 0
        return sum(
            1
            for creature in state.agents.creatures
            if (creature.species_key or creature.kind) == species_key
            and creature.energy is not None
        )

    def _consider_predator_migration(
        self, macro_key: RegionKey, now: float
    ) -> int:
        """P8: move a real macro predator to another local with real prey.

        Capacity is still 0-1 macro fox.  A migration moves the existing
        individual(s), never clones them; it does not eat birds because prey is
        read from the data-driven ``PopulationTraits.prey_species``.  The target
        local state is generated on demand when absent and its saved web is
        never resampled.  Failed and successful attempts share a persisted
        cooldown to avoid per-tick teleporting.
        """
        macro = self._macro_states.get(macro_key)
        if macro is None or macro.agents is not None:
            return 0
        migrated = 0
        for species_key in sorted(macro.home_local):
            population = self._consumers.get(species_key)
            if population is None or population.prey_species is None:
                continue
            if macro.populations.get(species_key, 0) <= 0:
                continue
            cooldown = macro.migration_cooldown.get(species_key)
            if cooldown is not None and now < cooldown:
                continue
            home = macro.home_local.get(species_key)
            if home is None:
                continue
            old_state = self._local_states.get(home)
            if old_state is None:
                # No materialized host means there is no real fox individual
                # to move.  Do not generate a source region merely to probe.
                continue
            if not self._interest.is_active(home, now):
                self._offline_catch_up(old_state, home, now)
            if macro.populations.get(species_key, 0) <= 0:
                continue

            prey_species = population.prey_species
            accessible = self._has_food_link(
                macro.food_web, prey_species, species_key
            )
            if accessible and self._live_species_count(old_state, prey_species) > 0:
                continue

            selected: RegionKey | None = None
            if accessible:
                candidates = sorted(
                    (
                        key
                        for key in self._macro_local_keys(macro_key)
                        if key != home
                    ),
                    key=lambda key: (
                        abs(key.x - home.x) + abs(key.y - home.y),
                        key.x,
                        key.y,
                    ),
                )
                for target in candidates:
                    target_state = self._local_states.get(target)
                    if target_state is None:
                        target_state = self._ensure_local_state(target, now)
                    if not self._interest.is_active(target, now):
                        self._offline_catch_up(target_state, target, now)
                    if self._live_species_count(target_state, species_key) > 0:
                        continue  # never double-count another macro fox
                    if self._live_species_count(target_state, prey_species) <= 0:
                        continue
                    if (
                        target_state.food_web is not None
                        and prey_species not in target_state.food_web.species
                    ):
                        continue
                    if self._population_capacity(target_state, prey_species) <= 0.0:
                        continue
                    selected = target
                    break
            macro.migration_cooldown[species_key] = (
                now + self._config.predator_migration_cooldown_seconds
            )
            if selected is None:
                continue
            target_state = self._local_states[selected]
            fox_agents = self._offline_live(old_state, species_key)
            if not fox_agents or old_state.agents is None or target_state.agents is None:
                continue
            anchor = self._estimator.land_estimate(
                selected, self._config.local_land_sample_side
            ).anchor
            for fox in fox_agents:
                old_state.agents.remove(fox.creature_id)
                target_state.agents.add(
                    fox._fast_replace(x=anchor[0], y=anchor[1])
                )
            macro.home_local[species_key] = selected
            self._sync_life_populations(old_state, home)
            self._sync_life_populations(target_state, selected)
            self._seen_active.add(selected)
            self._predator_migrations += 1
            migrated += 1
        return migrated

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
            elif key not in before and not state.has_offline_timestamp:
                # Compatibility for pre-P8 payloads: they had no persisted
                # updatedAt clock, so start their active clock at registration
                # (the old freeze/reset behavior).  P8/v5 timestamps keep their
                # saved clock and get lazy coarse catch-up on the next tick.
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
        """Advance active locals; lazily catch up reactivated ones; migrate foxes."""
        current = _finite_number(now, "now")
        active = self._interest.active_keys(current)
        active_set = set(active)
        self._last_active_keys &= active_set
        newly_active = active_set - self._last_active_keys
        offline_before = (
            self._offline_catchups,
            self._offline_agent_steps,
            self._offline_births,
            self._offline_deaths,
            self._offline_predation_kills,
        )
        migrations_before = self._predator_migrations
        # P8: macro predators may move even while their previous host is
        # inactive.  Only macros related to this tick's active interest are
        # considered, bounding sweep work by the active set.
        for macro_key in sorted(
            {
                RegionKey.macro(key.origin[0], key.origin[1])
                for key in active
            },
            key=self._key_order,
        ):
            if macro_key in self._macro_states:
                self._consider_predator_migration(macro_key, current)
        creatures_changed = 0
        creatures_moved = 0
        generated = 0
        forage_changed = 0
        regions_advanced = 0
        creatures_born = 0
        creatures_died = 0
        predation_kills = 0
        for key in active:
            state = self._local_states.get(key)
            if state is None:
                state = self._ensure_local_state(key, current)
            if key in newly_active and key in self._seen_active:
                # P8 lazy coarse catch-up for a previously simulated region
                # that has been inactive since its saved updatedAt.
                self._offline_catch_up(state, key, current)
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
                before_positions = {
                    creature.creature_id: (creature.x, creature.y)
                    for creature in state.agents.creatures
                    if creature.energy is not None
                }
                flock_ids = {
                    creature.creature_id
                    for creature in state.agents.creatures
                    if (creature.species_key or creature.kind) in self._flock
                }
                outcome = state.agents.advance(
                    current, probe, skip_ids=flock_ids
                )
                creatures_changed += outcome.changed
                creatures_moved += outcome.moved
                generated += outcome.generated
                moved_ids = set()
                for creature_id, old_position in before_positions.items():
                    moved_creature = state.agents.get(creature_id)
                    if moved_creature is not None and (
                        moved_creature.x,
                        moved_creature.y,
                    ) != old_position:
                        moved_ids.add(creature_id)
                flock_moved: set[str] = set()
                if days > 0.0:
                    flock_moved = self._simulate_flock(state, key, current)
                    moved_ids.update(flock_moved)
                    creatures_moved += len(flock_moved)
                life_changed, born, died, kills = self._simulate_life(
                    state, key, current, days, moved_ids
                )
                creatures_changed += life_changed
                creatures_born += born
                creatures_died += died
                predation_kills += kills
                state.has_offline_timestamp = True
                self._seen_active.add(key)
        self._last_active_keys = active_set
        offline_after = (
            self._offline_catchups,
            self._offline_agent_steps,
            self._offline_births,
            self._offline_deaths,
            self._offline_predation_kills,
        )
        offline_delta = tuple(
            after - before
            for after, before in zip(offline_after, offline_before)
        )
        (
            offline_regions,
            offline_agent_steps,
            offline_births,
            offline_deaths,
            offline_kills,
        ) = offline_delta
        migrations = self._predator_migrations - migrations_before
        creatures_born += offline_births
        creatures_died += offline_deaths
        predation_kills += offline_kills
        creatures_changed += offline_agent_steps + offline_births + offline_deaths
        forage_changed += offline_regions
        return EcologyTickOutcome(
            creatures_changed=creatures_changed,
            creatures_moved=creatures_moved,
            generated_chunks=generated,
            forage_changed=forage_changed,
            active_regions=len(active),
            regions_advanced=regions_advanced,
            state_changed=regions_advanced > 0,
            creatures_born=creatures_born,
            creatures_died=creatures_died,
            predation_kills=predation_kills,
            offline_regions_advanced=offline_regions,
            offline_agent_steps=offline_agent_steps,
            offline_births=offline_births,
            offline_deaths=offline_deaths,
            offline_predation_kills=offline_kills,
            predator_migrations=migrations,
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
        for state in self._local_states.values():
            self._sync_life_populations(state, state.key)
        self._interest.prune(self.now())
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
            "interest": self._interest.to_payload(),
        }

    def _load(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("ecology state must be an object")
        version = state.get("version")
        if (
            isinstance(version, bool)
            or version not in SUPPORTED_ECOLOGY_VERSIONS
        ):
            raise ValueError(
                f"unsupported ecology version {version!r}; supported are "
                f"{SUPPORTED_ECOLOGY_VERSIONS}"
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
        for local_state in self._local_states.values():
            self._sync_life_populations(local_state, local_state.key)
        # Old v1-v4 payloads have no updatedAt clock or interest records.  They
        # start with a current timestamp/empty interest (the old frozen-clock
        # reset semantics) instead of retroactively integrating an unknown gap.
        now = self.now()
        for region_state in list(self._local_states.values()) + list(
            self._macro_states.values()
        ):
            if not region_state.has_offline_timestamp:
                region_state.last_update_at = now
        raw_interest = state.get("interest")
        if raw_interest is not None:
            self._interest.restore_payload(raw_interest, now=now)
        self._last_active_keys = set(self._interest.active_keys(now))
        self._seen_active = {
            key
            for key, local_state in self._local_states.items()
            if local_state.has_offline_timestamp
        }

    def _load_life_agent(
        self, item: Any, region: RegionKey, updated_at: float
    ) -> Creature:
        """Read a P5 agent or migrate an old P2 agent without resampling."""
        creature = Creature.from_dict(item)
        raw_species = item.get("species") if isinstance(item, Mapping) else None
        if isinstance(raw_species, str) and raw_species:
            species_key = raw_species
        else:
            prefix = creature.creature_id.split(":", 1)[0]
            if prefix in self._consumers:
                species_key = prefix
            elif creature.creature_kind in self._consumers:
                species_key = creature.creature_kind
            else:
                species_key = next(
                    (
                        key
                        for key, kind in self._consumer_kinds.items()
                        if kind == creature.creature_kind
                    ),
                    creature.creature_kind,
                )
        if species_key not in self._life:
            if creature.species_key == species_key:
                return creature
            return replace(creature, species_key=species_key)
        spec = self._species_specs[species_key]
        has_full_life = (
            isinstance(item, Mapping)
            and all(key in item for key in ("species", "energy", "age", "genes"))
            and raw_species == species_key
            and creature.energy is not None
        )
        if has_full_life:
            try:
                genes = validate_gene_values(spec, creature.genes)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid life genes for {creature.creature_id!r}: {error}"
                ) from error
            creature = replace(creature, genes=genes)
        else:
            fields = self._initial_life_fields(
                species_key, creature.creature_id, updated_at
            )
            creature = replace(
                creature,
                species_key=species_key,
                energy=fields["energy"],
                age=fields["age"],
                genes=fields["genes"],
                next_reproduce_at=0.0,
                next_feed_at=0.0,
                last_update_at=updated_at,
            )
        return self._complete_flock_fields(
            creature, species_key, region, updated_at
        )

    def _complete_flock_fields(
        self,
        creature: Creature,
        species_key: str,
        region: RegionKey,
        now: float,
    ) -> Creature:
        if species_key not in self._flock:
            return creature
        if (
            creature.flock_id is not None
            and creature.home_x is not None
            and creature.perch_x is not None
            and creature.behavior_state is not None
        ):
            return creature
        home = (
            (creature.home_x, creature.home_y)
            if creature.home_x is not None and creature.home_y is not None
            else (creature.x, creature.y)
        )
        fields = self._initial_flock_fields(
            species_key,
            region,
            creature.creature_id,
            creature.perch_x if creature.perch_x is not None else creature.x,
            creature.perch_y if creature.perch_y is not None else creature.y,
            home,
            now,
        )
        if creature.flock_id is not None:
            fields["flock_id"] = creature.flock_id
        if creature.home_x is not None and creature.home_y is not None:
            fields["home_x"], fields["home_y"] = creature.home_x, creature.home_y
        if creature.perch_x is not None and creature.perch_y is not None:
            fields["perch_x"], fields["perch_y"] = (
                creature.perch_x, creature.perch_y,
            )
        if creature.behavior_state is not None:
            fields["behavior_state"] = creature.behavior_state
            fields["state_until"] = creature.state_until
        return replace(creature, **fields)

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
        raw_food_web = entry.get("foodWeb")
        food_web: FoodWeb | None = None
        if raw_food_web is not None:
            try:
                food_web = FoodWeb.from_payload(raw_food_web)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid ecology foodWeb for {key!r}: {error}"
                ) from error
        raw_updated = entry.get("updatedAt", 0.0)
        updated_at = _finite_number(raw_updated, "ecology updatedAt")
        # A zero timestamp is the pre-P8/handcrafted "unknown clock" value;
        # treat it like a missing timestamp, never as a multi-year offline gap.
        has_updated_at = "updatedAt" in entry and updated_at > 0.0
        raw_cooldown = entry.get("migrationCooldown", {})
        if not isinstance(raw_cooldown, Mapping):
            raise ValueError("ecology migrationCooldown must be an object")
        migration_cooldown: dict[str, float] = {}
        for species_key, value in raw_cooldown.items():
            if not isinstance(species_key, str) or not species_key:
                raise ValueError(
                    "ecology migrationCooldown keys must be non-empty strings"
                )
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0.0
            ):
                raise ValueError(
                    "ecology migrationCooldown values must be non-negative numbers"
                )
            migration_cooldown[species_key] = float(value)
        agents: CreatureAgentPool | None = None
        if scale == SCALE_LOCAL:
            raw_agents = entry.get("agents", [])
            if not isinstance(raw_agents, list):
                raise ValueError(f"ecology region {key!r} agents must be a list")
            creatures = [
                self._load_life_agent(item, key, updated_at)
                for item in raw_agents
            ]
            agents = CreatureAgentPool(
                self._seed_tree, self._movement, creatures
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
            food_web=food_web,
            migration_cooldown=migration_cooldown,
            has_offline_timestamp=has_updated_at,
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
    "SUPPORTED_ECOLOGY_VERSIONS",
    "EcologyConfig",
    "EcologyManager",
    "EcologyTickOutcome",
    "RegionState",
]
