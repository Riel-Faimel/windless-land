"""Server-authoritative, module-driven static world entities.

P3 replaces hard-coded tree/raspberry branches with a small protocol:
:class:`EntitySpec` declares placement density, terrain habitat, variant count,
blocking/harvest/regrowth flags and the matching ecology role.  An
:class:`EntityModule` exposes one spec; :class:`EntityRegistry` validates the
modules (and, when linked, their ecology species declarations).  The default
modules are tree, raspberry bush, rock and stump.

Entities are still materialized lazily per chunk from the world's
:class:`SeedTree`, so the same seed produces the same entities at the same
places.  Trees additionally read the world's pure climate fields: their local
suitability comes from solar energy, temperature and humidity, is modulated by
a low-frequency, seed-derived forest-cover field, and selects broadleaf or
conifer canopy variants by climate.  Raspberry, rock and stump placement
keeps the original seed labels, densities, variants and per-chunk ID
counters, so already populated chunks and their saved payloads remain
authoritative.  Rocks and stumps only use the remaining free cells of a chunk
populated by P3 or later.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from .ecology.core.registry import EcologyRegistry
from .ecology.core.spec import (
    REPRESENTATION_ENTITY,
    ROLE_PRODUCER,
    ROLE_STRUCTURE,
)
from .ecology.defaults import DEFAULT_ECOLOGY_REGISTRY
from .terrain import (
    CHUNK_SIZE,
    DEFAULT_GENERATOR_ID,
    Chunk,
    chunk_key,
    get_generator,
    parse_chunk_key,
)
from .terrain.root.derive import SeedTree
from .validation import require_int

TREE_KIND = "tree"
RASPBERRY_BUSH_KIND = "raspberry_bush"
ROCK_KIND = "rock"
STUMP_KIND = "stump"

TREE_VARIANTS = 4
RASPBERRY_BUSH_VARIANTS = 3
ROCK_VARIANTS = 4
STUMP_VARIANTS = 3

#: What a harvested raspberry bush yields (the inventory layer owns the item).
HARVEST_ITEM_ID = "raspberry"
#: Default wall-clock seconds until a picked raspberry bush is mature again.
RASPBERRY_REGROW_SECONDS = 60.0
#: Per-cell probabilities on eligible terrain.  ``TREE_DENSITY`` is the
#: optimal-condition upper bound for climate-aware trees; bush/rock/stump
#: densities are unchanged.
TREE_DENSITY = 0.012
#: Climate-dependent tree placement.  ``TREE_DENSITY`` stays the upper bound:
#: at optimal climate and full forest cover the per-cell probability equals it.
#: Each climate factor is a smoothstep from zero at the minimum to one at the
#: optimum, so no hard climate branch is needed for density itself.
TREE_TEMPERATURE_MIN = 0.22
TREE_TEMPERATURE_OPTIMUM = 0.50
TREE_HUMIDITY_MIN = 0.15
TREE_HUMIDITY_OPTIMUM = 0.55
TREE_SOLAR_ENERGY_MIN = 4.70
TREE_SOLAR_ENERGY_OPTIMUM = 6.30
#: Below either threshold a tree uses the layered conifer canopy variants
#: (1/3); otherwise it uses the broadleaf variants (0/2).  This is an
#: appearance/adaptation split, not a second suitability gate.
TREE_CONIFER_BELOW_TEMPERATURE = 0.42
TREE_CONIFER_BELOW_SOLAR_ENERGY = 5.80
#: Low-frequency forest-cover lattice, in world cells (~6 chunks wide).  Raw
#: value noise is smoothly interpolated between lattice corners and shaped by
#: the open/closed thresholds; trees cluster where the cover field is high.
FOREST_COVER_CELL_SIZE = 96
FOREST_COVER_OPEN = 0.28
FOREST_COVER_CLOSED = 0.72
FOREST_COVER_LABEL = "entities/v2/forest-cover"
#: Tree habitat is limited to open grassland and cold tundra; snow is never a
#: tree habitat and the climate envelope keeps polar cells treeless.
TREE_TERRAINS = ("grass", "tundra")
RASPBERRY_BUSH_DENSITY = 0.010
ROCK_DENSITY = 0.008
STUMP_DENSITY = 0.005
#: SeedTree labels.  Tree/bush labels are unchanged from pre-P3 worlds.
TREE_LABEL = "entities/v1/woodland"
RASPBERRY_BUSH_LABEL = "entities/v1/raspberry-bush"
ROCK_LABEL = "entities/v1/rock"
STUMP_LABEL = "entities/v1/stump"
ENTITY_VARIANT_LABEL = "entities/v1/variant"
MAX_ENTITY_ID_LENGTH = 128

_HARVEST_NEIGHBORS = (
    (1, 0),
    (-1, 0),
    (0, 1),
    (0, -1),
    (1, 1),
    (-1, 1),
    (1, -1),
    (-1, -1),
)


def _normalize_key(value: Any, label: str = "entity key") -> str:
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{label} must be a non-empty string")
    if not value.isascii() or not value[0].islower():
        raise ValueError(f"{label} must start with a lowercase ASCII letter")
    if any(not (ch.islower() or ch.isdigit() or ch == "_") for ch in value):
        raise ValueError(f"{label} may contain only lowercase letters, digits and '_'")
    return value


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _normalize_entity_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("entity id must be a string")
    clean = value.strip()
    if clean == "":
        raise ValueError("entity id must not be empty")
    if len(clean) > MAX_ENTITY_ID_LENGTH:
        raise ValueError(
            f"entity id must be at most {MAX_ENTITY_ID_LENGTH} characters"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise ValueError("entity id must not contain control characters")
    return clean


def _normalize_regrow_seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("regrow seconds must be a number")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0.0:
        raise ValueError("regrow seconds must be finite and positive")
    return seconds


def _normalize_timestamp(value: Any, label: str = "timestamp") -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number or null")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _materialize(items: Iterable[Any], label: str) -> tuple[Any, ...]:
    if isinstance(items, (str, bytes)):
        raise TypeError(f"{label} must be an iterable, not a string")
    try:
        return tuple(items)
    except TypeError as error:
        raise TypeError(f"{label} must be an iterable") from error


def _smoothstep01(value: float) -> float:
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    return value * value * (3.0 - 2.0 * value)


def _climate_ramp(value: float, minimum: float, optimum: float) -> float:
    """Return zero at or below ``minimum`` and one at or above ``optimum``."""
    if value <= minimum:
        return 0.0
    if value >= optimum:
        return 1.0
    return _smoothstep01((value - minimum) / (optimum - minimum))


def tree_suitability(
    sample: Any,
    terrain_key: str | None = None,
    terrains: Sequence[str] | None = None,
) -> float:
    """Return deterministic local tree suitability in ``0..1``.

    ``sample`` is a field sample with ``solar_energy``, ``temperature`` and
    ``humidity`` (normally a
    :class:`~adventure.terrain.fields.sample.FieldSample`).  The result is the
    product of three climate ramps: annual clear-sky insolation, temperature
    and humidity.  When ``terrain_key`` is supplied, terrain outside ``terrains``
    (default :data:`TREE_TERRAINS`) is an immediate zero.  The function is
    pure and deterministic: the same sample always yields the same value.
    """
    if terrain_key is not None:
        allowed = TREE_TERRAINS if terrains is None else terrains
        if terrain_key not in allowed:
            return 0.0
    temperature = float(getattr(sample, "temperature"))
    humidity = float(getattr(sample, "humidity"))
    solar_energy = float(getattr(sample, "solar_energy"))
    if not (
        math.isfinite(temperature)
        and math.isfinite(humidity)
        and math.isfinite(solar_energy)
    ):
        return 0.0
    return (
        _climate_ramp(temperature, TREE_TEMPERATURE_MIN, TREE_TEMPERATURE_OPTIMUM)
        * _climate_ramp(humidity, TREE_HUMIDITY_MIN, TREE_HUMIDITY_OPTIMUM)
        * _climate_ramp(
            solar_energy, TREE_SOLAR_ENERGY_MIN, TREE_SOLAR_ENERGY_OPTIMUM
        )
    )


def forest_cover(seed_tree: SeedTree, x: int, y: int) -> float:
    """Return the low-frequency forest-cover field in ``0..1``.

    Raw value noise lives on a 96-cell lattice derived from the world's
    :class:`SeedTree`; bilinear smoothstep interpolation gives continuous
    patches several chunks wide and independent of chunk boundaries.  The
    open/closed thresholds shape the raw noise into sparse clearings and
    closed-canopy patches.  Pure and deterministic per seed/coordinate.
    """
    size = FOREST_COVER_CELL_SIZE
    index_x, fraction_x = divmod(int(x), size)
    index_y, fraction_y = divmod(int(y), size)
    u = _smoothstep01(fraction_x / size)
    v = _smoothstep01(fraction_y / size)
    v00 = seed_tree.unit(FOREST_COVER_LABEL, index_x, index_y)
    v10 = seed_tree.unit(FOREST_COVER_LABEL, index_x + 1, index_y)
    v01 = seed_tree.unit(FOREST_COVER_LABEL, index_x, index_y + 1)
    v11 = seed_tree.unit(FOREST_COVER_LABEL, index_x + 1, index_y + 1)
    top = v00 + (v10 - v00) * u
    bottom = v01 + (v11 - v01) * u
    raw = top + (bottom - top) * v
    return _smoothstep01(
        (raw - FOREST_COVER_OPEN) / (FOREST_COVER_CLOSED - FOREST_COVER_OPEN)
    )


def tree_probability(
    sample: Any,
    cover: float,
    *,
    density: float = TREE_DENSITY,
    terrain_key: str | None = None,
    terrains: Sequence[str] | None = None,
) -> float:
    """Return the per-cell tree probability ``density * suitability * cover``.

    ``cover`` is clamped to ``0..1``.  Because both factors are in ``0..1``,
    ``density`` remains the upper bound attained only at optimal climate and
    full cover.
    """
    if not 0.0 <= float(cover) <= 1.0:
        cover = max(0.0, min(1.0, float(cover)))
    return (
        float(density)
        * tree_suitability(sample, terrain_key, terrains)
        * float(cover)
    )


def tree_is_conifer(sample: Any) -> bool:
    """Return whether *sample*'s climate selects conifer canopy variants."""
    return (
        float(getattr(sample, "temperature")) < TREE_CONIFER_BELOW_TEMPERATURE
        or float(getattr(sample, "solar_energy"))
        < TREE_CONIFER_BELOW_SOLAR_ENERGY
    )


