"""Terrain metadata, field bands and the module protocol."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from ..core.chunk import VARIANTS_PER_TERRAIN
from ..fields.sample import FIELD_NAMES, FieldSample

if TYPE_CHECKING:
    from ..core.context import GenerationContext

COMPATIBILITY_HIGH = 0.90
COMPATIBILITY_MEDIUM = 0.55
COMPATIBILITY_LOW = 0.25


def _validate_key(key: object) -> str:
    if not isinstance(key, str) or key == "":
        raise ValueError("terrain key must be a non-empty string")
    if not key.isascii() or not key[0].islower():
        raise ValueError("terrain key must start with a lowercase ASCII letter")
    if any(not (ch.islower() or ch.isdigit() or ch == "_") for ch in key):
        raise ValueError("terrain key may contain only lowercase letters, digits and '_'")
    return key


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _unit_interval(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{label} must be between 0 and 1")
    return number


@dataclass(frozen=True, slots=True)
class FieldBand:
    """A soft field-value interval.

    Values inside ``[minimum, maximum]`` have membership 1.  Outside that
    core, membership falls smoothly to 0 over ``softness`` on each side.
    A softness of zero gives a hard interval.
    """

    field: str
    minimum: float
    maximum: float
    softness: float = 0.0

    def __post_init__(self) -> None:
        if self.field not in FIELD_NAMES:
            raise ValueError(f"unknown field {self.field!r}")
        minimum = self._bound(self.minimum, f"{self.field} minimum")
        maximum = self._bound(self.maximum, f"{self.field} maximum")
        if not minimum < maximum:
            raise ValueError("field band must have minimum < maximum")
        softness = _finite_number(self.softness, f"{self.field} softness")
        if softness < 0.0:
            raise ValueError("field band softness must be non-negative")
        object.__setattr__(self, "minimum", minimum)
        object.__setattr__(self, "maximum", maximum)
        object.__setattr__(self, "softness", softness)

    @staticmethod
    def _bound(value: object, label: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} must be a number")
        number = float(value)
        if math.isnan(number):
            raise ValueError(f"{label} must not be NaN")
        return number

    def membership(self, value: float) -> float:
        """Return a smooth membership in ``[0, 1]`` for one field value."""
        if not math.isfinite(value):
            # Only infinite values can be outside a finite band.
            if math.isnan(value):
                return 0.0
        if self.minimum <= value <= self.maximum:
            return 1.0
        if self.softness <= 0.0:
            return 0.0
        if value < self.minimum:
            inside = value - (self.minimum - self.softness)
        else:
            inside = (self.maximum + self.softness) - value
        if inside <= 0.0:
            return 0.0
        if inside >= self.softness:
            return 1.0
        ratio = inside / self.softness
        return ratio * ratio * (3.0 - 2.0 * ratio)


@dataclass(frozen=True, slots=True)
class TerrainSpec:
    """Static description of one terrain type.

    A module's candidate weight is the product of its field-band memberships.
    ``integrity`` and ``local_integrity`` scale boosts from function sampling
    at chunk and cell scale respectively.  ``compatibility`` is directed: a
    module's own list describes how strongly it shares cells with a target.
    """

    id: int
    key: str
    name: str
    walkable: bool
    variants: int
    integrity: float = 0.0
    local_integrity: float = 0.0
    base_weight: float = 1.0
    habitat: tuple[FieldBand, ...] = ()
    compatibility: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.id, bool) or not isinstance(self.id, int) or self.id < 0:
            raise ValueError("terrain id must be a non-negative integer")
        key = _validate_key(self.key)
        if not isinstance(self.name, str) or self.name.strip() == "":
            raise ValueError("terrain name must be a non-empty string")
        if not isinstance(self.walkable, bool):
            raise ValueError("terrain walkable must be a boolean")
        if (
            isinstance(self.variants, bool)
            or not isinstance(self.variants, int)
            or not 1 <= self.variants <= VARIANTS_PER_TERRAIN
        ):
            raise ValueError(
                f"terrain variants must be between 1 and {VARIANTS_PER_TERRAIN}"
            )
        integrity = _unit_interval(self.integrity, "terrain integrity")
        local_integrity = _unit_interval(
            self.local_integrity, "terrain local_integrity"
        )
        base_weight = _finite_number(self.base_weight, "terrain base_weight")
        if base_weight <= 0.0:
            raise ValueError("terrain base_weight must be positive")
        if isinstance(self.habitat, (str, bytes)) or not isinstance(
            self.habitat, Sequence
        ):
            raise TypeError("terrain habitat must be a sequence of FieldBand")
        habitat = []
        for band in self.habitat:
            if not isinstance(band, FieldBand):
                raise TypeError("terrain habitat entries must be FieldBand")
            habitat.append(band)
        if hasattr(self.compatibility, "items"):
            compatibility_items = tuple(self.compatibility.items())
        else:
            raise TypeError("terrain compatibility must be a mapping")
        compatibility: dict[str, float] = {}
        for target_key, value in compatibility_items:
            target = _validate_key(target_key)
            if target == key:
                raise ValueError("terrain compatibility must not refer to itself")
            compatibility[target] = _unit_interval(
                value, f"compatibility {key}->{target}"
            )
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "integrity", integrity)
        object.__setattr__(self, "local_integrity", local_integrity)
        object.__setattr__(self, "base_weight", base_weight)
        object.__setattr__(self, "habitat", tuple(habitat))
        object.__setattr__(
            self, "compatibility", MappingProxyType(compatibility)
        )

    def membership(self, sample: FieldSample) -> float:
        """Return this terrain's raw field suitability for one sample."""
        value = 1.0
        for band in self.habitat:
            value *= band.membership(sample.value(band.field))
            if value <= 0.0:
                return 0.0
        return value


class TerrainModule(Protocol):
    """One terrain type.

    The generator filters candidates and arbitrates; the module only declares
    its spec and produces the visual variant for a winning cell.
    """

    spec: TerrainSpec

    def generate(
        self, ctx: "GenerationContext", x: int, y: int
    ) -> int:
        ...


__all__ = [
    "COMPATIBILITY_HIGH",
    "COMPATIBILITY_LOW",
    "COMPATIBILITY_MEDIUM",
    "FieldBand",
    "TerrainModule",
    "TerrainSpec",
]
