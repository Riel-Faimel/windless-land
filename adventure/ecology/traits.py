"""P2 regional ecology traits attached to data-driven species modules.

P1's :class:`SpeciesSpec` describes what a species is.  P2 adds two small
declarative trait records that the regional manager reads without knowing any
species key:

* :class:`ForageTraits` on a field producer species describes its regional
  forage guild (land cover factor, finite maximum biomass, logistic
  regeneration rate and initial standing-biomass fraction).
* :class:`PopulationTraits` on a consumer species describes how its regional
  population units are limited by a forage guild (herbivore) or by prey
  production (predator), and how many rendered individuals one unit represents.

P2 uses the first two as carrying-capacity inputs.  P5 adds the optional
:class:`LifeHistoryTraits` for individual energy, feeding, reproduction and
inheritance parameters while keeping the P1 EnergySpec/ReproductionSpec and
GeneSpec as the primary declarations.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from .core.region import SCALES, SCALE_LOCAL


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _positive(value: object, label: str) -> float:
    number = _finite(value, label)
    if number <= 0.0:
        raise ValueError(f"{label} must be positive")
    return number


def _unit_interval(value: object, label: str) -> float:
    number = _finite(value, label)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{label} must be between 0 and 1")
    return number


@dataclass(frozen=True, slots=True)
class ForageTraits:
    """Regional forage-field parameters for a field producer species."""

    terrain_keys: tuple[str, ...]
    land_cover: float
    max_biomass_per_cell: float = 1.0
    regeneration_rate: float = 0.05
    initial_fraction: float = 0.5

    def __post_init__(self) -> None:
        keys = tuple(self.terrain_keys)
        if not keys:
            raise ValueError("forage terrain_keys must not be empty")
        for key in keys:
            if not isinstance(key, str) or not key:
                raise ValueError("forage terrain_keys entries must be non-empty strings")
        land_cover = _finite(self.land_cover, "forage land_cover")
        if not 0.0 < land_cover <= 1.0:
            raise ValueError("forage land_cover must be in (0, 1]")
        object.__setattr__(self, "terrain_keys", keys)
        object.__setattr__(self, "land_cover", land_cover)
        object.__setattr__(
            self,
            "max_biomass_per_cell",
            _positive(self.max_biomass_per_cell, "forage max_biomass_per_cell"),
        )
        object.__setattr__(
            self,
            "regeneration_rate",
            _positive(self.regeneration_rate, "forage regeneration_rate"),
        )
        object.__setattr__(
            self,
            "initial_fraction",
            _unit_interval(self.initial_fraction, "forage initial_fraction"),
        )


@dataclass(frozen=True, slots=True)
class PopulationTraits:
    """Regional carrying-capacity inputs for one consumer species."""

    region_scale: str = SCALE_LOCAL
    forage_species: str | None = None
    prey_species: str | None = None
    efficiency: float = 0.05
    daily_demand: float = 1.0
    occupancy_min: float = 0.75
    occupancy_max: float = 1.0
    units_per_individual: int = 1
    turnover_rate: float = 0.0
    flies: bool = False

    def __post_init__(self) -> None:
        if self.region_scale not in SCALES:
            raise ValueError(
                f"population region_scale must be one of {SCALES}"
            )
        if (self.forage_species is None) == (self.prey_species is None):
            raise ValueError(
                "population traits must declare exactly one of forage_species or prey_species"
            )
        for label, value in (
            ("forage_species", self.forage_species),
            ("prey_species", self.prey_species),
        ):
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"population {label} must be a non-empty string")
        object.__setattr__(
            self, "efficiency", _positive(self.efficiency, "population efficiency")
        )
        if not 0.0 < float(self.efficiency) <= 1.0:
            raise ValueError("population efficiency must be in (0, 1]")
        object.__setattr__(
            self, "daily_demand", _positive(self.daily_demand, "population daily_demand")
        )
        occupancy_min = _unit_interval(
            self.occupancy_min, "population occupancy_min"
        )
        occupancy_max = _unit_interval(
            self.occupancy_max, "population occupancy_max"
        )
        if occupancy_min > occupancy_max:
            raise ValueError("population occupancy_min must not exceed occupancy_max")
        if (
            isinstance(self.units_per_individual, bool)
            or not isinstance(self.units_per_individual, int)
            or self.units_per_individual < 1
        ):
            raise ValueError("population units_per_individual must be a positive integer")
        if not isinstance(self.flies, bool):
            raise ValueError("population flies must be a boolean")
        turnover = _finite(self.turnover_rate, "population turnover_rate")
        if turnover < 0.0:
            raise ValueError("population turnover_rate must be non-negative")
        object.__setattr__(self, "occupancy_min", occupancy_min)
        object.__setattr__(self, "occupancy_max", occupancy_max)
        object.__setattr__(self, "turnover_rate", turnover)


@dataclass(frozen=True, slots=True)
class LifeHistoryTraits:
    """P5 individual energy, feeding, reproduction and inheritance inputs.

    The P1 ``EnergySpec`` (maintenance/activity/max_reserve),
    ``ReproductionSpec`` (min_age/energy_threshold/litter_size/interval) and
    ``GeneSpec`` list remain the primary declarations.  This optional trait
    supplies the P5-only details without adding species-key branches to the
    central scheduler:

    * assimilation/foraging efficiency and daily intake cap;
    * initial/newborn energy and initial-age fractions;
    * reproduction energy cost;
    * predator feeding interval/hunger threshold;
    * which optional gene loci modulate phenotype (missing genes default to
      0.5, so a minimal species module works).
    """

    initial_energy_fraction: float = 0.65
    initial_age_fraction_min: float = 0.5
    initial_age_fraction_max: float = 0.9
    assimilation_efficiency: float = 0.05
    max_intake_multiplier: float = 1.25
    rest_activity_fraction: float = 0.25
    reproduction_cost: float = 5.0
    newborn_energy_fraction: float = 0.4
    feeding_interval_days: float = 0.0
    hunger_fraction: float = 0.9
    carcass_energy_fraction: float = 0.75
    #: P6 behavior mapping: gene value g in [0, 1] becomes
    #: ``gene_effect_floor + gene_effect_span * g``.  Defaults reproduce the P5
    #: 0.5..1.5 phenotype range; a species/trait can tune or disable it.
    gene_effect_floor: float = 0.5
    gene_effect_span: float = 1.0
    #: Game calibration multiplier for P5/P6 individual maintenance+activity;
    #: P1 EnergySpec/P2 capacity declarations are not changed by it.
    metabolic_scale: float = 1.0
    activity_gene: str = "activity"
    foraging_gene: str = "foraging"
    gene_combine: Callable[[object, float, float, float], float] | None = None

    def __post_init__(self) -> None:
        for label, value in (
            ("initial_energy_fraction", self.initial_energy_fraction),
            ("initial_age_fraction_min", self.initial_age_fraction_min),
            ("initial_age_fraction_max", self.initial_age_fraction_max),
            ("rest_activity_fraction", self.rest_activity_fraction),
            ("newborn_energy_fraction", self.newborn_energy_fraction),
            ("hunger_fraction", self.hunger_fraction),
            ("carcass_energy_fraction", self.carcass_energy_fraction),
        ):
            number = _unit_interval(value, f"life_history {label}")
            object.__setattr__(self, label, number)
        if self.initial_age_fraction_min > self.initial_age_fraction_max:
            raise ValueError(
                "life_history initial_age_fraction_min must not exceed maximum"
            )
        efficiency = _positive(
            self.assimilation_efficiency, "life_history assimilation_efficiency"
        )
        if efficiency > 1.0:
            raise ValueError("life_history assimilation_efficiency must be <= 1")
        object.__setattr__(self, "assimilation_efficiency", efficiency)
        object.__setattr__(
            self,
            "max_intake_multiplier",
            _positive(
                self.max_intake_multiplier, "life_history max_intake_multiplier"
            ),
        )
        gene_floor = _nonnegative(
            self.gene_effect_floor, "life_history gene_effect_floor"
        )
        gene_span = _nonnegative(
            self.gene_effect_span, "life_history gene_effect_span"
        )
        if gene_floor + gene_span <= 0.0:
            raise ValueError("life_history gene effects must have a positive range")
        object.__setattr__(self, "gene_effect_floor", gene_floor)
        object.__setattr__(self, "gene_effect_span", gene_span)
        object.__setattr__(
            self,
            "metabolic_scale",
            _positive(self.metabolic_scale, "life_history metabolic_scale"),
        )
        object.__setattr__(
            self,
            "reproduction_cost",
            _nonnegative(self.reproduction_cost, "life_history reproduction_cost"),
        )
        object.__setattr__(
            self,
            "feeding_interval_days",
            _nonnegative(
                self.feeding_interval_days, "life_history feeding_interval_days"
            ),
        )
        for label in ("activity_gene", "foraging_gene"):
            value = getattr(self, label)
            if not isinstance(value, str) or not value:
                raise ValueError(f"life_history {label} must be a non-empty string")
        if self.gene_combine is not None and not callable(self.gene_combine):
            raise TypeError("life_history gene_combine must be callable or None")


def _nonnegative(value: object, label: str) -> float:
    number = _finite(value, label)
    if number < 0.0:
        raise ValueError(f"{label} must be non-negative")
    return number


@dataclass(frozen=True, slots=True)
class FlockTraits:
    """P7 data-driven small-flock boids and flight/perch/forage policy.

    Neighbours are other same-species individuals in the same local region.
    Separation pushes away inside ``separation_radius``; alignment matches the
    average heading and cohesion steers to the average position inside
    ``neighborhood_radius``.  A bird outside its home range is steered back.
    The state machine is driven by energy fractions and timers only; no
    species key branches live in the engine.
    """

    neighborhood_radius: float = 8.0
    separation_radius: float = 1.5
    separation_weight: float = 1.5
    alignment_weight: float = 0.8
    cohesion_weight: float = 0.5
    wander_weight: float = 0.1
    home_radius: float = 24.0
    home_weight: float = 1.0
    flight_activity_fraction: float = 1.0
    foraging_activity_fraction: float = 0.6
    perch_activity_fraction: float = 0.25
    hunger_fraction: float = 0.55
    satiety_fraction: float = 0.8
    perch_duration_min_seconds: float = 30.0
    perch_duration_max_seconds: float = 90.0
    flight_duration_min_seconds: float = 4.0
    flight_duration_max_seconds: float = 12.0
    #: Social small-flock ceiling (P0: 1-3 pairs = 2-6 birds).  It only stops
    #: further births; it never refills a depleted flock.
    max_group_size: int = 6

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_group_size, bool)
            or not isinstance(self.max_group_size, int)
            or self.max_group_size <= 0
        ):
            raise ValueError("flock max_group_size must be a positive integer")
        for label in (
            "neighborhood_radius",
            "separation_radius",
            "home_radius",
        ):
            value = _positive(getattr(self, label), f"flock {label}")
            object.__setattr__(self, label, value)
        for label in (
            "separation_weight",
            "alignment_weight",
            "cohesion_weight",
            "wander_weight",
            "home_weight",
        ):
            value = _nonnegative(getattr(self, label), f"flock {label}")
            object.__setattr__(self, label, value)
        if (
            self.separation_weight
            + self.alignment_weight
            + self.cohesion_weight
            + self.wander_weight
            + self.home_weight
            <= 0.0
        ):
            raise ValueError("flock steering weights must not all be zero")
        for label in (
            "flight_activity_fraction",
            "foraging_activity_fraction",
            "perch_activity_fraction",
            "hunger_fraction",
            "satiety_fraction",
        ):
            value = _unit_interval(getattr(self, label), f"flock {label}")
            object.__setattr__(self, label, value)
        if not self.hunger_fraction <= self.satiety_fraction:
            raise ValueError("flock hunger_fraction must not exceed satiety_fraction")
        for prefix in ("perch_duration", "flight_duration"):
            low = _nonnegative(
                getattr(self, prefix + "_min_seconds"),
                f"flock {prefix}_min_seconds",
            )
            high = _nonnegative(
                getattr(self, prefix + "_max_seconds"),
                f"flock {prefix}_max_seconds",
            )
            if low > high:
                raise ValueError(f"flock {prefix}_min_seconds exceeds maximum")
            object.__setattr__(self, prefix + "_min_seconds", low)
            object.__setattr__(self, prefix + "_max_seconds", high)


__all__ = ["FlockTraits", "ForageTraits", "LifeHistoryTraits", "PopulationTraits"]