def tree_variant(
    seed_tree: SeedTree,
    variant_label: str,
    x: int,
    y: int,
    sample: Any,
) -> int:
    """Pick a deterministic tree variant: conifer 1/3 in cold, broadleaf 0/2 warm.

    The seed draw selects one of the two canopy shapes in the appropriate
    family, so cool and warm trees differ only by the low bit and never mix
    broadleaf and conifer art within the wrong climate.
    """
    half = TREE_VARIANTS // 2
    shape = min(half - 1, int(seed_tree.unit(variant_label, x, y) * half))
    return shape * 2 + (1 if tree_is_conifer(sample) else 0)


@dataclass(frozen=True, slots=True)
class EntitySpec:
    """Static declaration of one entity kind.

    Placement is data-driven.  Most kinds place when
    ``SeedTree.unit(seed_label, x, y) < density`` and choose a variant with
    ``SeedTree.unit(variant_label, x, y)``.  Trees instead use the climate
    suitability and forest-cover field (see :func:`tree_probability`) with
    ``density`` as the optimal-condition upper bound, and
    :func:`tree_variant` for their climate-appropriate canopy family.
    ``blocking``, ``harvestable``, ``regrows`` and ``regrowth_seconds`` replace
    previous per-kind branches.  ``ecology_role`` / ``ecology_behavior`` must
    match the same-key entity species in an ecology registry linked to the
    entity registry.
    """

    key: str
    name: str
    variants: int
    terrains: tuple[str, ...]
    density: float
    blocking: bool = True
    harvestable: bool = False
    harvest_item: str | None = None
    regrows: bool = False
    regrowth_seconds: float | None = None
    ecology_role: str = ROLE_STRUCTURE
    ecology_behavior: str = "structure"
    seed_label: str | None = None
    variant_label: str | None = None

    def __post_init__(self) -> None:
        key = _normalize_key(self.key)
        if not isinstance(self.name, str) or self.name.strip() == "":
            raise ValueError("entity name must be a non-empty string")
        if (
            isinstance(self.variants, bool)
            or not isinstance(self.variants, int)
            or self.variants < 1
        ):
            raise ValueError("entity variants must be a positive integer")
        if isinstance(self.terrains, (str, bytes)) or not isinstance(
            self.terrains, Sequence
        ):
            raise TypeError("entity terrains must be a sequence of terrain keys")
        terrains: list[str] = []
        for terrain in self.terrains:
            terrains.append(_normalize_key(terrain, "entity terrain"))
        if not terrains:
            raise ValueError("entity terrains must not be empty")
        if len(set(terrains)) != len(terrains):
            raise ValueError("entity terrains must not contain duplicates")
        density = _finite_number(self.density, "entity density")
        if not 0.0 < density <= 1.0:
            raise ValueError("entity density must be in (0, 1]")
        for label, flag in (
            ("blocking", self.blocking),
            ("harvestable", self.harvestable),
            ("regrows", self.regrows),
        ):
            if not isinstance(flag, bool):
                raise ValueError(f"entity {label} must be a boolean")
        if self.harvestable:
            if (
                not isinstance(self.harvest_item, str)
                or self.harvest_item.strip() == ""
            ):
                raise ValueError("a harvestable entity requires harvest_item")
        elif self.harvest_item is not None:
            raise ValueError("harvest_item is only valid when harvestable is true")
        if self.regrows and not self.harvestable:
            raise ValueError("a regrowing entity must be harvestable")
        if self.regrows:
            if self.regrowth_seconds is None:
                raise ValueError("a regrowing entity requires regrowth_seconds")
            regrowth_seconds = _normalize_regrow_seconds(self.regrowth_seconds)
        else:
            if self.regrowth_seconds is not None:
                raise ValueError(
                    "regrowth_seconds is only valid when regrows is true"
                )
            regrowth_seconds = None
        if self.ecology_role not in (ROLE_PRODUCER, ROLE_STRUCTURE):
            raise ValueError(
                "entity ecology_role must be producer or structure"
            )
        ecology_behavior = _normalize_key(
            self.ecology_behavior, "entity ecology_behavior"
        )
        seed_label = (
            f"entities/v1/{key}" if self.seed_label is None else self.seed_label
        )
        variant_label = (
            f"{ENTITY_VARIANT_LABEL}/{key}"
            if self.variant_label is None
            else self.variant_label
        )
        for label, value in (
            ("seed_label", seed_label),
            ("variant_label", variant_label),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"entity {label} must be a non-empty string")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "terrains", tuple(terrains))
        object.__setattr__(self, "density", density)
        object.__setattr__(self, "regrowth_seconds", regrowth_seconds)
        object.__setattr__(self, "ecology_behavior", ecology_behavior)
        object.__setattr__(self, "seed_label", seed_label)
        object.__setattr__(self, "variant_label", variant_label)


