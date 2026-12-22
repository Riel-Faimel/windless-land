"""Individual wandering creatures and their deterministic movement pool.

P2 owns *where* creatures come from: the regional ecology manager decides a
local region's population targets from forage/carrying capacity and creates
the individual :class:`Creature` records.  This module no longer spawns
creatures per chunk; it only owns a small pool of already-created individuals
and the deterministic wandering proxy used until the P5 agent behaviour
system replaces it.

All random choices are pure functions of the world seed tree, the creature's
stable id and its movement sequence, so the same seed and tick timestamps
produce the same movement.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .native import get_backend
from .native import movement as native_movement
from .seeds import seed_value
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
MAX_CREATURE_ID_LENGTH = 128
#: Maximum movement actions one creature may take in a single tick (catch-up cap).
MAX_ACTIONS_PER_TICK = 4

CREATURE_TURN_LABEL = "creatures/v1/turn"
CREATURE_DIRECTION_LABEL = "creatures/v1/direction"
CREATURE_STRIDE_LABEL = "creatures/v1/stride"
CREATURE_CADENCE_LABEL = "creatures/v1/cadence"
_NATIVE_BACKEND = get_backend()


@dataclass(frozen=True, slots=True)
class MovementTraits:
    """Data-driven wandering proxy parameters for one species' render kind.

    ``stride_options``/``stride_weights`` describe the stride distribution; the
    P2 defaults reproduce the previous rabbit/bird/fox wandering cadence.  P5
    can replace this proxy with the real behaviour system without changing
    where populations come from.
    """

    flies: bool = False
    cadence_base: float = 1.0
    cadence_span: float = 0.5
    turn_chance: float = 0.4
    stride_options: tuple[int, ...] = (1, 2)
    stride_weights: tuple[float, ...] = (0.65, 0.35)

    def __post_init__(self) -> None:
        if not isinstance(self.flies, bool):
            raise ValueError("movement flies must be a boolean")
        for label, value in (
            ("cadence_base", self.cadence_base),
            ("cadence_span", self.cadence_span),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"movement {label} must be a number")
            if not math.isfinite(float(value)) or float(value) < 0.0:
                raise ValueError(f"movement {label} must be finite and non-negative")
        if float(self.cadence_base) <= 0.0:
            raise ValueError("movement cadence_base must be positive")
        if (
            isinstance(self.turn_chance, bool)
            or not isinstance(self.turn_chance, (int, float))
            or not math.isfinite(float(self.turn_chance))
            or not 0.0 <= float(self.turn_chance) <= 1.0
        ):
            raise ValueError("movement turn_chance must be between 0 and 1")
        options = tuple(self.stride_options)
        weights = tuple(self.stride_weights)
        if not options or len(options) != len(weights):
            raise ValueError(
                "movement stride_options and stride_weights must have equal non-zero length"
            )
        for option in options:
            if isinstance(option, bool) or not isinstance(option, int) or option < 1:
                raise ValueError("movement stride options must be positive integers")
        for weight in weights:
            if (
                isinstance(weight, bool)
                or not isinstance(weight, (int, float))
                or not math.isfinite(float(weight))
                or float(weight) < 0.0
            ):
                raise ValueError("movement stride weights must be finite and non-negative")
        if sum(float(weight) for weight in weights) <= 0.0:
            raise ValueError("movement stride weights must have a positive sum")
        object.__setattr__(self, "stride_options", options)
        object.__setattr__(self, "stride_weights", weights)

    def choose_stride(self, roll: float) -> int:
        total = sum(float(weight) for weight in self.stride_weights)
        target = max(0.0, min(1.0, float(roll))) * total
        cumulative = 0.0
        for option, weight in zip(self.stride_options, self.stride_weights):
            cumulative += float(weight)
            if target < cumulative:
                return option
        return self.stride_options[-1]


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


def _normalize_nonnegative_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return number


def _normalize_genes(value: Any) -> Mapping[str, float]:
    if not isinstance(value, Mapping):
        raise TypeError("creature.genes must be a mapping")
    genes: dict[str, float] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("creature gene keys must be non-empty strings")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"creature gene {key!r} must be a number")
        number = float(raw)
        if not math.isfinite(number):
            raise ValueError(f"creature gene {key!r} must be finite")
        genes[key] = number
    return MappingProxyType(genes)


@dataclass(frozen=True, slots=True)
class Creature:
    """One wandering creature (individual projected into snapshots)."""

    creature_id: str
    creature_kind: str
    x: int
    y: int
    variant: int = 0
    facing: str = "south"
    next_move_at: float = 0.0
    sequence: int = 0
    # P5 individual life-history state.  ``energy is None`` keeps a P2/P7
    # movement proxy (currently birds); rabbit/fox life agents always carry it.
    species_key: str | None = None
    energy: float | None = None
    age: float = 0.0
    genes: Mapping[str, float] = field(default_factory=dict)
    next_reproduce_at: float = 0.0
    next_feed_at: float = 0.0
    last_update_at: float = 0.0
    # P7 flock/state fields.  Rabbit/fox leave these unset so their P5/P6
    # payload shape stays unchanged; birds persist all of them.
    flock_id: str | None = None
    home_x: int | None = None
    home_y: int | None = None
    perch_x: int | None = None
    perch_y: int | None = None
    behavior_state: str | None = None
    state_until: float = 0.0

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
        species_key = self.species_key
        if species_key is None:
            species_key = self.creature_kind
        if not isinstance(species_key, str) or not species_key:
            raise ValueError("creature.species must be a non-empty string")
        if self.energy is not None:
            energy = _normalize_nonnegative_number(self.energy, "creature.energy")
        else:
            energy = None
        age = _normalize_nonnegative_number(self.age, "creature.age")
        genes = _normalize_genes(self.genes)
        next_reproduce_at = _normalize_next_move_at(self.next_reproduce_at)
        next_feed_at = _normalize_next_move_at(self.next_feed_at)
        last_update_at = _normalize_next_move_at(self.last_update_at)
        flock_id = self.flock_id
        if flock_id is not None and (
            not isinstance(flock_id, str) or not flock_id.strip()
        ):
            raise ValueError("creature.flockId must be a non-empty string or null")
        behavior_state = self.behavior_state
        if behavior_state is not None and (
            not isinstance(behavior_state, str) or not behavior_state.strip()
        ):
            raise ValueError("creature.state must be a non-empty string or null")
        for x_label, y_label in (
            ("home_x", "home_y"),
            ("perch_x", "perch_y"),
        ):
            x_value = getattr(self, x_label)
            y_value = getattr(self, y_label)
            if (x_value is None) != (y_value is None):
                raise ValueError("creature home/perch coordinates need both x and y")
            if x_value is not None:
                require_int(x_value, f"creature.{x_label}")
                require_int(y_value, f"creature.{y_label}")
        state_until = _normalize_nonnegative_number(
            self.state_until, "creature.stateUntil"
        )
        object.__setattr__(self, "sequence", sequence)
        object.__setattr__(self, "species_key", species_key)
        object.__setattr__(self, "energy", energy)
        object.__setattr__(self, "age", age)
        object.__setattr__(self, "genes", genes)
        object.__setattr__(self, "next_reproduce_at", next_reproduce_at)
        object.__setattr__(self, "next_feed_at", next_feed_at)
        object.__setattr__(self, "last_update_at", last_update_at)
        object.__setattr__(self, "flock_id", flock_id)
        object.__setattr__(self, "behavior_state", behavior_state)
        object.__setattr__(self, "state_until", state_until)

    @property
    def kind(self) -> str:
        return self.creature_kind

    @property
    def species(self) -> str:
        return self.species_key or self.creature_kind

    def _fast_replace(self, **changes: Any) -> "Creature":
        """Internal copy for already-validated simulation values.

        ``dataclasses.replace`` re-runs every validator/coordinator on each
        hot-path metabolism/movement update.  This copies the frozen slots and
        applies already-normalized changes without repeating that validation;
        public construction/from_dict still use the validating initializer.
        """
        if _NATIVE_BACKEND is not None:
            return _NATIVE_BACKEND.fast_replace(self, changes)
        copied = object.__new__(type(self))
        for slot in self.__slots__:
            object.__setattr__(copied, slot, getattr(self, slot))
        for name, value in changes.items():
            object.__setattr__(copied, name, value)
        return copied

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.creature_id,
            "kind": self.creature_kind,
            "x": self.x,
            "y": self.y,
            "variant": self.variant,
            "facing": self.facing,
            "nextMoveAt": self.next_move_at,
            "sequence": self.sequence,
        }
        if self.energy is not None:
            payload.update(
                {
                    "species": self.species_key,
                    "energy": self.energy,
                    "age": self.age,
                    "genes": {
                        key: self.genes[key] for key in sorted(self.genes)
                    },
                    "nextReproduceAt": self.next_reproduce_at,
                    "nextFeedAt": self.next_feed_at,
                    "lastUpdateAt": self.last_update_at,
                }
            )
        if self.behavior_state is not None:
            payload["state"] = self.behavior_state
            payload["stateUntil"] = self.state_until
        if self.flock_id is not None:
            payload["flockId"] = self.flock_id
        if self.home_x is not None and self.home_y is not None:
            payload["homeX"] = self.home_x
            payload["homeY"] = self.home_y
        if self.perch_x is not None and self.perch_y is not None:
            payload["perchX"] = self.perch_x
            payload["perchY"] = self.perch_y
        return payload

    @classmethod
    def from_dict(cls, payload: Any) -> "Creature":
        if not isinstance(payload, dict):
            raise ValueError("creature payload must be an object")
        kind = payload.get("kind")
        if kind not in CREATURE_KINDS:
            raise ValueError(f"unknown creature kind {kind!r}")
        raw_species = payload.get("species")
        raw_genes = payload.get("genes", {})
        return cls(
            creature_id=payload.get("id"),
            creature_kind=kind,
            x=payload.get("x"),
            y=payload.get("y"),
            variant=payload.get("variant", 0),
            facing=payload.get("facing", "south"),
            next_move_at=payload.get("nextMoveAt", 0.0),
            sequence=payload.get("sequence", 0),
            species_key=raw_species,
            energy=payload.get("energy"),
            age=payload.get("age", 0.0),
            genes=raw_genes,
            next_reproduce_at=payload.get("nextReproduceAt", 0.0),
            next_feed_at=payload.get("nextFeedAt", 0.0),
            last_update_at=payload.get("lastUpdateAt", 0.0),
            flock_id=payload.get("flockId"),
            home_x=payload.get("homeX"),
            home_y=payload.get("homeY"),
            perch_x=payload.get("perchX"),
            perch_y=payload.get("perchY"),
            behavior_state=payload.get("state"),
            state_until=payload.get("stateUntil", 0.0),
        )


@dataclass(frozen=True, slots=True)
class CreatureTickOutcome:
    """Summary of one agent-pool simulation step."""

    changed: int = 0
    moved: int = 0
    generated: int = 0


class CreatureAgentPool:
    """Owns a region's individual creatures and advances only that pool.

    Population membership is decided upstream by ``EcologyManager``.  This
    class has no chunk-population code: creating agents is explicit through
    :meth:`add`, and movement uses the supplied movement profile per kind.
    """

    def __init__(
        self,
        seed_tree: SeedTree,
        movement: Mapping[str, MovementTraits],
        creatures: Iterable[Creature] = (),
    ) -> None:
        if not isinstance(seed_tree, SeedTree):
            raise TypeError("seed_tree must be a SeedTree")
        self._seed_tree = seed_tree
        self._movement = dict(movement)
        self._creatures: dict[str, Creature] = {}
        # Stable sorted-id cache; add/remove invalidate, update does not.
        self._order_cache: tuple[str, ...] | None = None
        self._seed_value_cache: dict[str, int] = {}
        for creature in creatures:
            if not isinstance(creature, Creature):
                raise TypeError("creatures must contain Creature instances")
            self.add(creature)

    # -------------------------------------------------------------- access

    def _ordered_ids(self) -> tuple[str, ...]:
        order = self._order_cache
        if order is None:
            order = tuple(sorted(self._creatures))
            self._order_cache = order
        return order

    @property
    def creatures(self) -> tuple[Creature, ...]:
        return tuple(self._creatures[key] for key in self._ordered_ids())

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

    def add(self, creature: Creature) -> None:
        if not isinstance(creature, Creature):
            raise TypeError("creature must be a Creature")
        if creature.creature_id in self._creatures:
            raise ValueError(f"duplicate creature id {creature.creature_id!r}")
        if creature.creature_kind not in self._movement:
            raise ValueError(
                f"creature kind {creature.creature_kind!r} has no movement traits"
            )
        self._creatures[creature.creature_id] = creature
        self._order_cache = None

    def remove(self, creature_id: str) -> Creature | None:
        removed = self._creatures.pop(creature_id, None)
        if removed is not None:
            self._order_cache = None
        return removed

    def update(self, creature: Creature) -> None:
        """Replace an existing individual (stable id) in place."""
        if not isinstance(creature, Creature):
            raise TypeError("creature must be a Creature")
        if creature.creature_id not in self._creatures:
            raise ValueError(
                f"unknown creature id {creature.creature_id!r}"
            )
        if creature.creature_kind not in self._movement:
            raise ValueError(
                f"creature kind {creature.creature_kind!r} has no movement traits"
            )
        self._creatures[creature.creature_id] = creature

    # -------------------------------------------------------------- movement

    def _roll(self, label: str, creature_id: str, sequence: int) -> float:
        base = self._seed_value_cache.get(creature_id)
        if base is None:
            base = seed_value(creature_id)
            self._seed_value_cache[creature_id] = base
        return unit_from_seed(self._seed_tree.derive(label, base, sequence))

    def _cadence(self, kind: str, creature_id: str, sequence: int) -> float:
        traits = self._movement[kind]
        return float(traits.cadence_base) + float(traits.cadence_span) * self._roll(
            CREATURE_CADENCE_LABEL, creature_id, sequence
        )

    def cadence_for(self, creature: Creature) -> float:
        """Next movement delay for one individual (used by P7 boids too)."""
        return self._cadence(
            creature.creature_kind, creature.creature_id, creature.sequence
        )

    def _action(
        self,
        creature: Creature,
        probe: Callable[[int, int], tuple[bool, bool]],
    ) -> tuple[Creature, int, bool]:
        kind = creature.creature_kind
        traits = self._movement[kind]
        sequence = creature.sequence
        facing = creature.facing
        if self._roll(CREATURE_TURN_LABEL, creature.creature_id, sequence) < (
            float(traits.turn_chance)
        ):
            roll = self._roll(CREATURE_DIRECTION_LABEL, creature.creature_id, sequence)
            facing = FACINGS[int(roll * len(FACINGS)) % len(FACINGS)]
        stride = traits.choose_stride(
            self._roll(CREATURE_STRIDE_LABEL, creature.creature_id, sequence)
        )
        dx, dy = FACING_DELTAS[facing]
        x, y = creature.x, creature.y
        moved = 0
        generated = 0
        for _ in range(stride):
            target_x, target_y = x + dx, y + dy
            if traits.flies:
                allowed = True
            else:
                allowed, created = probe(target_x, target_y)
                generated += int(created)
            if not allowed:
                break
            x, y = target_x, target_y
            moved += 1
        cadence = self._cadence(kind, creature.creature_id, sequence)
        updated = creature._fast_replace(
            x=x,
            y=y,
            facing=facing,
            next_move_at=creature.next_move_at + cadence,
            sequence=sequence + 1,
        )
        return updated, generated, moved > 0

    def reduce_backlog(self, now: float) -> int:
        """Keep frozen-time catch-up bounded when a region becomes active again."""
        changed = 0
        for creature_id in self._ordered_ids():
            creature = self._creatures[creature_id]
            if 0.0 < creature.next_move_at < now:
                self._creatures[creature_id] = creature._fast_replace(
                    next_move_at=now
                )
                changed += 1
        return changed

    def advance(
        self,
        now: float,
        probe: Callable[[int, int], tuple[bool, bool]],
        *,
        skip_ids: Iterable[str] = (),
    ) -> CreatureTickOutcome:
        """Advance every creature in this pool to *now* deterministically.

        ``skip_ids`` lets a central scheduler own specific species' movement
        (P7 birds' boids) without this proxy touching them.
        """
        changed = 0
        moved = 0
        generated = 0
        skipped = skip_ids if isinstance(skip_ids, set) else set(skip_ids)
        native_result = native_movement.advance_pool(self, now, probe, skipped)
        if native_result is not None:
            changed, moved, generated = native_result
            return CreatureTickOutcome(
                changed=changed, moved=moved, generated=generated
            )
        for creature_id in self._ordered_ids():
            if creature_id in skipped:
                continue
            before = self._creatures[creature_id]
            creature = before
            if creature.next_move_at <= 0.0:
                # Freshly spawned creatures start on the first active tick.
                creature = creature._fast_replace(next_move_at=now)
            actions = 0
            while now >= creature.next_move_at and actions < MAX_ACTIONS_PER_TICK:
                creature, created, did_move = self._action(creature, probe)
                generated += created
                actions += 1
                if did_move:
                    moved += 1
            if now >= creature.next_move_at:
                # The region/agent was idle for longer than the catch-up
                # window; drop the backlog instead of simulating every step.
                cadence = self._cadence(
                    creature.creature_kind, creature.creature_id, creature.sequence
                )
                creature = creature._fast_replace(next_move_at=now + cadence)
            if creature != before:
                self._creatures[creature_id] = creature
                changed += 1
        return CreatureTickOutcome(changed=changed, moved=moved, generated=generated)

    # -------------------------------------------------------------- persistence

    def to_list(self) -> list[dict[str, Any]]:
        return [creature.to_dict() for creature in self.creatures]

    @classmethod
    def from_list(
        cls,
        seed_tree: SeedTree,
        movement: Mapping[str, MovementTraits],
        items: Iterable[Any],
    ) -> "CreatureAgentPool":
        creatures = [Creature.from_dict(item) for item in items]
        return cls(seed_tree, movement, creatures)


__all__ = [
    "BIRD_KIND",
    "CREATURE_KINDS",
    "CREATURE_VARIANTS",
    "Creature",
    "CreatureAgentPool",
    "CreatureTickOutcome",
    "FACINGS",
    "FACING_DELTAS",
    "FOX_KIND",
    "MAX_ACTIONS_PER_TICK",
    "MovementTraits",
    "RABBIT_KIND",
]
