"""Directed terrain compatibility from module declarations."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from ..core.registry import TerrainRegistry

CompatibilityMatrix = Mapping[tuple[int, int], float]


def build_compatibility(registry: TerrainRegistry) -> CompatibilityMatrix:
    """Build the full directed matrix from module-owned lists.

    Missing entries are zero.  The diagonal is one so that accidental
    self-pairs behave neutrally, although terrain arbitration never compares a
    module with itself.  A target key that is not registered is a configuration
    error; a self-reference is already rejected by ``TerrainSpec``.
    """
    ids = [module.spec.id for module in registry.modules]
    matrix: dict[tuple[int, int], float] = {}
    for first in ids:
        for second in ids:
            matrix[(first, second)] = 1.0 if first == second else 0.0
    for module in registry.modules:
        first = module.spec.id
        for target_key, value in module.spec.compatibility.items():
            target = registry.get_by_key(target_key)
            second = target.spec.id
            if first == second:
                raise ValueError(
                    f"terrain {module.spec.key!r} compatibility refers to itself"
                )
            matrix[(first, second)] = float(value)
    return MappingProxyType(matrix)


def share_strength(
    compatibility: CompatibilityMatrix,
    first_id: int,
    second_id: int,
) -> float:
    """Return how strongly two terrains may share one cell.

    Both directed declarations participate: the less compatible side limits
    the shared bias.  Any zero (including an unlisted pair) means exclusive.
    """
    forward = compatibility[(first_id, second_id)]
    reverse = compatibility[(second_id, first_id)]
    return min(forward, reverse)


__all__ = ["CompatibilityMatrix", "build_compatibility", "share_strength"]
