"""Server-authoritative wandering creatures: rabbits, birds and foxes.

Creatures are generated lazily per chunk from the world's :class:`SeedTree`
and then wander autonomously when the server drives ``World.tick(now)``.
Rabbits hop, birds fly (ignoring terrain) and foxes patrol.  There is no
predation, ecology or item interaction.  Creatures never block actors.

All random choices are pure functions of the world seed tree, the creature's
stable id and its movement sequence, so the same seed and tick timestamps
produce the same movement.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from .seeds import seed_value
from .terrain import CHUNK_SIZE, Chunk, chunk_key, parse_chunk_key
from .terrain.root.derive import SeedTree, unit_from_seed
from .validation import require_int

RABBIT_KIND = "rabbit"
BIRD_KIND = "bird"
FOX_KIND = "fox"
CREATURE_KINDS = (RABBIT_KIND, BIRD_KIND, FOX_KIND)
CREATURE_VARIANTS = {RABBIT_KIND: 3, BIRD_KIND: 3, FOX_KIND: 2}
#: Cardinal facings and their grid deltas; order is used for deterministic choice.
FACINGS = ("north", "east", "south", "west")
FACING_DELTAS = {
    "north": (0, -1),
    "east": (1, 0),
    "south": (0, 1),
    "west": (-1, 0),
}
FLYING_KINDS = frozenset({BIRD_KIND})
MAX_CREATURE_ID_LENGTH = 128
#: Maximum movement actions one creature may take in a single tick (catch-up cap).
MAX_ACTIONS_PER_TICK = 4

#: Per-chunk count thresholds per kind: u<t0 -> 0, u<t1 -> 1, otherwise 2.
CREATURE_COUNT_THRESHOLDS = {
    RABBIT_KIND: (0.30, 0.85),
    BIRD_KIND: (0.35, 0.90),
    FOX_KIND: (0.70, 0.95),
}
#: Seconds between movement actions: base + span * roll.
CREATURE_CADENCE = {
    RABBIT_KIND: (0.75, 0.55),
    BIRD_KIND: (0.55, 0.50),
    FOX_KIND: (1.00, 0.70),
}
#: Chance to pick a new facing for an action (otherwise keep the current one).
CREATURE_TURN_CHANCE = {
    RABBIT_KIND: 0.50,
    BIRD_KIND: 0.40,
    FOX_KIND: 0.30,
}
CREATURE_STRIDE_TWO_CHANCE = {
    RABBIT_KIND: 0.35,
    FOX_KIND: 0.45,
}

CREATURE_COUNT_LABEL = "creatures/v1/count"
CREATURE_PICK_LABEL = "creatures/v1/pick"
CREATURE_VARIANT_LABEL = "creatures/v1/variant"
CREATURE_FACING_LABEL = "creatures/v1/initial-facing"
CREATURE_TURN_LABEL = "creatures/v1/turn"
CREATURE_DIRECTION_LABEL = "creatures/v1/direction"
CREATURE_STRIDE_LABEL = "creatures/v1/stride"
CREATURE_CADENCE_LABEL = "creatures/v1/cadence"


def _normalize_creature_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("creature id must be a string")
    clean = value.strip()
    if clean == "":
        raise ValueError("creature id must not be empty")
    if len(clean) > MAX_CREATURE_ID_LENGTH:
        raise ValueError(
            f"creature id must be at most {MAX_CREATURE_ID_LENGTH} characters"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise ValueError("creature id must not contain control characters")
    return clean


def _normalize_facing(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("creature facing must be a string")
    clean = value.strip().lower()
    if clean not in FACING_DELTAS:
        raise ValueError(f"creature facing must be one of {FACINGS}")
    return clean


def _normalize_next_move_at(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("creature.nextMoveAt must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("creature.nextMoveAt must be finite")
    return number


@dataclass(frozen=True, slots=True)
class Creature:
    """One wandering creature."""

    creature_id: str
    creature_kind: str
    x: int
    y: int
    variant: int = 0
    facing: str = "south"
    next_move_at: float = 0.0
    sequence: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "creature_id", _normalize_creature_id(self.creature_id)
        )
        if self.creature_kind not in CREATURE_KINDS:
            raise ValueError(f"unknown creature kind {self.creature_kind!r}")
        require_int(self.x, "creature.x")
        require_int(self.y, "creature.y")
        variant = require_int(self.variant, "creature.variant")
        variants = CREATURE_VARIANTS[self.creature_kind]
        if not 0 <= variant < variants:
            raise ValueError(
                f"creature variant {variant} is outside {self.creature_kind!r} "
                f"(0..{variants - 1})"
            )
        object.__setattr__(self, "facing", _normalize_facing(self.facing))
        object.__setattr__(
            self, "next_move_at", _normalize_next_move_at(self.next_move_at)
        )
        sequence = require_int(self.sequence, "creature.sequence")
        if sequence < 0:
            raise ValueError("creature.sequence must not be negative")
        object.__setattr__(self, "sequence", sequence)

    @property
    def kind(self) -> str:
        return self.creature_kind

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.creature_id,
            "kind": self.creature_kind,
            "x": self.x,
            "y": self.y,
            "variant": self.variant,
            "facing": self.facing,
            "nextMoveAt": self.next_move_at,
            "sequence": self.sequence,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> "Creature":
        if not isinstance(payload, dict):
            raise ValueError("creature payload must be an object")
        kind = payload.get("kind")
        if kind not in CREATURE_KINDS:
            raise ValueError(f"unknown creature kind {kind!r}")
        return cls(
            creature_id=payload.get("id"),
            creature_kind=kind,
            x=payload.get("x"),
            y=payload.get("y"),
            variant=payload.get("variant", 0),
            facing=payload.get("facing", "south"),
            next_move_at=payload.get("nextMoveAt", 0.0),
            sequence=payload.get("sequence", 0),
        )


@dataclass(frozen=True, slots=True)
class CreatureTickOutcome:
    """Summary of one creature simulation step."""

    changed: int = 0
    moved: int = 0
    generated: int = 0


class CreatureManager:
    """Owns creatures, lazy per-chunk population and deterministic wandering."""

    def __init__(
        self,
        seed_tree: SeedTree,
        terrain: Any,
        *,
        tree_at: Callable[[int, int], bool] | None = None,
        state: Mapping[str, Any] | None = None,
    ) -> None:
        self._seed_tree = seed_tree
        self._terrain = terrain
        self._tree_at = tree_at if tree_at is not None else lambda _x, _y: False
        self._creatures: dict[str, Creature] = {}
        self._populated: set[tuple[int, int]] = set()
        if state is not None:
            self._load(state)

    # -------------------------------------------------------------- access

    @property
    def creatures(self) -> tuple[Creature, ...]:
        return tuple(self._creatures[key] for key in sorted(self._creatures))

    @property
    def populated_chunks(self) -> tuple[tuple[int, int], ...]:
        return tuple(sorted(self._populated))

    def is_populated(self, cx: int, cy: int) -> bool:
        return (cx, cy) in self._populated

    def get(self, creature_id: str) -> Creature | None:
        return self._creatures.get(creature_id)

    def at(self, x: int, y: int) -> tuple[Creature, ...]:
        return tuple(
            creature
            for creature in self.creatures
            if creature.x == x and creature.y == y
        )

    def in_rect(self, x0: int, y0: int, x1: int, y1: int) -> list[Creature]:
        return [
            creature
            for creature in self.creatures
            if x0 <= creature.x <= x1 and y0 <= creature.y <= y1
        ]

    # -------------------------------------------------------------- lazy population

    def _roll(self, label: str, creature_id: str, sequence: int) -> float:
        return unit_from_seed(
            self._seed_tree.derive(label, seed_value(creature_id), sequence)
        )

    def _chunk_count(self, cx: int, cy: int, kind_index: int) -> int:
        kind = CREATURE_KINDS[kind_index]
        low, high = CREATURE_COUNT_THRESHOLDS[kind]
        roll = self._seed_tree.unit(CREATURE_COUNT_LABEL, cx, cy, kind_index)
        if roll < low:
            return 0
        if roll < high:
            return 1
        return 2

    def _candidates(
        self,
        kind: str,
        chunk: Chunk,
        occupied: set[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        registry = self._terrain.registry
        cells: list[tuple[int, int]] = []
        flying = kind in FLYING_KINDS
        for local_y in range(CHUNK_SIZE):
            y = chunk.cy * CHUNK_SIZE + local_y
            for local_x in range(CHUNK_SIZE):
                x = chunk.cx * CHUNK_SIZE + local_x
                if (x, y) in occupied:
                    continue
                if not flying:
                    code = chunk.tile(local_x, local_y)
                    if not registry.is_walkable(code):
                        continue
                    if self._tree_at(x, y):
                        continue
                cells.append((x, y))
        return cells

    def populate_chunk(
        self,
        chunk: Chunk,
        occupied: Iterable[tuple[int, int]] = (),
    ) -> bool:
        """Place this chunk's creatures once; return whether it was new."""
        key = (chunk.cx, chunk.cy)
        if key in self._populated:
            return False
        blocked = set(occupied)
        used_cells: set[tuple[int, int]] = set()
        for kind_index, kind in enumerate(CREATURE_KINDS):
            count = self._chunk_count(chunk.cx, chunk.cy, kind_index)
            if count <= 0:
                continue
            candidates = self._candidates(kind, chunk, blocked | used_cells)
            if not candidates:
                continue
            for index in range(count):
                start = int(
                    self._seed_tree.unit(
                        CREATURE_PICK_LABEL, chunk.cx, chunk.cy, kind_index, index
                    )
                    * len(candidates)
                )
                chosen: tuple[int, int] | None = None
                for offset in range(len(candidates)):
                    cell = candidates[(start + offset) % len(candidates)]
                    if cell not in used_cells:
                        chosen = cell
                        break
                if chosen is None:
                    break
                used_cells.add(chosen)
                x, y = chosen
                variant = int(
                    self._seed_tree.unit(
                        CREATURE_VARIANT_LABEL,
                        chunk.cx,
                        chunk.cy,
                        kind_index,
                        index,
                    )
                    * CREATURE_VARIANTS[kind]
                )
                facing_roll = self._seed_tree.unit(
                    CREATURE_FACING_LABEL, chunk.cx, chunk.cy, kind_index, index
                )
                facing = FACINGS[int(facing_roll * len(FACINGS)) % len(FACINGS)]
                creature = Creature(
                    f"{kind}:{chunk.cx}:{chunk.cy}:{index}",
                    kind,
                    x,
                    y,
                    variant,
                    facing,
                    next_move_at=0.0,
                    sequence=0,
                )
                self._add(creature)
        self._populated.add(key)
        return True

    def _add(self, creature: Creature) -> None:
        if creature.creature_id in self._creatures:
            raise ValueError(f"duplicate creature id {creature.creature_id!r}")
        self._creatures[creature.creature_id] = creature

    # -------------------------------------------------------------- wandering

    def _cadence(self, kind: str, creature_id: str, sequence: int) -> float:
        base, span = CREATURE_CADENCE[kind]
        return base + span * self._roll(CREATURE_CADENCE_LABEL, creature_id, sequence)

    def _action(
        self,
        creature: Creature,
        probe: Callable[[int, int], tuple[bool, bool]],
    ) -> tuple[Creature, int, bool]:
        kind = creature.creature_kind
        sequence = creature.sequence
        facing = creature.facing
        if self._roll(CREATURE_TURN_LABEL, creature.creature_id, sequence) < (
            CREATURE_TURN_CHANCE[kind]
        ):
            roll = self._roll(CREATURE_DIRECTION_LABEL, creature.creature_id, sequence)
            facing = FACINGS[int(roll * len(FACINGS)) % len(FACINGS)]
        if kind in FLYING_KINDS:
            stride_roll = self._roll(
                CREATURE_STRIDE_LABEL, creature.creature_id, sequence
            )
            stride = 1 + int(stride_roll * 3) % 3
        else:
            stride = 1 + (
                1
                if self._roll(CREATURE_STRIDE_LABEL, creature.creature_id, sequence)
                < CREATURE_STRIDE_TWO_CHANCE[kind]
                else 0
            )
        dx, dy = FACING_DELTAS[facing]
        x, y = creature.x, creature.y
        moved = 0
        generated = 0
        for _ in range(stride):
            target_x, target_y = x + dx, y + dy
            if kind in FLYING_KINDS:
                allowed = True
            else:
                allowed, created = probe(target_x, target_y)
                generated += int(created)
            if not allowed:
                break
            x, y = target_x, target_y
            moved += 1
        cadence = self._cadence(kind, creature.creature_id, sequence)
        updated = replace(
            creature,
            x=x,
            y=y,
            facing=facing,
            next_move_at=creature.next_move_at + cadence,
            sequence=sequence + 1,
        )
        return updated, generated, moved > 0

    def advance(
        self,
        now: float,
        probe: Callable[[int, int], tuple[bool, bool]],
    ) -> CreatureTickOutcome:
        """Advance every creature to *now* deterministically."""
        changed = 0
        moved = 0
        generated = 0
        for creature_id in sorted(self._creatures):
            before = self._creatures[creature_id]
            creature = before
            if creature.next_move_at <= 0.0:
                # Freshly populated (or legacy) creatures start on the next tick.
                creature = replace(creature, next_move_at=now)
            actions = 0
            while now >= creature.next_move_at and actions < MAX_ACTIONS_PER_TICK:
                creature, created, did_move = self._action(creature, probe)
                generated += created
                actions += 1
                if did_move:
                    moved += 1
            if now >= creature.next_move_at:
                # The server was asleep for longer than the catch-up window;
                # drop the backlog instead of simulating every missed step.
                cadence = self._cadence(
                    creature.creature_kind, creature.creature_id, creature.sequence
                )
                creature = replace(creature, next_move_at=now + cadence)
            if creature != before:
                self._creatures[creature_id] = creature
                changed += 1
        return CreatureTickOutcome(changed=changed, moved=moved, generated=generated)

    # -------------------------------------------------------------- persistence

    def to_payload(self) -> dict[str, Any]:
        return {
            "populatedChunks": [
                chunk_key(cx, cy) for cx, cy in sorted(self._populated)
            ],
            "list": [creature.to_dict() for creature in self.creatures],
        }

    def _load(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("creatures state must be an object")
        raw_chunks = state.get("populatedChunks", [])
        if not isinstance(raw_chunks, list):
            raise ValueError("creatures.populatedChunks must be a list")
        populated: set[tuple[int, int]] = set()
        for key in raw_chunks:
            try:
                cx, cy = parse_chunk_key(key)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid creatures populated chunk {key!r}"
                ) from error
            populated.add((cx, cy))
        raw_items = state.get("list", [])
        if not isinstance(raw_items, list):
            raise ValueError("creatures.list must be a list")
        for item in raw_items:
            creature = Creature.from_dict(item)
            self._add(creature)
            populated.add(
                (creature.x // CHUNK_SIZE, creature.y // CHUNK_SIZE)
            )
        self._populated = populated


__all__ = [
    "BIRD_KIND",
    "CREATURE_CADENCE",
    "CREATURE_COUNT_THRESHOLDS",
    "CREATURE_KINDS",
    "CREATURE_VARIANTS",
    "Creature",
    "CreatureManager",
    "CreatureTickOutcome",
    "FACINGS",
    "FACING_DELTAS",
    "FLYING_KINDS",
    "FOX_KIND",
    "MAX_ACTIONS_PER_TICK",
    "RABBIT_KIND",
]