class EntityModule(Protocol):
    """One entity module.  P3 only requires a static :class:`EntitySpec`."""

    spec: EntitySpec


@dataclass(frozen=True, slots=True)
class EntityModuleData:
    """Convenience concrete module for data-only entity declarations."""

    spec: EntitySpec


class EntityRegistry:
    """Validated, immutable collection of entity modules."""

    __slots__ = ("_modules", "_by_key", "_specs", "_ecology_registry")

    def __init__(
        self,
        modules: Iterable[EntityModule],
        ecology_registry: EcologyRegistry | None = None,
        terrain_registry: Any | None = None,
    ) -> None:
        materialized = _materialize(modules, "entity modules")
        by_key: dict[str, EntityModule] = {}
        for module in materialized:
            spec = getattr(module, "spec", None)
            if not isinstance(spec, EntitySpec):
                raise TypeError(
                    "entity modules must expose an EntitySpec as .spec"
                )
            if spec.key in by_key:
                raise ValueError(f"duplicate entity key {spec.key!r}")
            by_key[spec.key] = module
        if terrain_registry is None:
            terrain_registry = get_generator(DEFAULT_GENERATOR_ID).registry
        terrain_modules = getattr(terrain_registry, "modules", None)
        if terrain_modules is None:
            raise TypeError(
                "terrain_registry must expose a modules sequence or be None"
            )
        terrain_keys = {module.spec.key for module in terrain_modules}
        for module in materialized:
            spec = module.spec
            unknown = sorted(set(spec.terrains) - terrain_keys)
            if unknown:
                raise ValueError(
                    f"entity {spec.key!r} references unknown terrain keys "
                    f"{unknown!r}"
                )
        if ecology_registry is not None:
            if not isinstance(ecology_registry, EcologyRegistry):
                raise TypeError("ecology_registry must be an EcologyRegistry or None")
            for module in materialized:
                spec = module.spec
                try:
                    species_module = ecology_registry.get_species(spec.key)
                except ValueError as error:
                    raise ValueError(
                        f"entity {spec.key!r} has no ecology species with the same key"
                    ) from error
                species = species_module.spec
                if species.role != spec.ecology_role:
                    raise ValueError(
                        f"entity {spec.key!r} ecology role {spec.ecology_role!r} "
                        f"does not match species role {species.role!r}"
                    )
                if species.behavior != spec.ecology_behavior:
                    raise ValueError(
                        f"entity {spec.key!r} ecology behavior {spec.ecology_behavior!r} "
                        f"does not match species behavior {species.behavior!r}"
                    )
                if species.representation != REPRESENTATION_ENTITY:
                    raise ValueError(
                        f"entity species {spec.key!r} must use the entity representation"
                    )
                if (
                    getattr(species_module, "forage", None) is not None
                    or getattr(species_module, "population", None) is not None
                ):
                    raise ValueError(
                        f"entity species {spec.key!r} must not carry "
                        "ForageTraits or PopulationTraits"
                    )
        self._modules = materialized
        self._by_key = by_key
        self._specs = tuple(module.spec for module in materialized)
        self._ecology_registry = ecology_registry

    @property
    def ecology_registry(self) -> EcologyRegistry | None:
        return self._ecology_registry

    @property
    def modules(self) -> tuple[EntityModule, ...]:
        return self._modules

    @property
    def specs(self) -> tuple[EntitySpec, ...]:
        return self._specs

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(spec.key for spec in self._specs)

    def get(self, key: str) -> EntityModule:
        if not isinstance(key, str) or key not in self._by_key:
            raise ValueError(f"unknown entity kind {key!r}")
        return self._by_key[key]

    def get_by_key(self, key: str) -> EntityModule:
        return self.get(key)

    def get_spec(self, key: str) -> EntitySpec:
        return self.get(key).spec

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._by_key

    def validate_kind(self, key: object) -> str:
        if not isinstance(key, str) or key not in self._by_key:
            raise ValueError(f"unknown entity kind {key!r}")
        return key

    def variant_count(self, key: str) -> int:
        return self.get_spec(key).variants

    def is_blocking(self, key: str) -> bool:
        return self.get_spec(key).blocking

    def is_harvestable(self, key: str) -> bool:
        return self.get_spec(key).harvestable


