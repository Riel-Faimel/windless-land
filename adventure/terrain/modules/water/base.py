"""Shared implementation for water-system terrain modules."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar

from ..spec import FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ...core.context import GenerationContext


class WaterSystemTerrain(ABC):
    """Shared base for wetland, stream, river and great-river terrains.

    Concrete subclasses parameterize the shared configuration as class
    attributes.  All water-system terrains have four visual variants and a
    base weight of 1.0; the base assembles their :class:`TerrainSpec` from the
    declared values.  The base itself is abstract and is not a registerable
    terrain module.
    """

    variants: ClassVar[int] = 4
    base_weight: ClassVar[float] = 1.00

    terrain_id: ClassVar[int]
    key: ClassVar[str]
    name: ClassVar[str]
    walkable: ClassVar[bool]
    integrity: ClassVar[float]
    local_integrity: ClassVar[float]
    habitat: ClassVar[tuple[FieldBand, ...]]
    compatibility: ClassVar[Mapping[str, float]]

    spec: ClassVar[TerrainSpec]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # While __init_subclass__ runs, ABCMeta has not assigned the
        # subclass's own __abstractmethods__ yet, so check the declarations
        # directly.  An intermediate abstract subclass is left without a spec.
        required = (
            "terrain_id",
            "key",
            "name",
            "walkable",
            "integrity",
            "local_integrity",
            "habitat",
            "compatibility",
            "_variant_salt",
        )
        if any(name not in cls.__dict__ for name in required):
            return
        cls.spec = TerrainSpec(
            id=cls.terrain_id,
            key=cls.key,
            name=cls.name,
            walkable=cls.walkable,
            variants=cls.variants,
            integrity=cls.integrity,
            local_integrity=cls.local_integrity,
            base_weight=cls.base_weight,
            habitat=cls.habitat,
            compatibility=cls.compatibility,
        )

    @classmethod
    @abstractmethod
    def _variant_salt(cls) -> int:
        """Return this module's unique, stable variant salt."""

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, self._variant_salt())
        return min(self.spec.variants - 1, int(roll * self.spec.variants))


__all__ = ["WaterSystemTerrain"]
