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

The structures are deliberately minimal placeholders for P4 (food web
sampling) and P5 (per-agent energy, feeding, reproduction and genetics); they
only carry the carrying-capacity inputs P2 needs.
"""

from __future__ import annotations

import math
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


__all__ = ["ForageTraits", "PopulationTraits"]
