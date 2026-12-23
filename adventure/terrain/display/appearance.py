"""Qt-free terrain appearance metadata for the desktop client."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from ..core.generators import get_generator


class AppearanceError(ValueError):
    """The client cannot render a generator or one of its terrains."""


@dataclass(frozen=True, slots=True)
class TerrainAppearance:
    style: str
    palette: tuple[tuple[str, str], ...]
    walk_animation_scale: float = 1.0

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
        if isinstance(self.walk_animation_scale, bool) or not isinstance(
            self.walk_animation_scale, (int, float)
        ):
            raise ValueError("walk animation scale must be a number")
        scale = float(self.walk_animation_scale)
        if not math.isfinite(scale) or scale < 1.0:
            raise ValueError("walk animation scale must be finite and at least 1")
        object.__setattr__(self, "walk_animation_scale", scale)


_GRASS = TerrainAppearance(
    "grass",
    (
        ("#356046", "#315940"),
        ("#3a6649", "#355e43"),
        ("#3f6a4a", "#395f42"),
        ("#446e4a", "#3d6442"),
    ),
)

_WETLAND = TerrainAppearance(
    "wetland",
    (
        ("#3f614c", "#365243"),
        ("#45684f", "#3a5846"),
        ("#4b6e52", "#3e5d47"),
        ("#527556", "#435f49"),
    ),
    walk_animation_scale=1.8,
)

_STREAM = TerrainAppearance(
    "stream",
    (
        ("#356f80", "#2d5a6b"),
        ("#3b7889", "#326273"),
        ("#43818f", "#376a79"),
        ("#4a8a96", "#3c727f"),
    ),
    walk_animation_scale=1.8,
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

_GREAT_RIVER = TerrainAppearance(
    "great_river",
    (
        ("#26536d", "#1d3f55"),
        ("#2b5c77", "#21465c"),
        ("#316582", "#254b62"),
        ("#366f8b", "#29516a"),
    ),
)

_OCEAN = TerrainAppearance(
    "ocean",
    (
        ("#1d4260", "#16324a"),
        ("#20496a", "#18374f"),
        ("#255175", "#1b3c55"),
        ("#2a597f", "#1e425b"),
    ),
)

_TUNDRA = TerrainAppearance(
    "tundra",
    (
        ("#6b7c72", "#556a62"),
        ("#748379", "#5c6f66"),
        ("#7c897d", "#627269"),
        ("#697c7b", "#536866"),
    ),
)

_SNOW = TerrainAppearance(
    "snow",
    (
        ("#dfe6ee", "#b6c2d2"),
        ("#e7edf2", "#c0cad8"),
        ("#d5dfea", "#aebccd"),
        ("#eef2f6", "#c6d0dc"),
    ),
)

_RIVERBANK = TerrainAppearance(
    "riverbank",
    (
        ("#b6a37c", "#937f5d"),
        ("#aaa391", "#827b6b"),
        ("#958264", "#6e5f48"),
        ("#756e60", "#514c43"),
    ),
)

_APPEARANCE_BY_GENERATOR = {
    "terrain-v2": {
        0: _GRASS,
        1: _RIVER,
        2: _WETLAND,
        3: _STREAM,
        4: _GREAT_RIVER,
        5: _OCEAN,
        6: _TUNDRA,
        7: _SNOW,
        8: _RIVERBANK,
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


__all__ = ["AppearanceError", "TerrainAppearance", "get_generator_appearance"]
