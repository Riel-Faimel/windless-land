"""The one root entropy source for terrain generation.

The plate field is the only spatial random field.  Every downstream detail
must be requested through :class:`SeedTree`-derived keys (or through a
:class:`~adventure.terrain.root.plate_field.PlateSample`), never through a
free-standing salt or a second global noise seed.
"""

from __future__ import annotations

from ...seeds import MASK64, mix64, seed_value

_PART_MULTIPLIERS = (
    0x9E3779B97F4A7C15,
    0xC2B2AE3D27D4EB4F,
    0x165667B19E3779F9,
    0xD1B54A32D192ED03,
)
_PART_OFFSET = 0x94D049BB133111EB
_GENERATOR_DOMAIN = "terrain-root-v2:"
_LABEL_DOMAIN = "terrain-label:"


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    return value


class SeedTree:
    """Deterministic key derivation rooted at one world/generator seed.

    ``derive`` is a pure function of ``(root, label, *parts)``.  The small
    label cache is only an optimisation and does not change results.
    """

    __slots__ = ("_root", "generator_id", "_labels")

    def __init__(self, seed_int: int, generator_id: str) -> None:
        _require_int(seed_int, "seed_int")
        if not isinstance(generator_id, str) or generator_id.strip() == "":
            raise ValueError("generator_id must be a non-empty string")
        domain = seed_value(_GENERATOR_DOMAIN + generator_id)
        self._root = mix64((seed_int & MASK64) ^ domain)
        self.generator_id = generator_id
        self._labels: dict[str, int] = {}

    @property
    def root(self) -> int:
        """The root key.  Terrain fields must not use this directly."""
        return self._root

    def _label_key(self, label: str) -> int:
        if not isinstance(label, str) or label == "":
            raise ValueError("derivation label must be a non-empty string")
        key = self._labels.get(label)
        if key is None:
            key = seed_value(_LABEL_DOMAIN + label)
            self._labels[label] = key
        return key

    def derive(self, label: str, *parts: int) -> int:
        """Return a stable 64-bit key derived from this tree."""
        value = mix64(self._root ^ self._label_key(label) ^ (len(parts) & MASK64))
        for index, part in enumerate(parts):
            integer = _require_int(part, f"{label} part {index}")
            multiplier = _PART_MULTIPLIERS[index % len(_PART_MULTIPLIERS)]
            value = mix64(
                value
                ^ ((integer & MASK64) * multiplier & MASK64)
                ^ (_PART_OFFSET + index) & MASK64
            )
        return value & MASK64

    def unit(self, label: str, x: int, y: int, *parts: int) -> float:
        """Return a deterministic value in ``[0, 1)`` for one cell/pair."""
        key = self.derive(label, *parts)
        # Keep the cell coordinates in the hash input.
        value = mix64(key ^ ((x & MASK64) * 0x9E3779B97F4A7C15 & MASK64))
        value = mix64(value ^ ((y & MASK64) * 0xC2B2AE3D27D4EB4F & MASK64))
        return (value >> 11) * (1.0 / (1 << 53))


def derive_child(parent: int, label: str, *parts: int) -> int:
    """Derive a child key from a plate/pair key rather than the world root."""
    value = mix64((parent & MASK64) ^ seed_value(_LABEL_DOMAIN + label) ^ (len(parts) & MASK64))
    for index, part in enumerate(parts):
        integer = _require_int(part, f"{label} part {index}")
        multiplier = _PART_MULTIPLIERS[index % len(_PART_MULTIPLIERS)]
        value = mix64(
            value
            ^ ((integer & MASK64) * multiplier & MASK64)
            ^ (_PART_OFFSET + index) & MASK64
        )
    return value & MASK64


def unit_from_seed(seed: int) -> float:
    """Convert one 64-bit key into a value in ``[0, 1)``."""
    return (mix64(seed) >> 11) * (1.0 / (1 << 53))


__all__ = ["SeedTree", "derive_child", "unit_from_seed"]
