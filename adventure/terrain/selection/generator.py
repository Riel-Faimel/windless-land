"""Per-cell terrain generation from pure fields and module declarations."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ...errors import WorldError
from ..core.chunk import CHUNK_SIZE, Chunk
from ..core.context import GenerationContext
from ..core.generators import GeneratorSpec
from ..fields.sample import FieldSample
from ..modules.spec import TerrainModule
from ..root.derive import SeedTree
from .arbitration import arbitrate
from .integrity import local_support, neighbor_chunk_support

if TYPE_CHECKING:
    from ..fields.model import WorldModel


class TerrainGenerationError(WorldError):
    """The terrain modules could not produce a usable chunk."""


def _require_claim(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return number


class ChunkGenerator:
    """Generate chunks for one seed and one registered generator spec."""

    def __init__(self, spec: GeneratorSpec, seed_int: int) -> None:
        if not isinstance(spec, GeneratorSpec):
            raise TypeError("ChunkGenerator requires a GeneratorSpec")
        if isinstance(seed_int, bool) or not isinstance(seed_int, int):
            raise TypeError("ChunkGenerator seed_int must be an integer")
        self.spec = spec
        self.registry = spec.registry
        self.seed_int = seed_int
        self.seed_tree = SeedTree(seed_int, spec.id)
        self.field_model: "WorldModel" = spec.new_field_model(seed_int)

    def context(self, chunk_x: int, chunk_y: int) -> GenerationContext:
        return GenerationContext(
            seed_int=self.seed_int,
            generator_id=self.spec.id,
            chunk_x=chunk_x,
            chunk_y=chunk_y,
        )

    def sample_fields(self, x: float, y: float) -> FieldSample:
        """Sample the pure field model (mainly useful for tests/preview)."""
        return self.field_model.sample(x, y)

    def _overall_supports(self, ctx: GenerationContext) -> list[float]:
        supports: list[float] = []
        for module in self.spec.modules:
            if module.spec.integrity > 0.0:
                supports.append(
                    neighbor_chunk_support(
                        module, self.field_model, ctx.chunk_x, ctx.chunk_y
                    )
                )
            else:
                supports.append(0.0)
        return supports

    def _candidate_claims(
        self,
        x: int,
        y: int,
        overall_supports: list[float],
    ) -> tuple[list[TerrainModule], list[float]]:
        sample = self.field_model.sample(x, y)
        modules: list[TerrainModule] = []
        claims: list[float] = []
        for module, overall in zip(self.spec.modules, overall_supports):
            spec = module.spec
            membership = spec.membership(sample)
            if membership <= 0.0:
                continue
            local = (
                local_support(module, self.field_model, x, y)
                if spec.local_integrity > 0.0
                else 0.0
            )
            claim = (
                spec.base_weight
                * membership
                * (1.0 + spec.integrity * overall)
                * (1.0 + spec.local_integrity * local)
            )
            modules.append(module)
            claims.append(_require_claim(claim, f"terrain {spec.key!r} claim"))
        return modules, claims

    def generate_chunk(self, chunk_x: int, chunk_y: int) -> Chunk:
        ctx = self.context(chunk_x, chunk_y)
        overall = self._overall_supports(ctx)
        origin_x, origin_y = ctx.chunk_origin
        rows: list[tuple[int, ...]] = []
        for local_y in range(CHUNK_SIZE):
            world_y = origin_y + local_y
            row: list[int] = []
            for local_x in range(CHUNK_SIZE):
                world_x = origin_x + local_x
                modules, claims = self._candidate_claims(
                    world_x, world_y, overall
                )
                if not modules:
                    raise TerrainGenerationError(
                        f"no terrain candidate at {world_x},{world_y}"
                    )
                winner = arbitrate(
                    modules,
                    claims,
                    self.spec.compatibility,
                    self.seed_tree,
                    world_x,
                    world_y,
                )
                variant = winner.generate(ctx, world_x, world_y)
                if isinstance(variant, bool) or not isinstance(variant, int):
                    raise ValueError(
                        f"terrain {winner.spec.key!r} generate() must return an integer"
                    )
                row.append(self.registry.encode(winner.spec.id, variant))
            rows.append(tuple(row))
        return Chunk(chunk_x, chunk_y, tuple(rows))


__all__ = ["ChunkGenerator", "TerrainGenerationError"]
