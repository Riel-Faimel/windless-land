"""Declarative species and behaviour specs for the ecology layer.

P1 only describes and validates ecology data.  Nothing here simulates
populations, consumes energy, breeds animals or builds a food web.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from ...terrain.modules.spec import FieldBand

ROLE_PRODUCER = "producer"
ROLE_CONSUMER = "consumer"
ROLE_DECOMPOSER = "decomposer"
ROLE_STRUCTURE = "structure"
ROLES = (ROLE_PRODUCER, ROLE_CONSUMER, ROLE_DECOMPOSER, ROLE_STRUCTURE)

REPRESENTATION_FIELD = "field"
REPRESENTATION_ENTITY = "entity"
REPRESENTATION_AGENT = "agent"
REPRESENTATIONS = (
    REPRESENTATION_FIELD,
    REPRESENTATION_ENTITY,
    REPRESENTATION_AGENT,
)

# The role/representation table is deliberately explicit.  Producers may be a
# dense field or an entity; consumers are simulated agents; decomposers may be
# represented in any of the three ways; structures are discrete entities.
ROLE_REPRESENTATIONS = MappingProxyType(
    {
        ROLE_PRODUCER: (REPRESENTATION_FIELD, REPRESENTATION_ENTITY),
        ROLE_CONSUMER: (REPRESENTATION_AGENT,),
        ROLE_DECOMPOSER: (
            REPRESENTATION_FIELD,
            REPRESENTATION_ENTITY,
            REPRESENTATION_AGENT,
        ),
        ROLE_STRUCTURE: (REPRESENTATION_ENTITY,),
    }
)

GENE_INHERITANCE_PICK = "pick"
GENE_INHERITANCE_BLEND = "blend"
INHERITANCE_MODES = (GENE_INHERITANCE_PICK, GENE_INHERITANCE_BLEND)


def _validate_key(value: object, label: str) -> str:
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{label} must be a non-empty string")
    if not value.isascii() or not value[0].islower():
        raise ValueError(f"{label} must start with a lowercase ASCII letter")
    if any(not (ch.islower() or ch.isdigit() or ch == "_") for ch in value):
        raise ValueError(f"{label} may contain only lowercase letters, digits and '_'")
    return value


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _nonnegative_number(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if number < 0.0:
        raise ValueError(f"{label} must be non-negative")
    return number


def _positive_number(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if number <= 0.0:
        raise ValueError(f"{label} must be positive")
    return number


def _unit_interval(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{label} must be between 0 and 1")
    return number


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if value < 1:
        raise ValueError(f"{label} must be at least 1")
    return value


def _sequence(value: object, label: str) -> tuple[object, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"{label} must be a sequence")
    return tuple(value)


def _key_tuple(value: object, label: str) -> tuple[str, ...]:
    items = _sequence(value, label)
    result: list[str] = []
    for item in items:
        result.append(_validate_key(item, f"{label} entry"))
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must not contain duplicates")
    return tuple(result)


@dataclass(frozen=True, slots=True)
class HabitatRule:
    """Optional terrain and derived-field restrictions for a species.

    An empty rule adds no restriction beyond the species' own declared
    behaviour.  The bands reuse the terrain layer's :class:`FieldBand` so the
    same soft-membership maths applies to later regional filtering.
    """

    terrains: tuple[str, ...] = ()
    field_bands: tuple[FieldBand, ...] = ()

    def __post_init__(self) -> None:
        terrains = _key_tuple(self.terrains, "habitat terrains")
        bands = _sequence(self.field_bands, "habitat field_bands")
        for band in bands:
            if not isinstance(band, FieldBand):
                raise TypeError("habitat field_bands entries must be FieldBand")
        object.__setattr__(self, "terrains", terrains)
        object.__setattr__(self, "field_bands", tuple(bands))


@dataclass(frozen=True, slots=True)
class GeneSpec:
    """One heritable numeric locus."""

    key: str
    initial: float
    minimum: float
    maximum: float
    mutation_rate: float
    mutation_sigma: float
    inheritance: str = GENE_INHERITANCE_PICK

    def __post_init__(self) -> None:
        key = _validate_key(self.key, "gene key")
        initial = _finite_number(self.initial, f"gene {key!r} initial")
        minimum = _finite_number(self.minimum, f"gene {key!r} minimum")
        maximum = _finite_number(self.maximum, f"gene {key!r} maximum")
        if not minimum < maximum:
            raise ValueError(f"gene {key!r} minimum must be less than maximum")
        if not minimum <= initial <= maximum:
            raise ValueError(f"gene {key!r} initial must be within its range")
        mutation_rate = _unit_interval(
            self.mutation_rate, f"gene {key!r} mutation_rate"
        )
        mutation_sigma = _nonnegative_number(
            self.mutation_sigma, f"gene {key!r} mutation_sigma"
        )
        if (
            not isinstance(self.inheritance, str)
            or self.inheritance not in INHERITANCE_MODES
        ):
            raise ValueError(
                f"gene {key!r} inheritance must be one of {INHERITANCE_MODES}"
            )
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "initial", initial)
        object.__setattr__(self, "minimum", minimum)
        object.__setattr__(self, "maximum", maximum)
        object.__setattr__(self, "mutation_rate", mutation_rate)
        object.__setattr__(self, "mutation_sigma", mutation_sigma)


@dataclass(frozen=True, slots=True)
class EnergySpec:
    """Metabolic parameters used later by the energy system."""

    maintenance: float
    activity: float
    max_reserve: float

    def __post_init__(self) -> None:
        maintenance = _nonnegative_number(self.maintenance, "energy maintenance")
        activity = _nonnegative_number(self.activity, "energy activity")
        max_reserve = _positive_number(self.max_reserve, "energy max_reserve")
        object.__setattr__(self, "maintenance", maintenance)
        object.__setattr__(self, "activity", activity)
        object.__setattr__(self, "max_reserve", max_reserve)


@dataclass(frozen=True, slots=True)
class ReproductionSpec:
    """Reproduction thresholds and timing used later by the life-cycle."""

    min_age: float
    energy_threshold: float
    litter_size: int
    interval: float

    def __post_init__(self) -> None:
        min_age = _nonnegative_number(self.min_age, "reproduction min_age")
        energy_threshold = _nonnegative_number(
            self.energy_threshold, "reproduction energy_threshold"
        )
        litter_size = _positive_int(self.litter_size, "reproduction litter_size")
        interval = _positive_number(self.interval, "reproduction interval")
        object.__setattr__(self, "min_age", min_age)
        object.__setattr__(self, "energy_threshold", energy_threshold)
        object.__setattr__(self, "litter_size", litter_size)
        object.__setattr__(self, "interval", interval)


@dataclass(frozen=True, slots=True)
class BehaviorSpec:
    """Declares which species roles/representations a behaviour supports."""

    key: str
    name: str
    roles: tuple[str, ...]
    representations: tuple[str, ...]

    def __post_init__(self) -> None:
        key = _validate_key(self.key, "behavior key")
        name = _validate_name(self.name, f"behavior {key!r} name")
        roles = _key_tuple(self.roles, f"behavior {key!r} roles")
        representations = _key_tuple(
            self.representations, f"behavior {key!r} representations"
        )
        if not roles:
            raise ValueError(f"behavior {key!r} must allow at least one role")
        if not representations:
            raise ValueError(f"behavior {key!r} must allow at least one representation")
        for role in roles:
            if role not in ROLES:
                raise ValueError(f"behavior {key!r} has unknown role {role!r}")
        for representation in representations:
            if representation not in REPRESENTATIONS:
                raise ValueError(
                    f"behavior {key!r} has unknown representation {representation!r}"
                )
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "roles", roles)
        object.__setattr__(self, "representations", representations)

    def allows(self, role: str, representation: str) -> bool:
        return role in self.roles and representation in self.representations


@dataclass(frozen=True, slots=True)
class SpeciesSpec:
    """Static description of one species.

    Consumers must be agents and must declare a diet plus energy and
    reproduction specs.  Producers, decomposers and structures may omit the
    energy/reproduction specs when they are not simulated as agents.
    """

    key: str
    name: str
    role: str
    representation: str
    habitat: HabitatRule
    mass: float
    behavior: str
    render_key: str
    food_tags: tuple[str, ...] = ()
    diet_tags: tuple[str, ...] = ()
    diet_species: tuple[str, ...] = ()
    genes: tuple[GeneSpec, ...] = ()
    energy: EnergySpec | None = None
    reproduction: ReproductionSpec | None = None

    def __post_init__(self) -> None:
        key = _validate_key(self.key, "species key")
        name = _validate_name(self.name, f"species {key!r} name")
        if not isinstance(self.role, str) or self.role not in ROLES:
            raise ValueError(f"species {key!r} has unknown role {self.role!r}")
        if (
            not isinstance(self.representation, str)
            or self.representation not in REPRESENTATIONS
        ):
            raise ValueError(
                f"species {key!r} has unknown representation {self.representation!r}"
            )
        allowed = ROLE_REPRESENTATIONS[self.role]
        if self.representation not in allowed:
            raise ValueError(
                f"role {self.role!r} does not support representation "
                f"{self.representation!r}; allowed: {allowed}"
            )
        if not isinstance(self.habitat, HabitatRule):
            raise TypeError("species habitat must be a HabitatRule")
        mass = _positive_number(self.mass, f"species {key!r} mass")
        behavior = _validate_key(self.behavior, f"species {key!r} behavior")
        render_key = _validate_name(self.render_key, f"species {key!r} render_key")
        food_tags = _key_tuple(self.food_tags, f"species {key!r} food_tags")
        diet_tags = _key_tuple(self.diet_tags, f"species {key!r} diet_tags")
        diet_species = _key_tuple(self.diet_species, f"species {key!r} diet_species")
        if key in diet_species:
            raise ValueError(f"species {key!r} must not list itself as diet")
        genes = _sequence(self.genes, f"species {key!r} genes")
        gene_keys: set[str] = set()
        for gene in genes:
            if not isinstance(gene, GeneSpec):
                raise TypeError(f"species {key!r} genes entries must be GeneSpec")
            if gene.key in gene_keys:
                raise ValueError(f"species {key!r} has duplicate gene {gene.key!r}")
            gene_keys.add(gene.key)
        if self.energy is not None and not isinstance(self.energy, EnergySpec):
            raise TypeError(f"species {key!r} energy must be an EnergySpec or None")
        if self.reproduction is not None and not isinstance(
            self.reproduction, ReproductionSpec
        ):
            raise TypeError(
                f"species {key!r} reproduction must be a ReproductionSpec or None"
            )
        if (
            self.energy is not None
            and self.reproduction is not None
            and self.reproduction.energy_threshold > self.energy.max_reserve
        ):
            raise ValueError(
                f"species {key!r} reproduction energy_threshold exceeds "
                f"energy max_reserve"
            )
        if self.role == ROLE_CONSUMER:
            if self.energy is None:
                raise ValueError(f"consumer species {key!r} requires energy")
            if self.reproduction is None:
                raise ValueError(f"consumer species {key!r} requires reproduction")
            if not diet_tags and not diet_species:
                raise ValueError(
                    f"consumer species {key!r} must declare diet_tags or diet_species"
                )
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "habitat", self.habitat)
        object.__setattr__(self, "mass", mass)
        object.__setattr__(self, "behavior", behavior)
        object.__setattr__(self, "render_key", render_key)
        object.__setattr__(self, "food_tags", food_tags)
        object.__setattr__(self, "diet_tags", diet_tags)
        object.__setattr__(self, "diet_species", diet_species)
        object.__setattr__(self, "genes", tuple(genes))
        object.__setattr__(self, "energy", self.energy)
        object.__setattr__(self, "reproduction", self.reproduction)


class SpeciesModule(Protocol):
    """A species definition.  P1 only requires a static spec."""

    spec: SpeciesSpec


class BehaviorSystem(Protocol):
    """A behaviour definition.  P1 only requires a static spec."""

    spec: BehaviorSpec


__all__ = [
    "GENE_INHERITANCE_BLEND",
    "GENE_INHERITANCE_PICK",
    "GeneSpec",
    "HabitatRule",
    "INHERITANCE_MODES",
    "REPRESENTATION_AGENT",
    "REPRESENTATION_ENTITY",
    "REPRESENTATION_FIELD",
    "REPRESENTATIONS",
    "ROLES",
    "ROLE_CONSUMER",
    "ROLE_DECOMPOSER",
    "ROLE_PRODUCER",
    "ROLE_REPRESENTATIONS",
    "ROLE_STRUCTURE",
    "BehaviorSpec",
    "BehaviorSystem",
    "EnergySpec",
    "ReproductionSpec",
    "SpeciesModule",
    "SpeciesSpec",
]