# ---------------------------------------------------------------- default modules

TREE_SPEC = EntitySpec(
    key=TREE_KIND,
    name="Tree",
    variants=TREE_VARIANTS,
    terrains=TREE_TERRAINS,
    density=TREE_DENSITY,
    blocking=True,
    harvestable=False,
    ecology_role=ROLE_PRODUCER,
    ecology_behavior="sessile_producer",
    seed_label=TREE_LABEL,
)

RASPBERRY_BUSH_SPEC = EntitySpec(
    key=RASPBERRY_BUSH_KIND,
    name="Raspberry bush",
    variants=RASPBERRY_BUSH_VARIANTS,
    terrains=("grass", "wetland"),
    density=RASPBERRY_BUSH_DENSITY,
    blocking=False,
    harvestable=True,
    harvest_item=HARVEST_ITEM_ID,
    regrows=True,
    regrowth_seconds=RASPBERRY_REGROW_SECONDS,
    ecology_role=ROLE_PRODUCER,
    ecology_behavior="sessile_producer",
    seed_label=RASPBERRY_BUSH_LABEL,
)

ROCK_SPEC = EntitySpec(
    key=ROCK_KIND,
    name="Rock",
    variants=ROCK_VARIANTS,
    terrains=("grass", "wetland"),
    density=ROCK_DENSITY,
    blocking=True,
    harvestable=False,
    ecology_role=ROLE_STRUCTURE,
    ecology_behavior="structure",
    seed_label=ROCK_LABEL,
)

