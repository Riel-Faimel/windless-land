"""Chunk composition and per-cell terrain selection."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from types import MappingProxyType

from ..errors import WorldError
from .chunk import CHUNK_SIZE, Chunk
from .context import GenerationContext
from .registry import TerrainRegistry
from .spec import TerrainModule

DEFAULT_K_COMPAT = 0.35
DEFAULT_MIN_SHARE = 0.02
CELL_CHOICE_SALT = 0xD1B54A32D192ED03

_NEIGHBOR_OFFSETS = (
    (-1, -1, 0.5),
    (0, -1, 1.0),
    (1, -1, 0.5),
    (-1, 0, 1.0),
    (1, 0, 1.0),
    (-1, 1, 0.5),
    (0, 1, 1.0),
    (1, 1, 0.5),
)


class TerrainGenerationError(WorldError):
    """The terrain modules could not produce a usable chunk."""


def _unit_interval(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise ValueError(f"{label} must be between 0 and 1")
    return number


def _normalize_compatibility(
    registry: TerrainRegistry,
    compatibility: Mapping[tuple[int, int], float],
) -> Mapping[tuple[int, int], float]:
    if not isinstance(compatibility, Mapping):
        raise TypeError("compatibility must be a mapping")
    ids = [module.spec.id for module in registry.modules]
    known = set(ids)
    raw: dict[tuple[int, int], float] = {}
    for key, value in compatibility.items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise ValueError(f"compatibility keys must be terrain-id pairs: {key!r}")
        first, second = key
        if (
            isinstance(first, bool)
            or isinstance(second, bool)
            or not isinstance(first, int)
            or not isinstance(second, int)
        ):
            raise ValueError(f"terrain ids in compatibility must be integers: {key!r}")
        if first not in known or second not in known:
            raise ValueError(f"compatibility refers to an unknown terrain: {key!r}")
        if first == second:
            raise ValueError("compatibility only applies to pairs of different terrains")
        pair = (first, second) if first < second else (second, first)
        if pair in raw:
            raise ValueError(f"duplicate compatibility pair {pair!r}")
        raw[pair] = _unit_interval(value, f"compatibility{pair}")
    expected = set(combinations(sorted(ids), 2))
    missing = expected - set(raw)
    if missing:
        raise ValueError(
            "compatibility must declare every terrain pair; missing "
            + ", ".join(str(pair) for pair in sorted(missing))
        )
    normalized: dict[tuple[int, int], float] = {}
    for terrain_id in ids:
        normalized[(terrain_id, terrain_id)] = 1.0
    for (first, second), value in raw.items():
        normalized[(first, second)] = value
        normalized[(second, first)] = value
    return MappingProxyType(normalized)


@dataclass(frozen=True, slots=True)
class GeneratorSpec:
    """A registered terrain-generator configuration and its modules."""

    id: str
    modules: tuple[TerrainModule, ...]
    compatibility: Mapping[tuple[int, int], float]
    k_compat: float = DEFAULT_K_COMPAT
    min_share: float = DEFAULT_MIN_SHARE
    registry: TerrainRegistry = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or self.id.strip() == "":
            raise ValueError("generator id must be a non-empty string")
        if self.id != self.id.strip():
            raise ValueError("generator id must not have surrounding whitespace")
        modules = tuple(self.modules)
        registry = TerrainRegistry(modules)
        object.__setattr__(self, "modules", modules)
        object.__setattr__(self, "registry", registry)
        object.__setattr__(
            self,
            "compatibility",
            _normalize_compatibility(registry, self.compatibility),
        )
        object.__setattr__(
            self, "k_compat", _unit_interval(self.k_compat, "k_compat")
        )
        object.__setattr__(
            self, "min_share", _unit_interval(self.min_share, "min_share")
        )


def _require_weight(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return number


def apply_integrity(
    base_weights: Sequence[float],
    neighbor_shares: Sequence[float],
    integrity_gains: Sequence[float],
) -> list[float]:
    """Apply the per-terrain continuity factor to raw chunk weights."""
    return [
        base * (1.0 + gain * (2.0 * share - 1.0))
        for base, share, gain in zip(base_weights, neighbor_shares, integrity_gains)
    ]


def apply_compatibility(
    weights: Sequence[float],
    compatibility: Mapping[tuple[int, int], float],
    *,
    terrain_ids: Sequence[int],
    k_compat: float,
) -> list[float]:
    """Add a pairwise compatibility bonus to every eligible terrain."""
    result: list[float] = []
    for index, (terrain_id, weight) in enumerate(zip(terrain_ids, weights)):
        if weight <= 0.0:
            result.append(0.0)
            continue
        boost = 0.0
        for other_index, (other_id, other_weight) in enumerate(zip(terrain_ids, weights)):
            if index == other_index or other_weight <= 0.0:
                continue
            boost += other_weight * compatibility[(terrain_id, other_id)]
        result.append(weight + k_compat * boost)
    return result


def normalize_shares(weights: Sequence[float], min_share: float) -> list[float]:
    """Normalize non-negative weights and drop entries below ``min_share``."""
    total = sum(weights)
    if not math.isfinite(total) or total <= 0.0:
        raise TerrainGenerationError("terrain modules produced no usable chunk weights")
    shares = [weight / total for weight in weights]
    kept = [share if share >= min_share else 0.0 for share in shares]
    kept_total = sum(kept)
    if kept_total <= 0.0:
        index = max(range(len(shares)), key=lambda item: shares[item])
        kept = [0.0] * len(shares)
        kept[index] = 1.0
        return kept
    return [share / kept_total for share in kept]


class ChunkGenerator:
    """Generate chunks for one seed and one registered generator spec."""

    def __init__(self, spec: GeneratorSpec, seed_int: int) -> None:
        if not isinstance(spec, GeneratorSpec):
            raise TypeError("ChunkGenerator requires a GeneratorSpec")
        if isinstance(seed_int, bool) or not isinstance(seed_int, int):
            raise TypeError("ChunkGenerator seed_int must be an integer")
        self.spec = spec
        self.seed_int = seed_int
        self.registry = spec.registry

    # -------------------------------------------------------------- weights

    def context(self, chunk_x: int, chunk_y: int) -> GenerationContext:
        return GenerationContext(
            seed_int=self.seed_int,
            generator_id=self.spec.id,
            chunk_x=chunk_x,
            chunk_y=chunk_y,
        )

    def base_weights(self, ctx: GenerationContext) -> list[float]:
        return [
            _require_weight(
                module.chunk_weight(ctx),
                f"terrain {module.spec.key!r} chunk_weight",
            )
            for module in self.spec.modules
        ]

    def _neighbor_shares(self, ctx: GenerationContext) -> list[float]:
        count = len(self.spec.modules)
        totals = [0.0] * count
        used_weight = 0.0
        for dx, dy, weight in _NEIGHBOR_OFFSETS:
            neighbor = self.context(ctx.chunk_x + dx, ctx.chunk_y + dy)
            base = self.base_weights(neighbor)
            total = sum(base)
            if total <= 0.0:
                continue
            for index, value in enumerate(base):
                totals[index] += weight * (value / total)
            used_weight += weight
        if used_weight <= 0.0:
            return [0.0] * count
        return [value / used_weight for value in totals]

    def composition(self, ctx: GenerationContext) -> list[float]:
        base = self.base_weights(ctx)
        if sum(base) <= 0.0:
            raise TerrainGenerationError(
                f"terrain modules produced no base weights for chunk "
                f"({ctx.chunk_x},{ctx.chunk_y})"
            )
        neighbor_shares = self._neighbor_shares(ctx)
        gains = [module.spec.integrity for module in self.spec.modules]
        weights = apply_integrity(base, neighbor_shares, gains)
        ids = [module.spec.id for module in self.spec.modules]
        boosted = apply_compatibility(
            weights,
            self.spec.compatibility,
            terrain_ids=ids,
            k_compat=self.spec.k_compat,
        )
        return normalize_shares(boosted, self.spec.min_share)

    def _cell_weights(
        self,
        ctx: GenerationContext,
        x: int,
        y: int,
        shares: Sequence[float],
    ) -> list[float]:
        weights: list[float] = []
        for module, share in zip(self.spec.modules, shares):
            if share <= 0.0:
                weights.append(0.0)
                continue
            local = _require_weight(
                module.cell_weight(ctx, x, y),
                f"terrain {module.spec.key!r} cell_weight",
            )
            weights.append(share * local)
        return weights

    @staticmethod
    def _choose_index(ctx: GenerationContext, x: int, y: int, weights: Sequence[float]) -> int:
        total = sum(weights)
        pick = ctx.rand(x, y, CELL_CHOICE_SALT) * total
        cumulative = 0.0
        for index, weight in enumerate(weights):
            cumulative += weight
            if pick < cumulative:
                return index
        return len(weights) - 1

    def _cell_code(
        self,
        ctx: GenerationContext,
        x: int,
        y: int,
        shares: Sequence[float],
    ) -> int:
        weights = self._cell_weights(ctx, x, y, shares)
        if sum(weights) <= 0.0:
            index = max(range(len(shares)), key=lambda item: shares[item])
        else:
            index = self._choose_index(ctx, x, y, weights)
        module = self.spec.modules[index]
        variant = module.generate(ctx, x, y)
        if isinstance(variant, bool) or not isinstance(variant, int):
            raise ValueError(
                f"terrain {module.spec.key!r} generate() must return an integer"
            )
        return self.registry.encode(module.spec.id, variant)

    # -------------------------------------------------------------- chunk

    def generate_chunk(self, chunk_x: int, chunk_y: int) -> Chunk:
        ctx = self.context(chunk_x, chunk_y)
        shares = self.composition(ctx)
        origin_x, origin_y = ctx.chunk_origin
        rows: list[tuple[int, ...]] = []
        for local_y in range(CHUNK_SIZE):
            world_y = origin_y + local_y
            rows.append(tuple(
                self._cell_code(ctx, origin_x + local_x, world_y, shares)
                for local_x in range(CHUNK_SIZE)
            ))
        return Chunk(chunk_x, chunk_y, tuple(rows))
