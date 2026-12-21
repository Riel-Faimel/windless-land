"""Server-authoritative world entities: trees and raspberry bushes.

Entities are placed lazily per chunk from the world's :class:`SeedTree`, so the
same seed produces the same entity at the same place.  Trees block actor
movement; raspberry bushes are walkable and can be harvested through
``World.harvest_for_actor``.  A picked bush stores an absolute wall-clock
``regrowAt`` timestamp; ``World.tick(now)`` turns it mature again.

This module intentionally contains no inventory or item logic.  The only item
concept here is the id of what a mature bush yields.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from .terrain import CHUNK_SIZE, Chunk, chunk_key, parse_chunk_key
from .terrain.root.derive import SeedTree
from .validation import require_int

TREE_KIND = "tree"
RASPBERRY_BUSH_KIND = "raspberry_bush"
ENTITY_KINDS = (TREE_KIND, RASPBERRY_BUSH_KIND)
ENTITY_VARIANTS = {TREE_KIND: 4, RASPBERRY_BUSH_KIND: 3}
#: Terrain modules (by ``TerrainSpec.key``) on which each entity may grow.
ENTITY_TERRAINS = {
    TREE_KIND: frozenset({"grass"}),
    RASPBERRY_BUSH_KIND: frozenset({"grass", "wetland"}),
}
#: What a harvested raspberry bush yields (the inventory layer owns the item).
HARVEST_ITEM_ID = "raspberry"
#: Default wall-clock seconds until a picked raspberry bush is mature again.
RASPBERRY_REGROW_SECONDS = 60.0
#: Per-cell probabilities on eligible terrain.
TREE_DENSITY = 0.012
RASPBERRY_BUSH_DENSITY = 0.010
#: SeedTree labels.  Changing a label changes placement for every seed.
TREE_LABEL = "entities/v1/woodland"
RASPBERRY_BUSH_LABEL = "entities/v1/raspberry-bush"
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
        raise ValueError("raspberry regrow seconds must be a number")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0.0:
        raise ValueError("raspberry regrow seconds must be finite and positive")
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

    def __post_init__(self) -> None:
        object.__setattr__(self, "entity_id", _normalize_entity_id(self.entity_id))
        if self.entity_kind not in ENTITY_KINDS:
            raise ValueError(f"unknown entity kind {self.entity_kind!r}")
        require_int(self.x, "entity.x")
        require_int(self.y, "entity.y")
        variant = require_int(self.variant, "entity.variant")
        variants = ENTITY_VARIANTS[self.entity_kind]
        if not 0 <= variant < variants:
            raise ValueError(
                f"entity variant {variant} is outside {self.entity_kind!r} "
                f"(0..{variants - 1})"
            )
        if not isinstance(self.mature, bool):
            raise ValueError("entity.mature must be a boolean")
        regrow_at = _normalize_timestamp(self.regrow_at, "entity.regrowAt")
        if self.entity_kind == TREE_KIND:
            mature = True
            regrow_at = None
        else:
            mature = self.mature
            if mature:
                regrow_at = None
            elif regrow_at is None:
                raise ValueError("an immature raspberry bush requires regrowAt")
        object.__setattr__(self, "mature", mature)
        object.__setattr__(self, "regrow_at", regrow_at)

    @property
    def kind(self) -> str:
        return self.entity_kind

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.entity_id,
            "kind": self.entity_kind,
            "x": self.x,
            "y": self.y,
            "variant": self.variant,
        }
        if self.entity_kind == RASPBERRY_BUSH_KIND:
            payload["mature"] = self.mature
            payload["regrowAt"] = self.regrow_at
        return payload

    @classmethod
    def from_dict(cls, payload: Any) -> "Entity":
        if not isinstance(payload, dict):
            raise ValueError("entity payload must be an object")
        kind = payload.get("kind")
        if kind not in ENTITY_KINDS:
            raise ValueError(f"unknown entity kind {kind!r}")
        entity_id = payload.get("id")
        x = payload.get("x")
        y = payload.get("y")
        variant = payload.get("variant", 0)
        mature = payload.get("mature", True)
        if not isinstance(mature, bool):
            raise ValueError("entity.mature must be a boolean")
        regrow_at = payload.get("regrowAt")
        return cls(
            entity_id=entity_id,
            entity_kind=kind,
            x=x,
            y=y,
            variant=variant,
            mature=mature,
            regrow_at=regrow_at,
        )


class EntityManager:
    """Owns placed entities, lazy per-chunk population and bush regrowth."""

    def __init__(
        self,
        seed_tree: SeedTree,
        terrain: Any,
        *,
        state: Mapping[str, Any] | None = None,
        regrow_seconds: float | None = None,
    ) -> None:
        self._seed_tree = seed_tree
        self._terrain = terrain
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
    def regrow_seconds(self) -> float:
        if self._regrow_seconds is not None:
            return self._regrow_seconds
        return float(RASPBERRY_REGROW_SECONDS)

    @regrow_seconds.setter
    def regrow_seconds(self, value: Any) -> None:
        self._regrow_seconds = _normalize_regrow_seconds(value)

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
        if entity is not None and entity.entity_kind == TREE_KIND:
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
        tree_index = 0
        bush_index = 0
        for local_y in range(CHUNK_SIZE):
            y = chunk.cy * CHUNK_SIZE + local_y
            for local_x in range(CHUNK_SIZE):
                x = chunk.cx * CHUNK_SIZE + local_x
                if (x, y) in blocked:
                    continue
                module, _variant = registry.decode(chunk.tile(local_x, local_y))
                terrain_key = module.spec.key
                if (
                    terrain_key in ENTITY_TERRAINS[TREE_KIND]
                    and self._seed_tree.unit(TREE_LABEL, x, y) < TREE_DENSITY
                ):
                    variant = int(
                        self._seed_tree.unit(
                            f"{ENTITY_VARIANT_LABEL}/{TREE_KIND}", x, y
                        )
                        * ENTITY_VARIANTS[TREE_KIND]
                    )
                    entity = Entity(
                        f"{TREE_KIND}:{chunk.cx}:{chunk.cy}:{tree_index}",
                        TREE_KIND,
                        x,
                        y,
                        variant,
                    )
                    tree_index += 1
                    self._add(entity)
                    continue
                if (
                    terrain_key in ENTITY_TERRAINS[RASPBERRY_BUSH_KIND]
                    and self._seed_tree.unit(RASPBERRY_BUSH_LABEL, x, y)
                    < RASPBERRY_BUSH_DENSITY
                ):
                    variant = int(
                        self._seed_tree.unit(
                            f"{ENTITY_VARIANT_LABEL}/{RASPBERRY_BUSH_KIND}", x, y
                        )
                        * ENTITY_VARIANTS[RASPBERRY_BUSH_KIND]
                    )
                    entity = Entity(
                        f"{RASPBERRY_BUSH_KIND}:{chunk.cx}:{chunk.cy}:{bush_index}",
                        RASPBERRY_BUSH_KIND,
                        x,
                        y,
                        variant,
                        mature=True,
                        regrow_at=None,
                    )
                    bush_index += 1
                    self._add(entity)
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
        regrow_seconds: float,
    ) -> Entity | None:
        """Pick the mature raspberry bush on exactly one cell."""
        entity = self.at(x, y)
        if entity is None:
            return None
        if entity.entity_kind != RASPBERRY_BUSH_KIND or not entity.mature:
            return None
        picked = replace(
            entity,
            mature=False,
            regrow_at=float(now) + float(regrow_seconds),
        )
        self._entities[entity.entity_id] = picked
        return picked

    def harvest_near(
        self,
        x: int,
        y: int,
        now: float,
        regrow_seconds: float,
    ) -> Entity | None:
        """Pick the first mature raspberry bush on the cell or a neighbor."""
        for dx, dy in ((0, 0), *_HARVEST_NEIGHBORS):
            picked = self.harvest_at(x + dx, y + dy, now, regrow_seconds)
            if picked is not None:
                return picked
        return None

    def regrow(self, now: float) -> int:
        """Return the number of picked bushes that matured at *now*."""
        count = 0
        for entity_id in sorted(self._entities):
            entity = self._entities[entity_id]
            if (
                entity.entity_kind == RASPBERRY_BUSH_KIND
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
        raw_chunks = state.get("populatedChunks", [])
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
        raw_items = state.get("list", [])
        if not isinstance(raw_items, list):
            raise ValueError("entities.list must be a list")
        seen_cells: set[tuple[int, int]] = set()
        for item in raw_items:
            entity = Entity.from_dict(item)
            cell = (entity.x, entity.y)
            if cell in seen_cells:
                raise ValueError(f"duplicate entity cell {cell!r}")
            seen_cells.add(cell)
            self._add(entity)
            populated.add((entity.x // CHUNK_SIZE, entity.y // CHUNK_SIZE))
        self._populated = populated


__all__ = [
    "ENTITY_KINDS",
    "ENTITY_TERRAINS",
    "ENTITY_VARIANTS",
    "Entity",
    "EntityManager",
    "HARVEST_ITEM_ID",
    "MAX_ENTITY_ID_LENGTH",
    "RASPBERRY_BUSH_DENSITY",
    "RASPBERRY_BUSH_KIND",
    "RASPBERRY_BUSH_LABEL",
    "RASPBERRY_REGROW_SECONDS",
    "TREE_DENSITY",
    "TREE_KIND",
    "TREE_LABEL",
]
