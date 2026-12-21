"""Qt-free terrain appearance metadata for the desktop client."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .generators import get_generator


class AppearanceError(ValueError):
    """The client cannot render a generator or one of its terrains."""


@dataclass(frozen=True, slots=True)
class TerrainAppearance:
    style: str
    palette: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.style, str) or self.style.strip() == "":
            raise ValueError("appearance style must be a non-empty string")
        if not self.palette:
            raise ValueError("appearance palette must not be empty")
        for pair in self.palette:
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or not all(isinstance(color, str) and color for color in pair)
            ):
                raise ValueError("appearance palette entries must be (top, bottom) colors")


_GRASS = TerrainAppearance(
    "grass",
    (
        ("#356046", "#315940"),
        ("#3a6649", "#355e43"),
        ("#3f6a4a", "#395f42"),
        ("#446e4a", "#3d6442"),
    ),
)

_RIVER = TerrainAppearance(
    "river",
    (
        ("#2d5f78", "#244a5f"),
        ("#316783", "#274f66"),
        ("#356f8b", "#2a556d"),
        ("#397793", "#2e5b74"),
    ),
)

_APPEARANCE_BY_GENERATOR = {
    "terrain-v1": {
        0: _GRASS,
        1: _RIVER,
    },
}


def get_generator_appearance(generator_id: str) -> Mapping[int, TerrainAppearance]:
    """Return the complete appearance map for one registered generator."""
    if not isinstance(generator_id, str) or generator_id == "":
        raise AppearanceError("generator id must be a non-empty string")
    try:
        generator = get_generator(generator_id)
    except ValueError as error:
        raise AppearanceError(str(error)) from error
    appearances = _APPEARANCE_BY_GENERATOR.get(generator_id)
    if appearances is None:
        raise AppearanceError(f"no tile appearance registered for generator {generator_id!r}")
    expected = {module.spec.id: module.spec.variants for module in generator.modules}
    actual = {terrain_id: len(appearance.palette) for terrain_id, appearance in appearances.items()}
    if actual != expected:
        raise AppearanceError(
            f"tile appearance for generator {generator_id!r} does not match its terrain variants"
        )
    return appearances
