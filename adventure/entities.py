"""Server-authoritative, module-driven static world entities.

P3 replaces hard-coded tree/raspberry branches with a small protocol:
:class:`EntitySpec` declares placement density, terrain habitat, variant count,
blocking/harvest/regrowth flags and the matching ecology role.  An
:class:`EntityModule` exposes one spec; :class:`EntityRegistry` validates the
modules (and, when linked, their ecology species declarations).  The default
modules are tree, raspberry bush, rock and stump.

Entities are still materialized lazily per chunk from the world's
:class:`SeedTree`, so the same seed produces the same entities at the same
places.  Tree and raspberry placement keeps the original seed labels,
densities, variants and per-chunk ID counters, so already populated chunks and
their saved payloads remain authoritative.  Rocks and stumps only use the
remaining free cells of a chunk populated by P3 or later.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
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
#: Per-cell probabilities on eligible terrain.  Tree/bush values are unchanged.
TREE_DENSITY = 0.012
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


@dataclass(frozen=True, slots=True)
class EntitySpec:
    """Static declaration of one entity kind.

    Placement is data-driven: a cell with terrain in ``terrains`` gets this
    kind when ``SeedTree.unit(seed_label, x, y) < density``.  The variant uses
    ``SeedTree.unit(variant_label, x, y)``.  ``blocking``, ``harvestable``,
    ``regrows`` and ``regrowth_seconds`` replace previous per-kind branches.
    ``ecology_role`` / ``ecology_behavior`` must match the same-key entity
    species in an ecology registry linked to the entity registry.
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
    terrains=("grass",),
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
    ) -> None:
        self._seed_tree = seed_tree
        self._terrain = terrain
        self._registry = (
            DEFAULT_ENTITY_REGISTRY if registry is None else registry
        )
        if not isinstance(self._registry, EntityRegistry):
            raise TypeError("entity registry must be an EntityRegistry or None")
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
                    if (
                        self._seed_tree.unit(spec.seed_label, x, y)
                        >= spec.density
                    ):
                        continue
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
    "TREE_KIND",
    "TREE_LABEL",
]