STUMP_SPEC = EntitySpec(
    key=STUMP_KIND,
    name="Stump",
    variants=STUMP_VARIANTS,
    terrains=("grass", "wetland"),
    density=STUMP_DENSITY,
    blocking=True,
    harvestable=False,
    ecology_role=ROLE_STRUCTURE,
    ecology_behavior="structure",
    seed_label=STUMP_LABEL,
)

DEFAULT_ENTITY_SPECS = (
    TREE_SPEC,
    RASPBERRY_BUSH_SPEC,
    ROCK_SPEC,
    STUMP_SPEC,
)
DEFAULT_ENTITY_MODULES = tuple(
    EntityModuleData(spec) for spec in DEFAULT_ENTITY_SPECS
)
DEFAULT_ENTITY_REGISTRY = EntityRegistry(
    DEFAULT_ENTITY_MODULES,
    ecology_registry=DEFAULT_ECOLOGY_REGISTRY,
    terrain_registry=get_generator(DEFAULT_GENERATOR_ID).registry,
)

ENTITY_KINDS = tuple(spec.key for spec in DEFAULT_ENTITY_SPECS)
ENTITY_VARIANTS = {spec.key: spec.variants for spec in DEFAULT_ENTITY_SPECS}
ENTITY_TERRAINS = {
    spec.key: frozenset(spec.terrains) for spec in DEFAULT_ENTITY_SPECS
}


