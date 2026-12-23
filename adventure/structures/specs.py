"""Static declarations and the module protocol for the structure layer.

The structure layer is independent from terrain generation: it runs only
after a terrain chunk exists and never contributes candidate terrain, weights
or arbitration votes.  A structure module declares a :class:`StructureSpec`
and produces :class:`BlockPlacement` values for the current chunk.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .context import StructureContext


def normalize_key(value: object, label: str = "structure key") -> str:
    """Validate a lowercase ASCII identifier key and return it."""
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{label} must be a non-empty string")
    if not value.isascii() or not value[0].islower():
        raise ValueError(f"{label} must start with a lowercase ASCII letter")
    if any(not (ch.islower() or ch.isdigit() or ch == "_") for ch in value):
        raise ValueError(
            f"{label} may contain only lowercase letters, digits and '_'"
        )
    return value


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


@dataclass(frozen=True, slots=True)
class StructureBlockSpec:
    """Static description of one block kind used by structures.

    ``variants`` is the number of visual variants (``0..variants-1``) and
    ``blocking`` says whether a placed block stops actor/creature movement.
    """

    key: str
    name: str
    variants: int
    blocking: bool

    def __post_init__(self) -> None:
        key = normalize_key(self.key, "structure block key")
        if not isinstance(self.name, str) or self.name.strip() == "":
            raise ValueError("structure block name must be a non-empty string")
        if (
            isinstance(self.variants, bool)
            or not isinstance(self.variants, int)
            or self.variants < 1
        ):
            raise ValueError("structure block variants must be a positive integer")
        if not isinstance(self.blocking, bool):
            raise ValueError("structure block blocking must be a boolean")
        object.__setattr__(self, "key", key)


@dataclass(frozen=True, slots=True)
class StructureSpec:
    """Static description of one structure module.

    ``chance`` is the per-chunk occurrence probability in ``[0, 1]``.  The
    manager rolls ``SeedTree.unit(seed_label + "/chunk", chunk_x, chunk_y)``
    once per module and chunk and calls ``generate`` only when the roll is
    below ``chance``.  ``block_kinds`` is the data-driven palette this module
    is allowed to place; every referenced key must exist in the block registry.
    """

    key: str
    name: str
    seed_label: str
    chance: float
    block_kinds: tuple[str, ...]

    def __post_init__(self) -> None:
        key = normalize_key(self.key, "structure key")
        if not isinstance(self.name, str) or self.name.strip() == "":
            raise ValueError("structure name must be a non-empty string")
        if not isinstance(self.seed_label, str) or not self.seed_label.strip():
            raise ValueError("structure seed_label must be a non-empty string")
        chance = _finite_number(self.chance, "structure chance")
        if not 0.0 <= chance <= 1.0:
            raise ValueError("structure chance must be between 0 and 1")
        if isinstance(self.block_kinds, (str, bytes)) or not isinstance(
            self.block_kinds, Sequence
        ):
            raise TypeError("structure block_kinds must be a sequence of block keys")
        kinds: list[str] = []
        for kind in self.block_kinds:
            kinds.append(normalize_key(kind, "structure block kind"))
        if not kinds:
            raise ValueError("structure block_kinds must not be empty")
        if len(set(kinds)) != len(kinds):
            raise ValueError("structure block_kinds must not contain duplicates")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "chance", chance)
        object.__setattr__(self, "block_kinds", tuple(kinds))


@dataclass(frozen=True, slots=True)
class BlockPlacement:
    """One requested block cell in world coordinates.

    ``x``/``y`` are absolute world coordinates.  The manager validates that
    the cell belongs to the chunk currently being populated and that
    ``variant`` is inside the block kind's declared range.
    """

    kind: str
    x: int
    y: int
    variant: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "kind", normalize_key(self.kind, "block placement kind")
        )
        for label in ("x", "y", "variant"):
            value = getattr(self, label)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"block placement {label} must be an integer")
        if self.variant < 0:
            raise ValueError("block placement variant must not be negative")


class StructureModule(Protocol):
    """One structure type.

    Like a terrain module it exposes ``.spec``, but its ``generate`` receives
    a read-only :class:`StructureContext` and returns the blocks it wants in
    that chunk.  It must be pure and deterministic: use ``ctx.unit(label, x,
    y)`` (SeedTree-derived) and never a global random generator.  Returning an
    empty sequence is valid when the site is unsuitable.
    """

    spec: StructureSpec

    def generate(self, ctx: "StructureContext") -> Sequence[BlockPlacement]:
        ...


__all__ = [
    "BlockPlacement",
    "StructureBlockSpec",
    "StructureModule",
    "StructureSpec",
    "normalize_key",
]
