"""Terrain module registry, tile-code validation and walkability."""

from __future__ import annotations

from collections.abc import Iterable

from .chunk import VARIANTS_PER_TERRAIN, Chunk
from .spec import TerrainModule, TerrainSpec


class TerrainRegistry:
    """Owns the ordered terrain modules for one generator."""

    def __init__(self, modules: Iterable[TerrainModule]) -> None:
        items = tuple(modules)
        if not items:
            raise ValueError("TerrainRegistry requires at least one terrain module")
        by_id: dict[int, TerrainModule] = {}
        by_key: dict[str, TerrainModule] = {}
        for module in items:
            spec = getattr(module, "spec", None)
            if not isinstance(spec, TerrainSpec):
                raise TypeError("terrain modules must expose a TerrainSpec as .spec")
            for method in ("chunk_weight", "cell_weight", "generate"):
                if not callable(getattr(module, method, None)):
                    raise TypeError(f"terrain module {spec.key!r} is missing {method}()")
            if spec.id in by_id:
                raise ValueError(f"duplicate terrain id {spec.id}")
            if spec.key in by_key:
                raise ValueError(f"duplicate terrain key {spec.key!r}")
            by_id[spec.id] = module
            by_key[spec.key] = module
        self._modules = items
        self._by_id = by_id
        self._by_key = by_key

    @property
    def modules(self) -> tuple[TerrainModule, ...]:
        return self._modules

    def get(self, terrain_id: int) -> TerrainModule:
        if isinstance(terrain_id, bool) or not isinstance(terrain_id, int) or terrain_id < 0:
            raise ValueError(f"invalid terrain id: {terrain_id!r}")
        try:
            return self._by_id[terrain_id]
        except KeyError as error:
            raise ValueError(f"unknown terrain id {terrain_id}") from error

    def get_by_key(self, key: str) -> TerrainModule:
        try:
            return self._by_key[key]
        except KeyError as error:
            raise ValueError(f"unknown terrain key {key!r}") from error

    def encode(self, terrain_id: int, variant: int) -> int:
        module = self.get(terrain_id)
        if isinstance(variant, bool) or not isinstance(variant, int):
            raise ValueError(f"terrain variant must be an integer: {variant!r}")
        if not 0 <= variant < module.spec.variants:
            raise ValueError(
                f"variant {variant} is outside terrain {module.spec.key!r} "
                f"(0..{module.spec.variants - 1})"
            )
        return terrain_id * VARIANTS_PER_TERRAIN + variant

    def decode(self, code: int) -> tuple[TerrainModule, int]:
        if isinstance(code, bool) or not isinstance(code, int) or code < 0:
            raise ValueError(f"invalid tile code: {code!r}")
        terrain_id = code // VARIANTS_PER_TERRAIN
        variant = code % VARIANTS_PER_TERRAIN
        module = self.get(terrain_id)
        if variant >= module.spec.variants:
            raise ValueError(
                f"tile variant {variant} is outside terrain {module.spec.key!r} "
                f"(0..{module.spec.variants - 1})"
            )
        return module, variant

    def validate_code(self, code: int) -> int:
        self.decode(code)
        return code

    def validate_chunk(self, chunk: Chunk) -> None:
        if not isinstance(chunk, Chunk):
            raise TypeError("chunk must be a Chunk")
        for local_y, row in enumerate(chunk.tiles):
            for local_x, code in enumerate(row):
                try:
                    self.validate_code(code)
                except ValueError as error:
                    raise ValueError(
                        f"chunk ({chunk.cx},{chunk.cy}) cell ({local_x},{local_y}): {error}"
                    ) from error

    def is_walkable(self, code: int) -> bool:
        module, _variant = self.decode(code)
        return module.spec.walkable

    def terrain_name(self, code: int) -> str:
        module, _variant = self.decode(code)
        return module.spec.name

    def variant_count(self, terrain_id: int) -> int:
        return self.get(terrain_id).spec.variants
