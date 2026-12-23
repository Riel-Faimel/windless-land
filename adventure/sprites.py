"""Image-file sprite loader for static terrain tiles and structure blocks.

Every static tile and structure-block image is a square PNG under
``adventure/assets/{terrain,structures}/``.  This module resolves that
directory through :mod:`importlib.resources` (so source checkouts, wheels and
PyInstaller onedir builds agree), validates the complete required inventory,
and loads and scales each image once to the requested cell pixel size.  The Qt
widgets keep the resulting pixmaps in memory; paint events never touch disk.

The checked-in 60x60 PNGs are the final static art: Kenney CC0 Roguelike/RPG
pack tiles and motifs regraded into Windless Land's muted palette, then
supersampled and softened into rounded, anti-aliased shapes.  They are shipped
as 60x60 sprites and drawn with ``DEFAULT_SAMPLING = "smooth"``.  Source tiles,
palettes and the rebuild script are documented in
``adventure/assets/README.md``.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap

from .structures.palette import (
    FLOOR_KIND,
    FLOOR_VARIANTS,
    PILLAR_KIND,
    PILLAR_VARIANTS,
    RUBBLE_KIND,
    RUBBLE_VARIANTS,
    WALL_KIND,
    WALL_VARIANTS,
)
from .terrain import (
    DEFAULT_GENERATOR_ID,
    VARIANTS_PER_TERRAIN,
    TerrainAppearance,
    get_generator_appearance,
)

#: The shipped sprites are rounded, anti-aliased 60x60 art, so ``"smooth"``
#: (Qt SmoothTransformation) keeps edges clean at both 30px (DPR 1) and 60px
#: (DPR 2).  ``"nearest"`` remains available as an explicit opt-in.
SamplingMode = Literal["smooth", "nearest"]
SAMPLING_MODES: tuple[SamplingMode, ...] = ("smooth", "nearest")
DEFAULT_SAMPLING: SamplingMode = "smooth"

#: Smallest accepted source edge; the shipped art is 60x60.
MIN_SOURCE_PIXELS = 16

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SAMPLING_MODES = {
    "smooth": Qt.TransformationMode.SmoothTransformation,
    "nearest": Qt.TransformationMode.FastTransformation,
}


class SpriteAssetError(RuntimeError):
    """A required static sprite is missing, unreadable or not usable as art."""


def _terrain_variants() -> Mapping[str, int]:
    appearances = get_generator_appearance(DEFAULT_GENERATOR_ID)
    return MappingProxyType(
        {appearance.style: len(appearance.palette) for appearance in appearances.values()}
    )


#: Exact style/variant inventory the renderer needs, keyed by appearance style.
TERRAIN_SPRITE_VARIANTS: Mapping[str, int] = _terrain_variants()
#: Exact kind/variant inventory the renderer needs, keyed by palette kind.
STRUCTURE_SPRITE_VARIANTS: Mapping[str, int] = MappingProxyType(
    {
        WALL_KIND: WALL_VARIANTS,
        PILLAR_KIND: PILLAR_VARIANTS,
        FLOOR_KIND: FLOOR_VARIANTS,
        RUBBLE_KIND: RUBBLE_VARIANTS,
    }
)


def required_asset_names() -> tuple[str, ...]:
    """Return every required PNG path relative to the assets directory."""
    names = [
        f"terrain/{style}_{variant}.png"
        for style, variants in TERRAIN_SPRITE_VARIANTS.items()
        for variant in range(variants)
    ]
    names.extend(
        f"structures/{kind}_{variant}.png"
        for kind, variants in STRUCTURE_SPRITE_VARIANTS.items()
        for variant in range(variants)
    )
    return tuple(names)


def assets_dir() -> Path:
    """Return the packaged ``adventure/assets`` directory.

    ``importlib.resources`` follows the package location in a source checkout,
    an unpacked wheel and a PyInstaller onedir bundle (where the spec places the
    data under ``adventure/assets``).
    """
    return Path(resources.files(__package__)).joinpath("assets")


def _load_validated_image(path: Path, relative: str) -> QImage:
    """Decode one required PNG or raise a precise :class:`SpriteAssetError`."""
    if not path.is_file():
        raise SpriteAssetError(
            f"missing sprite asset {relative!r}; expected a PNG at {path}"
        )
    try:
        with path.open("rb") as handle:
            signature = handle.read(len(_PNG_SIGNATURE))
    except OSError as error:
        raise SpriteAssetError(
            f"cannot read sprite asset {relative!r} at {path}: {error}"
        ) from error
    if signature != _PNG_SIGNATURE:
        raise SpriteAssetError(f"sprite asset {relative!r} is not a PNG file: {path}")
    image = QImage(str(path))
    if image.isNull():
        raise SpriteAssetError(f"unreadable sprite asset {relative!r}: {path}")
    if image.width() != image.height():
        raise SpriteAssetError(
            f"sprite asset {relative!r} must be square, "
            f"got {image.width()}x{image.height()}: {path}"
        )
    if image.width() < MIN_SOURCE_PIXELS:
        raise SpriteAssetError(
            f"sprite asset {relative!r} is too small "
            f"({image.width()}x{image.height()}); "
            f"the minimum edge is {MIN_SOURCE_PIXELS}px: {path}"
        )
    if not image.hasAlphaChannel():
        raise SpriteAssetError(
            f"sprite asset {relative!r} must have an alpha channel (RGBA PNG): {path}"
        )
    return image


def validate_assets(root: str | Path | None = None) -> None:
    """Fail fast unless every required PNG is present, loadable and valid.

    ``root`` overrides ``assets_dir()`` for tests and tooling.  No procedural
    fallback exists: a missing or malformed sprite always raises
    :class:`SpriteAssetError`.
    """
    directory = Path(root) if root is not None else assets_dir()
    if not directory.is_dir():
        raise SpriteAssetError(f"sprite asset directory not found: {directory}")
    for relative in required_asset_names():
        _load_validated_image(directory / relative, relative)


class SpriteBank:
    """All required static sprites for one target cell size, validated once.

    Every source PNG is decoded and scaled to ``cell_pixels`` square when the
    bank is constructed, then cached as premultiplied ARGB ``QImage`` objects.
    The images are functional without a ``QApplication``; only turning them
    into ``QPixmap`` needs a running GUI application.
    """

    def __init__(
        self,
        cell_pixels: int,
        *,
        root: str | Path | None = None,
        sampling: SamplingMode = DEFAULT_SAMPLING,
    ) -> None:
        if isinstance(cell_pixels, bool) or not isinstance(cell_pixels, int) or cell_pixels < 1:
            raise ValueError("cell_pixels must be a positive integer")
        if sampling not in _SAMPLING_MODES:
            raise ValueError(
                f"unknown sprite sampling mode {sampling!r}; expected one of {SAMPLING_MODES}"
            )
        self.cell_pixels = cell_pixels
        self.sampling = sampling
        self.root = Path(root) if root is not None else assets_dir()
        if not self.root.is_dir():
            raise SpriteAssetError(f"sprite asset directory not found: {self.root}")
        transform = _SAMPLING_MODES[sampling]
        images: dict[str, QImage] = {}
        for relative in required_asset_names():
            image = _load_validated_image(self.root / relative, relative)
            scaled = image.scaled(
                cell_pixels,
                cell_pixels,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                transform,
            )
            if scaled.isNull() or scaled.width() != cell_pixels or scaled.height() != cell_pixels:
                raise SpriteAssetError(
                    f"could not scale sprite asset {relative!r} to "
                    f"{cell_pixels}x{cell_pixels}: {self.root / relative}"
                )
            images[relative] = scaled.convertToFormat(
                QImage.Format.Format_ARGB32_Premultiplied
            )
        self._images = images

    def _image(self, relative: str) -> QImage:
        try:
            return self._images[relative]
        except KeyError:
            raise SpriteAssetError(
                f"no static sprite is registered for {relative!r}"
            ) from None

    def terrain_image(self, style: str, variant: int) -> QImage:
        """Return the cached, scaled image for a terrain appearance variant."""
        return self._image(f"terrain/{style}_{variant}.png")

    def structure_image(self, kind: str, variant: int) -> QImage:
        """Return the cached, scaled image for a structure-block variant."""
        return self._image(f"structures/{kind}_{variant}.png")


_BANKS: dict[tuple[str, int, str], SpriteBank] = {}
_BANKS_LOCK = threading.Lock()


def get_sprite_bank(
    *,
    cell_pixels: int,
    root: str | Path | None = None,
    sampling: SamplingMode = DEFAULT_SAMPLING,
) -> SpriteBank:
    """Return the process-wide scaled-image bank for one target cell size."""
    directory = (Path(root) if root is not None else assets_dir()).resolve()
    key = (str(directory), cell_pixels, sampling)
    with _BANKS_LOCK:
        bank = _BANKS.get(key)
        if bank is None:
            bank = SpriteBank(cell_pixels, root=directory, sampling=sampling)
            _BANKS[key] = bank
        return bank


def clear_sprite_cache() -> None:
    """Drop the process-wide scaled-image cache (tests and tooling)."""
    with _BANKS_LOCK:
        _BANKS.clear()


def pixmap_from_image(image: QImage) -> QPixmap:
    """Convert a cached image to a pixmap; requires a GUI application."""
    pixmap = QPixmap.fromImage(image)
    if pixmap.isNull():
        raise SpriteAssetError("could not create a pixmap; is a QGuiApplication running?")
    return pixmap


def load_terrain_pixmaps(
    appearances: Mapping[int, TerrainAppearance],
    *,
    cell_pixels: int,
    root: str | Path | None = None,
    sampling: SamplingMode = DEFAULT_SAMPLING,
) -> dict[int, QPixmap]:
    """Build the tile-code -> pixmap map expected by the game and map canvases."""
    bank = get_sprite_bank(cell_pixels=cell_pixels, root=root, sampling=sampling)
    pixmaps: dict[int, QPixmap] = {}
    for terrain_id, appearance in appearances.items():
        for variant in range(len(appearance.palette)):
            code = terrain_id * VARIANTS_PER_TERRAIN + variant
            pixmaps[code] = pixmap_from_image(
                bank.terrain_image(appearance.style, variant)
            )
    return pixmaps


def load_structure_pixmaps(
    *,
    cell_pixels: int,
    root: str | Path | None = None,
    sampling: SamplingMode = DEFAULT_SAMPLING,
) -> dict[tuple[str, int], QPixmap]:
    """Build the (kind, variant) -> pixmap map for structure blocks."""
    bank = get_sprite_bank(cell_pixels=cell_pixels, root=root, sampling=sampling)
    return {
        (kind, variant): pixmap_from_image(bank.structure_image(kind, variant))
        for kind, variants in STRUCTURE_SPRITE_VARIANTS.items()
        for variant in range(variants)
    }


__all__ = [
    "DEFAULT_SAMPLING",
    "MIN_SOURCE_PIXELS",
    "SAMPLING_MODES",
    "SamplingMode",
    "SpriteAssetError",
    "SpriteBank",
    "STRUCTURE_SPRITE_VARIANTS",
    "TERRAIN_SPRITE_VARIANTS",
    "assets_dir",
    "clear_sprite_cache",
    "get_sprite_bank",
    "load_structure_pixmaps",
    "load_terrain_pixmaps",
    "pixmap_from_image",
    "required_asset_names",
    "validate_assets",
]