@dataclass(frozen=True, slots=True)
class Entity:
    """One placed world entity."""

    entity_id: str
    entity_kind: str
    x: int
    y: int
    variant: int = 0
    mature: bool = True
    regrow_at: float | None = None
    spec: EntitySpec | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "entity_id", _normalize_entity_id(self.entity_id))
        spec = self.spec
        if spec is None:
            spec = DEFAULT_ENTITY_REGISTRY.get_spec(self.entity_kind)
        elif not isinstance(spec, EntitySpec):
            raise TypeError("entity spec must be an EntitySpec or None")
        elif spec.key != self.entity_kind:
            raise ValueError("entity kind does not match its entity spec")
        object.__setattr__(self, "spec", spec)
        require_int(self.x, "entity.x")
        require_int(self.y, "entity.y")
        variant = require_int(self.variant, "entity.variant")
        if not 0 <= variant < spec.variants:
            raise ValueError(
                f"entity variant {variant} is outside {self.entity_kind!r} "
                f"(0..{spec.variants - 1})"
            )
        if not isinstance(self.mature, bool):
            raise ValueError("entity.mature must be a boolean")
        regrow_at = _normalize_timestamp(self.regrow_at, "entity.regrowAt")
        if not spec.harvestable:
            mature = True
            regrow_at = None
        else:
            mature = self.mature
            if mature:
                regrow_at = None
            elif spec.regrows:
                if regrow_at is None:
                    raise ValueError(
                        f"an immature {self.entity_kind!r} entity requires regrowAt"
                    )
            elif regrow_at is not None:
                raise ValueError(
                    f"{self.entity_kind!r} does not regrow and cannot have regrowAt"
                )
        object.__setattr__(self, "mature", mature)
        object.__setattr__(self, "regrow_at", regrow_at)

    @property
    def kind(self) -> str:
        return self.entity_kind

    @property
    def blocking(self) -> bool:
        return self.spec.blocking

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.entity_id,
            "kind": self.entity_kind,
            "x": self.x,
            "y": self.y,
            "variant": self.variant,
        }
        if self.spec.harvestable or self.spec.regrows:
            payload["mature"] = self.mature
            payload["regrowAt"] = self.regrow_at
        return payload

    @classmethod
    def from_dict(
        cls,
        payload: Any,
        registry: EntityRegistry | None = None,
    ) -> "Entity":
        if not isinstance(payload, dict):
            raise ValueError("entity payload must be an object")
        required = {"id", "kind", "x", "y", "variant"}
        missing = sorted(required - set(payload))
        if missing:
            raise ValueError(f"entity payload is missing fields: {', '.join(missing)}")
        kind = payload["kind"]
        resolved_registry = (
            DEFAULT_ENTITY_REGISTRY if registry is None else registry
        )
        if not isinstance(resolved_registry, EntityRegistry):
            raise TypeError("entity registry must be an EntityRegistry or None")
        spec = resolved_registry.get_spec(kind)
        entity_id = payload["id"]
        x = payload["x"]
        y = payload["y"]
        variant = payload["variant"]
        if spec.harvestable or spec.regrows:
            for key in ("mature", "regrowAt"):
                if key not in payload:
                    raise ValueError(
                        f"entity payload is missing fields: {key}"
                    )
            mature = payload["mature"]
            regrow_at = payload["regrowAt"]
        else:
            mature = True
            regrow_at = None
        if not isinstance(mature, bool):
            raise ValueError("entity.mature must be a boolean")
        return cls(
            entity_id=entity_id,
            entity_kind=kind,
            x=x,
            y=y,
            variant=variant,
            mature=mature,
            regrow_at=regrow_at,
            spec=spec,
        )


class EntityManager:
    """Owns placed entities, lazy per-chunk population and generic regrowth."""

    def __init__(
        self,
        seed_tree: SeedTree,
        terrain: Any,
        *,
        state: Mapping[str, Any] | None = None,
        regrow_seconds: float | None = None,
        registry: EntityRegistry | None = None,
        field_sampler: Callable[[int, int], Any] | None = None,
    ) -> None:
        self._seed_tree = seed_tree
        self._terrain = terrain
        self._registry = (
            DEFAULT_ENTITY_REGISTRY if registry is None else registry
        )
        if not isinstance(self._registry, EntityRegistry):
            raise TypeError("entity registry must be an EntityRegistry or None")
        if field_sampler is not None and not callable(field_sampler):
            raise TypeError("field_sampler must be callable or None")
        self._field_sampler = field_sampler
        self._regrow_seconds = (
            None if regrow_seconds is None else _normalize_regrow_seconds(regrow_seconds)
        )
        self._entities: dict[str, Entity] = {}
        self._by_cell: dict[tuple[int, int], str] = {}
        self._populated: set[tuple[int, int]] = set()
        if state is not None:
            self._load(state)

    # -------------------------------------------------------------- configuration

    @property
    def registry(self) -> EntityRegistry:
        return self._registry

    @property
    def regrow_seconds(self) -> float:
        """Legacy global override/getter used by the raspberry regrowth API."""
        if self._regrow_seconds is not None:
            return self._regrow_seconds
        return float(RASPBERRY_REGROW_SECONDS)

    @regrow_seconds.setter
    def regrow_seconds(self, value: Any) -> None:
        self._regrow_seconds = _normalize_regrow_seconds(value)

    def _resolve_regrow_seconds(
        self, spec: EntitySpec, explicit: float | None
    ) -> float:
        if explicit is not None:
            return _normalize_regrow_seconds(explicit)
        if self._regrow_seconds is not None:
            return self._regrow_seconds
        if spec.regrowth_seconds is None:
            raise ValueError(f"entity {spec.key!r} has no regrowth_seconds")
        return spec.regrowth_seconds

    def _field_sample_at(self, x: int, y: int) -> Any:
        """Return the pure climate sample at one cell, or ``None`` if absent."""
        if self._field_sampler is not None:
            return self._field_sampler(x, y)
        field_model = getattr(self._terrain, "field_model", None)
        sampler = getattr(field_model, "sample", None)
        if callable(sampler):
            return sampler(x, y)
        return None

    # -------------------------------------------------------------- access

    @property
    def entities(self) -> tuple[Entity, ...]:
        return tuple(self._entities[key] for key in sorted(self._entities))

    @property
    def populated_chunks(self) -> tuple[tuple[int, int], ...]:
        return tuple(sorted(self._populated))

    def is_populated(self, cx: int, cy: int) -> bool:
        return (cx, cy) in self._populated

    def get(self, entity_id: str) -> Entity | None:
        return self._entities.get(entity_id)

    def at(self, x: int, y: int) -> Entity | None:
        entity_id = self._by_cell.get((x, y))
        return None if entity_id is None else self._entities.get(entity_id)

    def blocking_at(self, x: int, y: int) -> Entity | None:
        entity = self.at(x, y)
        if entity is not None and entity.spec.blocking:
            return entity
        return None

    def entities_at(self, x: int, y: int) -> tuple[Entity, ...]:
        entity = self.at(x, y)
        return () if entity is None else (entity,)

    def in_rect(self, x0: int, y0: int, x1: int, y1: int) -> list[Entity]:
        return [
            entity
            for entity in self.entities
            if x0 <= entity.x <= x1 and y0 <= entity.y <= y1
        ]

    # -------------------------------------------------------------- lazy population

    def populate_chunk(
        self,
        chunk: Chunk,
        occupied: Iterable[tuple[int, int]] = (),
    ) -> bool:
        """Place this chunk's entities once; return whether it was new."""
        key = (chunk.cx, chunk.cy)
        if key in self._populated:
            return False
        blocked = set(occupied)
        registry = self._terrain.registry
        next_indices: dict[str, int] = {}
        for local_y in range(CHUNK_SIZE):
            y = chunk.cy * CHUNK_SIZE + local_y
            for local_x in range(CHUNK_SIZE):
                x = chunk.cx * CHUNK_SIZE + local_x
                if (x, y) in blocked:
                    continue
                module, _variant = registry.decode(chunk.tile(local_x, local_y))
                terrain_key = module.spec.key
                for entity_module in self._registry.modules:
                    spec = entity_module.spec
                    if terrain_key not in spec.terrains:
                        continue
                    roll = self._seed_tree.unit(spec.seed_label, x, y)
                    if roll >= spec.density:
                        continue
                    if spec.key == TREE_KIND:
                        # Trees use actual climate fields and the low-frequency
                        # cover field; see tree_suitability/tree_probability.
                        sample = self._field_sample_at(x, y)
                        if sample is None:
                            continue
                        cover = forest_cover(self._seed_tree, x, y)
                        chance = tree_probability(
                            sample,
                            cover,
                            density=spec.density,
                            terrain_key=terrain_key,
                            terrains=spec.terrains,
                        )
                        if roll >= chance:
                            continue
                        variant = tree_variant(
                            self._seed_tree,
                            spec.variant_label,
                            x,
                            y,
                            sample,
                        )
                    else:
                        variant = int(
                            self._seed_tree.unit(spec.variant_label, x, y)
                            * spec.variants
                        )
                    index = next_indices.get(spec.key, 0)
                    next_indices[spec.key] = index + 1
                    entity = Entity(
                        f"{spec.key}:{chunk.cx}:{chunk.cy}:{index}",
                        spec.key,
                        x,
                        y,
                        variant,
                        spec=spec,
                    )
                    self._add(entity)
                    break
        self._populated.add(key)
        return True

    def _add(self, entity: Entity) -> None:
        if entity.entity_id in self._entities:
            raise ValueError(f"duplicate entity id {entity.entity_id!r}")
        cell = (entity.x, entity.y)
        if cell in self._by_cell:
            raise ValueError(f"duplicate entity cell {cell!r}")
        self._entities[entity.entity_id] = entity
        self._by_cell[cell] = entity.entity_id

    # -------------------------------------------------------------- harvest / regrow

    def harvest_at(
        self,
        x: int,
        y: int,
        now: float,
        regrow_seconds: float | None = None,
    ) -> Entity | None:
        """Pick a mature harvestable entity on exactly one cell."""
        entity = self.at(x, y)
        if entity is None or not entity.spec.harvestable or not entity.mature:
            return None
        regrow_at: float | None = None
        if entity.spec.regrows:
            seconds = self._resolve_regrow_seconds(entity.spec, regrow_seconds)
            regrow_at = float(now) + seconds
        picked = replace(entity, mature=False, regrow_at=regrow_at)
        self._entities[entity.entity_id] = picked
        return picked

    def harvest_near(
        self,
        x: int,
        y: int,
        now: float,
        regrow_seconds: float | None = None,
    ) -> Entity | None:
        """Pick the first mature harvestable entity on the cell or a neighbor."""
        for dx, dy in ((0, 0), *_HARVEST_NEIGHBORS):
            picked = self.harvest_at(x + dx, y + dy, now, regrow_seconds)
            if picked is not None:
                return picked
        return None

    def regrow(self, now: float) -> int:
        """Return the number of picked regrowing entities mature at *now*."""
        count = 0
        for entity_id in sorted(self._entities):
            entity = self._entities[entity_id]
            if (
                entity.spec.regrows
                and not entity.mature
                and entity.regrow_at is not None
                and now >= entity.regrow_at
            ):
                self._entities[entity_id] = replace(
                    entity, mature=True, regrow_at=None
                )
                count += 1
        return count

    # -------------------------------------------------------------- persistence

    def to_payload(self) -> dict[str, Any]:
        return {
            "populatedChunks": [
                chunk_key(cx, cy) for cx, cy in sorted(self._populated)
            ],
            "list": [entity.to_dict() for entity in self.entities],
        }

    def _load(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("entities state must be an object")
        for key in ("populatedChunks", "list"):
            if key not in state:
                raise ValueError(f"entities state is missing {key}")
        raw_chunks = state["populatedChunks"]
        if not isinstance(raw_chunks, list):
            raise ValueError("entities.populatedChunks must be a list")
        populated: set[tuple[int, int]] = set()
        for key in raw_chunks:
            try:
                cx, cy = parse_chunk_key(key)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid entities populated chunk {key!r}"
                ) from error
            populated.add((cx, cy))
        raw_items = state["list"]
        if not isinstance(raw_items, list):
            raise ValueError("entities.list must be a list")
        seen_cells: set[tuple[int, int]] = set()
        for item in raw_items:
            entity = Entity.from_dict(item, registry=self._registry)
            cell = (entity.x, entity.y)
            if cell in seen_cells:
                raise ValueError(f"duplicate entity cell {cell!r}")
            seen_cells.add(cell)
            self._add(entity)
            populated.add((entity.x // CHUNK_SIZE, entity.y // CHUNK_SIZE))
        self._populated = populated


__all__ = [
    "DEFAULT_ENTITY_MODULES",
    "DEFAULT_ENTITY_REGISTRY",
    "DEFAULT_ENTITY_SPECS",
    "ENTITY_KINDS",
    "ENTITY_TERRAINS",
    "ENTITY_VARIANTS",
    "FOREST_COVER_CELL_SIZE",
    "FOREST_COVER_CLOSED",
    "FOREST_COVER_LABEL",
    "FOREST_COVER_OPEN",
    "Entity",
    "EntityManager",
    "EntityModule",
    "EntityModuleData",
    "EntityRegistry",
    "EntitySpec",
    "HARVEST_ITEM_ID",
    "MAX_ENTITY_ID_LENGTH",
    "RASPBERRY_BUSH_DENSITY",
    "RASPBERRY_BUSH_KIND",
    "RASPBERRY_BUSH_LABEL",
    "RASPBERRY_REGROW_SECONDS",
    "ROCK_DENSITY",
    "ROCK_KIND",
    "ROCK_LABEL",
    "STUMP_DENSITY",
    "STUMP_KIND",
    "STUMP_LABEL",
    "TREE_DENSITY",
    "TREE_CONIFER_BELOW_SOLAR_ENERGY",
    "TREE_CONIFER_BELOW_TEMPERATURE",
    "TREE_HUMIDITY_MIN",
    "TREE_HUMIDITY_OPTIMUM",
    "TREE_KIND",
    "TREE_LABEL",
    "TREE_SOLAR_ENERGY_MIN",
    "TREE_SOLAR_ENERGY_OPTIMUM",
    "TREE_TEMPERATURE_MIN",
    "TREE_TEMPERATURE_OPTIMUM",
    "TREE_TERRAINS",
    "forest_cover",
    "tree_is_conifer",
    "tree_probability",
    "tree_suitability",
    "tree_variant",
]
