"""Rebuild the 49 Windless Land terrain/structure sprites from Kenney's CC0 art.

Source: Kenney's "Roguelike/RPG pack" (CC0 1.0), sheet
``Spritesheet/roguelikeSheet_transparent.png`` (16x16 tiles on a 17px pitch).
Download page: https://kenney.nl/assets/roguelike-rpg-pack

The original sheet is *not* shipped.  This generator reads the fetched sheet,
crops individual tiles / motifs, regrades them into Windless Land's muted
palette, adds small matching pixel details (ripples, pebbles, cracks, moss) and
writes 60x60 RGBA PNGs.  Every sprite is authored on a 16x16 source grid, then
supersampled 30x (to 480px), gently blurred + unsharp-masked to round corners
and keep contrast, and downsampled with Lanczos to a smooth 60x60 sprite.
Terrain is filtered on a wrapped 3x3 tiling so edges stay seamless; structures
are filtered premultiplied so transparent edges stay clean.  The game loads
these softened sprites with smooth sampling.

Run from the repository root:

    python scripts/build-kenney-art.py --sheet path/to/roguelikeSheet_transparent.png

The source tile map for every output lives in ``adventure/assets/README.md``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SHEET = (
    ROOT
    / ".cache"
    / "kenney-pack"
    / "extracted"
    / "Spritesheet"
    / "roguelikeSheet_transparent.png"
)
DEFAULT_OUT = ROOT / "adventure" / "assets"

TILE = 16
PITCH = 17
FINAL_SIZE = 60
#: 16 px authoring grid -> 480 px working canvas before filtering/downsampling.
SUPERSAMPLE = 30

#: Rounded-soften settings.  ``radius`` is a Gaussian radius in source pixels
#: (applied at 480 px), ``unsharp`` is Pillow's UnsharpMask percent used to
#: restore local contrast before the Lanczos downsample to 60 px.
TERRAIN_SOFTEN = {"radius": 0.40, "unsharp": 70, "unsharp_factor": 1.5}
STRUCTURE_SOFTEN = {"radius": 0.30, "unsharp": 100, "unsharp_factor": 1.5}

Colour = tuple[int, int, int]
RGBA = tuple[int, int, int, int]


# --------------------------------------------------------------------------- colours


def hex_rgb(value: str) -> Colour:
    value = value.lstrip("#")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def shift(colour: Colour, amount: int) -> Colour:
    return tuple(max(0, min(255, channel + amount)) for channel in colour)  # type: ignore[return-value]


def blend(a: Colour, b: Colour, t: float) -> Colour:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


# --------------------------------------------------------------------------- sheet access


class Sheet:
    def __init__(self, image: Image.Image) -> None:
        self.pixels = np.asarray(image.convert("RGBA"), dtype=np.uint8)

    def tile(self, col: int, row: int) -> np.ndarray:
        """Return the 16x16 RGBA tile at grid position (col, row)."""
        x, y = col * PITCH, row * PITCH
        tile = self.pixels[y : y + TILE, x : x + TILE]
        if tile.shape != (TILE, TILE, 4):
            raise ValueError(f"sheet has no tile at ({col}, {row})")
        return tile.copy()


def load_sheet(path: Path) -> Sheet:
    if not path.is_file():
        raise SystemExit(
            f"Kenney sheet not found: {path}\n"
            "Download the CC0 'Roguelike/RPG pack' from "
            "https://kenney.nl/assets/roguelike-rpg-pack and pass --sheet."
        )
    image = Image.open(path)
    if image.size != (968, 526):
        raise SystemExit(f"unexpected sheet size {image.size}; expected (968, 526)")
    return Sheet(image)


# --------------------------------------------------------------------------- recolouring


def unique_luminances(tile: np.ndarray) -> list[int]:
    opaque = tile[tile[..., 3] > 0][:, :3].astype(np.int32)
    lums = (
        299 * opaque[:, 0] + 587 * opaque[:, 1] + 114 * opaque[:, 2]
    ) // 1000
    return sorted({int(v) for v in lums})


def recolor_ranked(tile: np.ndarray, ramp: list[str] | list[Colour]) -> np.ndarray:
    """Map a tile's distinct luminance ranks onto a hand-picked dark->light ramp.

    Kenney's terrain fills use a handful of flat tones; ranking them keeps the
    original speck/shadow shapes while replacing the bright palette exactly.
    """
    colours = [
        hex_rgb(c) if isinstance(c, str) else c for c in ramp
    ]
    lums = unique_luminances(tile)
    out = tile.copy()
    ys, xs = (out[..., 3] > 0).nonzero()
    for y, x in zip(ys.tolist(), xs.tolist()):
        r, g, b = (int(v) for v in out[y, x, :3])
        lum = (299 * r + 587 * g + 114 * b) / 1000.0
        index = min(range(len(lums)), key=lambda i: abs(lums[i] - lum))
        t = index / max(1, len(lums) - 1)
        pos = t * (len(colours) - 1)
        lo = int(np.floor(pos))
        hi = min(len(colours) - 1, lo + 1)
        colour = blend(colours[lo], colours[hi], pos - lo)
        out[y, x, :3] = colour
    return out


def recolor_exact(tile: np.ndarray, mapping: dict[Colour, str | Colour]) -> np.ndarray:
    """Recolour a small motif by exact source colour (used for cropped motifs)."""
    out = tile.copy()
    resolved: dict[Colour, Colour] = {
        key: (hex_rgb(value) if isinstance(value, str) else value)
        for key, value in mapping.items()
    }
    for y in range(out.shape[0]):
        for x in range(out.shape[1]):
            if out[y, x, 3] == 0:
                continue
            key = tuple(int(v) for v in out[y, x, :3])
            if key not in resolved:
                raise KeyError(f"motif colour {key} has no palette entry")
            out[y, x, :3] = resolved[key]
    return out


def recolor_greys(tile: np.ndarray, mapping: dict[int, Colour]) -> np.ndarray:
    """Recolour Kenney's grey stone-tile ramp by source grey level."""
    out = tile.copy()
    for y in range(out.shape[0]):
        for x in range(out.shape[1]):
            if out[y, x, 3] == 0:
                continue
            grey = int(out[y, x, 0])
            key = min(mapping, key=lambda k: abs(k - grey))
            out[y, x, :3] = mapping[key]
    return out


# --------------------------------------------------------------------------- pixel helpers


def paint(canvas: np.ndarray, x: int, y: int, colour: Colour | RGBA) -> None:
    if 0 <= x < canvas.shape[1] and 0 <= y < canvas.shape[0]:
        if len(colour) == 3:
            canvas[y, x] = (*colour, 255)
        else:
            canvas[y, x] = colour


def stamp(
    canvas: np.ndarray,
    motif: np.ndarray,
    x: int,
    y: int,
    *,
    crop: tuple[int, int, int, int] | None = None,
) -> None:
    """Alpha-composite a motif (only 0/255 alpha) onto a canvas."""
    if crop is not None:
        left, top, right, bottom = crop
        motif = motif[top:bottom, left:right]
    for my in range(motif.shape[0]):
        ty = y + my
        if not 0 <= ty < canvas.shape[0]:
            continue
        for mx in range(motif.shape[1]):
            tx = x + mx
            if not 0 <= tx < canvas.shape[1] or motif[my, mx, 3] == 0:
                continue
            if motif[my, mx, 3] == 255:
                canvas[ty, tx] = motif[my, mx]
            else:
                alpha = motif[my, mx, 3] / 255.0
                base = canvas[ty, tx, :3].astype(float)
                canvas[ty, tx, :3] = np.round(
                    base * (1 - alpha) + motif[my, mx, :3].astype(float) * alpha
                ).astype(np.uint8)
                canvas[ty, tx, 3] = max(int(canvas[ty, tx, 3]), int(motif[my, mx, 3]))


def stamp_pattern(
    canvas: np.ndarray,
    pattern: list[str],
    x: int,
    y: int,
    colours: dict[str, Colour],
) -> None:
    """Stamp an ASCII pixel pattern; '.' and unmapped chars leave pixels alone."""
    for j, row in enumerate(pattern):
        for i, char in enumerate(row):
            if char in colours:
                paint(canvas, x + i, y + j, colours[char])


def bbox_crop(tile: np.ndarray) -> np.ndarray:
    """Crop a motif tile to the bounding box of its opaque pixels."""
    ys, xs = np.nonzero(tile[..., 3] > 0)
    return tile[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]


# --------------------------------------------------------------------------- Kenney motifs

FLOWER_AT = (31, 9)       # white four-petal flower on a leaf mound, 8x8
LILY_PAIR_AT = (28, 10)   # two round lily pads / clover leaves, 12x12
LILY_SINGLE_AT = (28, 11)  # one round lily pad, 11x8


def flower(sheet: Sheet, mapping: dict[Colour, str]) -> np.ndarray:
    return bbox_crop(recolor_exact(sheet.tile(*FLOWER_AT), mapping))


def lily_pair(sheet: Sheet, mapping: dict[Colour, str]) -> np.ndarray:
    return bbox_crop(recolor_exact(sheet.tile(*LILY_PAIR_AT), mapping))


def lily_single(sheet: Sheet, mapping: dict[Colour, str]) -> np.ndarray:
    return bbox_crop(recolor_exact(sheet.tile(*LILY_SINGLE_AT), mapping))


# Kenney source colours of the small motifs (so callers can remap cleanly).
FLOWER_COLOURS: dict[Colour, str] = {
    (153, 153, 153): "outline",
    (223, 223, 223): "petal",
    (194, 194, 194): "petal_shade",
    (255, 201, 14): "centre",
    (99, 149, 53): "leaf_shade",
    (123, 173, 44): "leaf",
}
LILY_COLOURS: dict[Colour, str] = {
    (99, 149, 53): "outline",
    (121, 183, 66): "pad",
    (149, 200, 102): "pad_light",
}


def theme_map(theme: dict[str, str]) -> dict[Colour, str]:
    return theme_map_named(FLOWER_COLOURS, theme)


def theme_map_named(source: dict[Colour, str], theme: dict[str, str]) -> dict[Colour, str]:
    return {source_colour: theme[name] for source_colour, name in source.items()}


def lily_map(theme: dict[str, str]) -> dict[Colour, str]:
    return theme_map_named(LILY_COLOURS, theme)


# --------------------------------------------------------------------------- small original details

# Hand-drawn in Kenney's chunky 16px style; they stay tiny so the Kenney base
# texture and motifs remain the visual lead.
RIPPLE_DASH = [
    "..LLLLLL....",
    ".....DDDD...",
]
RIPPLE_ARC = [
    "...LLL...",
    "..L...L..",
    ".L.....L.",
]
RIPPLE_SMALL = [
    "..LLL..",
    ".L...L.",
]
WET_GLINT = [
    "..GG..",
    "......",
    "....GG",
]
DRY_TUFT = [
    "..L...L..",
    ".LML.LML.",
    "..L.M.L..",
    "..D.M.D..",
    ".DD.M.DD.",
    "..DDMDD..",
]
DRY_TUFT_SMALL = [
    "..L..L..",
    ".LML.ML.",
    "..L.M.L.",
    "..DMD.D.",
]
SNOW_DRIFT = [
    "...HHHHHH.....",
    ".HH......HH...",
    "H..........HH.",
    ".SSSSSSSSSSSS.",
]
SNOW_SPARKLE = [
    "..H..",
    "..L..",
    "HLBHL",
    "..L..",
    "..H..",
]
SNOW_SPARKLE_SMALL = [
    ".H.",
    "HLH",
    ".H.",
]
SNOW_PRINT = [
    ".ooo.",
    "oSSSo",
    "oSSLo",
    ".ooo.",
]
SNOW_PRINT_SMALL = [
    ".oo.",
    "oSSo",
    "oSLo",
    ".oo.",
]
FROST_PATCH = [
    "...LLLLLL...",
    "..LHHHHLLL..",
    ".LHHLLLLLLD.",
    ".LLLLLLLLDD.",
    "..SLLLLDDD..",
    "...SSSSSS...",
]
RIPPLE_SAND = [
    "..LLLLLL......",
    ".L......LL....",
    "...DDDDDDDD...",
]
RIPPLE_SAND_SMALL = [
    "..LLLL.....",
    "......LL...",
    "...DDDDDD..",
]

# Rounded little stones (5x4, 4x3 and 6x5): outline / highlight / light / base / shade.
STONE_SMALL = [
    ".ooo.",
    "oHLLo",
    "oBBS.",
    ".oo..",
]
STONE_TINY = [
    ".oo.",
    "oHBo",
    ".oo.",
]
STONE_MEDIUM = [
    ".oooo.",
    "oHHLLo",
    "oLBBBSo",
    "oBBSSs.",
    ".oooo..",
]


def stone_colours(theme: dict[str, str | Colour]) -> dict[str, Colour]:
    return {
        key: (hex_rgb(value) if isinstance(value, str) else value)
        for key, value in theme.items()
    }


# --------------------------------------------------------------------------- terrain


#: Uniform RGB offset per terrain style so the mean *daylight* luminance of the
#: four variants stays on top of the previous art's palette (measured against
#: the placeholder PNGs / Appearance palette).  The existing solar night tint
#: still supplies the darkening after dusk; these ramps are not night grades.
STYLE_GRADE_SHIFT: dict[str, int] = {
    "grass": -8,
    "river": -6,
    "wetland": -11,
    "stream": -3,
    "great_river": 1,
    "ocean": 1,
    "tundra": -6,
    "snow": 19,
    "riverbank": -7,
}


def grass_ramp(variant: int) -> list[Colour]:
    base = ["#35563f", "#40654a", "#4d7352", "#5e8461"]
    bump = variant * 2 + STYLE_GRADE_SHIFT["grass"]
    return [shift(hex_rgb(c), bump) for c in base]


def build_grass(sheet: Sheet, variant: int) -> np.ndarray:
    ramp = grass_ramp(variant)
    img = recolor_ranked(sheet.tile(3, 16), ramp)
    lums = unique_luminances(sheet.tile(3, 16))
    dark_lum, light_lum = lums[0], lums[-1]

    def replace_lum(lum: int, colour: Colour) -> None:
        source = sheet.tile(3, 16)
        for y in range(TILE):
            for x in range(TILE):
                if source[y, x, 3] == 0:
                    continue
                value = (
                    299 * int(source[y, x, 0])
                    + 587 * int(source[y, x, 1])
                    + 114 * int(source[y, x, 2])
                ) // 1000
                if value == lum:
                    img[y, x, :3] = colour

    clover_theme = {
        "outline": "#2f4b3a",
        "pad": "#587b59",
        "pad_light": "#73946d",
    }
    flower_theme = {
        "outline": "#3a5848",
        "petal": "#d6d1ae",
        "petal_shade": "#b6b593",
        "centre": "#c7a05a",
        "leaf_shade": "#365a44",
        "leaf": "#4a7152",
    }
    if variant == 0:
        # Soft plain grass with one little clover sprig.
        stamp_pattern(
            img,
            ["..L..", ".LDL.", "..D.."],
            10,
            3,
            {"L": shift(ramp[2], 12), "D": ramp[0]},
        )
    elif variant == 1:
        # Picked / plain state: no flowers, just quiet tufts and no bright flecks.
        for lum in lums[2:]:
            replace_lum(lum, ramp[1])
        stamp_pattern(
            img,
            ["L..L", ".DD.", "...."],
            2,
            4,
            {"L": ramp[2], "D": ramp[0]},
        )
        stamp_pattern(
            img,
            [".L.", "LDL", ".D."],
            10,
            11,
            {"L": ramp[3], "D": ramp[0]},
        )
    elif variant == 2:
        # FLOWER_VARIANT = 2: one rounded Kenney blossom in muted ivory and a
        # tiny four-pixel star bud, kept small so the dark grass stays calm.
        blossom = flower(sheet, theme_map(flower_theme))
        stamp(img, blossom, 4, 5)
        stamp_pattern(
            img,
            ["P.P", ".C.", "P.P"],
            12,
            3,
            {"P": hex_rgb("#c3c09d"), "C": hex_rgb("#b39358")},
        )
    else:
        # One clover patch from Kenney's round lily-pad motif, plus a sprout.
        clover = lily_single(sheet, lily_map(clover_theme))
        stamp(img, clover, 3, 5)
        stamp_pattern(
            img,
            ["LL", ".L"],
            12,
            2,
            {"L": hex_rgb("#6b8b66")},
        )
    img[..., 3] = 255
    return img


WATER_PALETTES: dict[str, tuple[Colour, Colour, Colour, Colour]] = {
    "stream": (hex_rgb("#2a5967"), hex_rgb("#356e7e"), hex_rgb("#478596"), hex_rgb("#6a9ea7")),
    "river": (hex_rgb("#234c62"), hex_rgb("#2e6079"), hex_rgb("#3c748d"), hex_rgb("#5d8fa3")),
    "great_river": (hex_rgb("#1d4057"), hex_rgb("#274f6a"), hex_rgb("#33627e"), hex_rgb("#548097")),
    "ocean": (hex_rgb("#153048"), hex_rgb("#1e3f5c"), hex_rgb("#294e72"), hex_rgb("#4b7290")),
}


def water_ramp(style: str, variant: int) -> dict[str, Colour]:
    deep, base, light, glint = WATER_PALETTES[style]
    bump = variant * 2 + STYLE_GRADE_SHIFT[style]
    return {
        "D": shift(deep, bump),
        "B": shift(base, bump),
        "L": shift(light, bump),
        "G": shift(glint, bump),
    }


def build_water(sheet: Sheet, style: str, variant: int) -> np.ndarray:
    ramp = water_ramp(style, variant)
    if variant == 0:
        img = recolor_ranked(sheet.tile(0, 0), [ramp["B"], ramp["L"]])
    elif variant == 1:
        img = recolor_ranked(sheet.tile(1, 0), [ramp["B"], ramp["L"]])
        stamp_pattern(img, RIPPLE_DASH, 3, 8, ramp)
    elif variant == 2:
        img = recolor_ranked(sheet.tile(11, 8), [ramp["B"], ramp["L"]])
        paint(img, 2, 12, ramp["G"])
        paint(img, 13, 3, ramp["G"])
    else:
        img = recolor_ranked(sheet.tile(3, 1), [ramp["B"], ramp["L"]])
        stamp_pattern(img, RIPPLE_ARC, 2, 4, ramp)
        stamp_pattern(img, RIPPLE_SMALL, 9, 11, ramp)
        paint(img, 11, 9, ramp["G"])
    img[..., 3] = 255
    return img


def wetland_ramp(variant: int) -> dict[str, Colour]:
    bump = variant * 2 + STYLE_GRADE_SHIFT["wetland"]
    return {
        "D": shift(hex_rgb("#324f42"), bump),
        "B": shift(hex_rgb("#3f604c"), bump),
        "L": shift(hex_rgb("#4e6f58"), bump),
        "G": shift(hex_rgb("#58808a"), bump),  # teal water glint
        "g": shift(hex_rgb("#42666a"), bump),
    }


def build_wetland(sheet: Sheet, variant: int) -> np.ndarray:
    ramp = wetland_ramp(variant)
    img = recolor_ranked(sheet.tile(11, 11), [ramp["B"], ramp["L"]])
    lily_theme = {
        "outline": "#2f4a3a",
        "pad": "#55795a",
        "pad_light": "#70936b",
    }
    if variant == 0:
        stamp_pattern(img, WET_GLINT, 8, 2, {"G": ramp["G"]})
        stamp_pattern(img, RIPPLE_SMALL, 2, 10, {"L": ramp["g"], "D": ramp["D"]})
    elif variant == 1:
        stamp(img, lily_pair(sheet, lily_map(lily_theme)), 2, 2)
        stamp_pattern(img, WET_GLINT, 10, 11, {"G": ramp["G"]})
    elif variant == 2:
        stamp(img, lily_single(sheet, lily_map(lily_theme)), 3, 4)
        paint(img, 2, 2, ramp["G"])
        paint(img, 3, 2, ramp["G"])
        paint(img, 13, 11, ramp["G"])
    else:
        reeds = [
            "..HH...HH..",
            "..HL...HL..",
            "..MM...MM..",
            ".LMM..LMM..",
            "..MM...MM..",
            "..MMM.MMM..",
            "...MMMMM...",
            "....MMM....",
            "...DMMMD...",
            "....DDD....",
        ]
        stamp_pattern(
            img,
            reeds,
            2,
            3,
            {
                "H": hex_rgb("#8d7b5b"),
                "L": hex_rgb("#a7906a"),
                "M": hex_rgb("#5c7e60"),
                "D": hex_rgb("#324d3d"),
            },
        )
        stamp_pattern(img, RIPPLE_SMALL, 9, 11, {"L": ramp["g"], "D": ramp["D"]})
        stamp_pattern(img, WET_GLINT, 1, 13, {"G": ramp["G"]})
    img[..., 3] = 255
    return img


def tundra_ramp(variant: int) -> list[Colour]:
    base = ["#586960", "#68796f", "#78877c", "#8b9487"]
    bump = variant * 2 + STYLE_GRADE_SHIFT["tundra"]
    return [shift(hex_rgb(c), bump) for c in base]


def build_tundra(sheet: Sheet, variant: int) -> np.ndarray:
    ramp = tundra_ramp(variant)
    img = recolor_ranked(sheet.tile(3, 16), ramp)
    pebble = stone_colours(
        {
            "o": "#3d4946",
            "H": "#a6aa9d",
            "L": "#9a9f93",
            "B": "#868d85",
            "S": "#6c7570",
            "D": "#55605c",
        }
    )
    if variant == 0:
        paint(img, 11, 4, ramp[3])
        paint(img, 12, 4, ramp[2])
        paint(img, 3, 11, ramp[2])
    elif variant == 1:
        dry = {
            "L": hex_rgb("#a7a17b"),
            "M": hex_rgb("#8f8c6a"),
            "D": hex_rgb("#4f5b4e"),
        }
        stamp_pattern(img, DRY_TUFT, 3, 6, dry)
        stamp_pattern(img, DRY_TUFT_SMALL, 9, 1, dry)
    elif variant == 2:
        stamp_pattern(img, STONE_MEDIUM, 2, 8, pebble)
        stamp_pattern(img, STONE_SMALL, 9, 3, pebble)
        paint(img, 12, 12, pebble["B"])
        paint(img, 13, 12, pebble["S"])
    else:
        frost = {
            "L": hex_rgb("#a0afae"),
            "H": hex_rgb("#b6c1bd"),
            "D": hex_rgb("#718481"),
            "S": hex_rgb("#829492"),
        }
        stamp_pattern(img, FROST_PATCH, 2, 5, frost)
        dry = {"L": hex_rgb("#a7a17b"), "M": hex_rgb("#8f8c6a"), "D": hex_rgb("#4f5b4e")}
        stamp_pattern(img, DRY_TUFT_SMALL, 9, 10, dry)
    img[..., 3] = 255
    return img


def snow_ramp(variant: int) -> list[Colour]:
    # Matched to the existing game's slate-blue snow (darker than Kenney's
    # white ice and a little darker than the old bright placeholder).
    base = ["#a2b4bf", "#b4c3cc", "#c2ced5", "#cdd6d9"]
    bump = variant * 2 + STYLE_GRADE_SHIFT["snow"]
    return [shift(hex_rgb(c), bump) for c in base]


def build_snow(sheet: Sheet, variant: int) -> np.ndarray:
    ramp = snow_ramp(variant)
    img = recolor_ranked(sheet.tile(3, 16), ramp)
    bump = variant * 2 + STYLE_GRADE_SHIFT["snow"]
    highlight = shift(hex_rgb("#d0d8da"), bump)
    shadow = shift(hex_rgb("#96a9b4"), bump)
    if variant == 0:
        paint(img, 12, 3, highlight)
        paint(img, 3, 12, highlight)
        paint(img, 4, 11, shift(ramp[2], 4))
    elif variant == 1:
        stamp_pattern(
            img,
            SNOW_DRIFT,
            2,
            5,
            {"H": highlight, "S": shadow, "L": ramp[2]},
        )
    elif variant == 2:
        stamp_pattern(
            img,
            SNOW_SPARKLE,
            2,
            3,
            {"H": highlight, "L": ramp[3], "B": shadow},
        )
        stamp_pattern(
            img,
            SNOW_SPARKLE_SMALL,
            10,
            9,
            {"H": highlight, "L": ramp[3]},
        )
    else:
        stamp_pattern(
            img,
            SNOW_PRINT,
            3,
            4,
            {"o": shadow, "S": shift(ramp[0], -6), "L": highlight},
        )
        stamp_pattern(
            img,
            SNOW_PRINT_SMALL,
            9,
            9,
            {"o": shadow, "S": shift(ramp[0], -6), "L": highlight},
        )
    img[..., 3] = 255
    return img


RIVERBANK_RAMPS: dict[int, dict[str, str]] = {
    0: {  # warm sand
        "D": "#87765c", "B": "#a08e6e", "L": "#b09d7e", "H": "#bfae8f",
        "o": "#4a453b", "sH": "#b3ad99", "sL": "#a6a18d", "sB": "#918c79", "sS": "#7a7666",
    },
    1: {  # pale grey gravel
        "D": "#7f7969", "B": "#989280", "L": "#a9a391", "H": "#bab4a1",
        "o": "#42463f", "sH": "#afb3aa", "sL": "#999e96", "sB": "#838981", "sS": "#6e746e",
    },
    2: {  # umber earth
        "D": "#756650", "B": "#8d7c64", "L": "#9f8c70", "H": "#b09c80",
        "o": "#3c352c", "sH": "#b2aa94", "sL": "#9e9680", "sB": "#89826e", "sS": "#716b5b",
    },
    3: {  # dark grey-brown bank
        "D": "#696458", "B": "#807a6c", "L": "#928b7c", "H": "#a39c8c",
        "o": "#33312c", "sH": "#a5a79e", "sL": "#92958c", "sB": "#7e827a", "sS": "#676c67",
    },
}


def build_riverbank(sheet: Sheet, variant: int) -> np.ndarray:
    palette = {
        key: shift(hex_rgb(value), STYLE_GRADE_SHIFT["riverbank"])
        for key, value in RIVERBANK_RAMPS[variant].items()
    }
    source = sheet.tile(6, 0) if variant in (0, 2) else sheet.tile(6, 1)
    if variant == 3:
        source = source[:, ::-1].copy()
    img = recolor_ranked(source, [palette["D"], palette["B"]])
    ramp = {"D": palette["D"], "B": palette["B"], "L": palette["L"], "H": palette["H"]}
    stone = {
        "o": palette["o"],
        "H": palette["sH"],
        "L": palette["sL"],
        "B": palette["sB"],
        "S": palette["sS"],
    }
    if variant == 0:
        stamp_pattern(img, RIPPLE_SAND, 2, 8, ramp)
        stamp_pattern(
            img,
            ["HLL.L", "..L..", "L...D", ".DLL."],
            3,
            2,
            {"H": palette["H"], "L": palette["L"], "D": palette["D"]},
        )
        paint(img, 12, 6, palette["L"])
        paint(img, 13, 6, palette["L"])
    elif variant == 1:
        stamp_pattern(img, STONE_TINY, 2, 4, stone)
        stamp_pattern(img, STONE_TINY, 10, 9, stone)
        stamp_pattern(
            img,
            ["L.LL...L", "...L.H..", "H.....L."],
            3,
            11,
            {"H": palette["H"], "L": palette["L"]},
        )
        paint(img, 11, 3, palette["L"])
        paint(img, 12, 3, palette["L"])
    elif variant == 2:
        stamp_pattern(img, STONE_SMALL, 3, 8, stone)
        stamp_pattern(img, STONE_TINY, 10, 2, stone)
        stamp_pattern(img, RIPPLE_SAND_SMALL, 1, 2, ramp)
        stamp_pattern(
            img,
            ["..LL..", ".L..H."],
            9,
            11,
            {"H": palette["H"], "L": palette["L"]},
        )
    else:
        stamp_pattern(img, RIPPLE_SAND, 2, 4, ramp)
        stamp_pattern(img, STONE_TINY, 3, 11, stone)
        stamp_pattern(img, STONE_TINY, 10, 11, stone)
        stamp_pattern(
            img,
            ["HLLL..", "..LLL.", "...LL."],
            1,
            10,
            {"H": palette["H"], "L": palette["L"]},
        )
        paint(img, 12, 3, palette["H"])
    img[..., 3] = 255
    return img


# --------------------------------------------------------------------------- structures


#: Kenney's grey stone ramp (134 outline .. 227 highlight) regraded to slate.
WALL_GREYS: dict[int, Colour] = {
    134: hex_rgb("#2c3434"),
    169: hex_rgb("#3e4947"),
    184: hex_rgb("#4e5956"),
    194: hex_rgb("#5d6964"),
    204: hex_rgb("#6f7a74"),
    219: hex_rgb("#858f88"),
    227: hex_rgb("#949b92"),
    255: hex_rgb("#a5a99c"),
}
#: Floor slabs sit a step darker than wall faces so they stay walkable-looking.
FLOOR_GREYS: dict[int, Colour] = {
    134: hex_rgb("#283130"),
    169: hex_rgb("#3a4643"),
    184: hex_rgb("#48554f"),
    194: hex_rgb("#56635d"),
    204: hex_rgb("#68756e"),
    219: hex_rgb("#7c8980"),
    227: hex_rgb("#8a958b"),
    255: hex_rgb("#9ca498"),
}

STRUCTURE_OUTLINE = hex_rgb("#262e2e")
STRUCTURE_SHADE = hex_rgb("#3b4644")
STRUCTURE_HIGHLIGHT = hex_rgb("#97a096")
STRUCTURE_LIGHT = hex_rgb("#7e8a82")
MOSS_DARK = hex_rgb("#3e5745")
MOSS_MID = hex_rgb("#52705a")
MOSS_LIGHT = hex_rgb("#668569")
CRACK_DARK = hex_rgb("#343f3e")
CRACK_LIGHT = hex_rgb("#4a5653")

# Geometry masks -------------------------------------------------------------

def rounded_block_mask() -> np.ndarray:
    """16x16 block silhouette with clipped corners (at least 1px transparent)."""
    mask = np.ones((TILE, TILE), dtype=bool)
    for x, y in ((0, 0), (1, 0), (0, 1), (15, 0), (14, 0), (15, 1),
                 (0, 15), (1, 15), (0, 14), (15, 15), (14, 15), (15, 14)):
        mask[y, x] = False
    return mask


def chipped_block_mask() -> np.ndarray:
    """Wall silhouette with a stepped chunk broken out of its top-right corner."""
    mask = rounded_block_mask()
    for x, y in ((12, 0), (13, 0), (12, 1), (13, 1), (14, 1),
                 (13, 2), (14, 2), (15, 2), (14, 3), (15, 3)):
        mask[y, x] = False
    return mask


def mask_boundary(mask: np.ndarray) -> np.ndarray:
    """True for mask pixels with at least one non-mask 4-neighbour (or canvas edge)."""
    out = np.zeros_like(mask)
    for y in range(TILE):
        for x in range(TILE):
            if not mask[y, x]:
                continue
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if nx < 0 or ny < 0 or nx >= TILE or ny >= TILE or not mask[ny, nx]:
                    out[y, x] = True
                    break
    return out


def has_neighbour(mask: np.ndarray, x: int, y: int, *, outside_is_mask: bool = False) -> bool:
    if x < 0 or y < 0 or x >= TILE or y >= TILE:
        return outside_is_mask
    return bool(mask[y, x])


def fill_block_body(
    texture_tile: np.ndarray,
    mask: np.ndarray,
    greys: dict[int, Colour],
) -> np.ndarray:
    """Fill a wall/floor silhouette with a regraded Kenney slab and an inner frame."""
    texture = recolor_greys(texture_tile, greys)
    out = np.zeros((TILE, TILE, 4), dtype=np.uint8)
    border = mask_boundary(mask)
    for y in range(TILE):
        for x in range(TILE):
            if not mask[y, x]:
                continue
            if border[y, x]:
                # Light from the upper left: top/left edges lighter than bottom/right.
                from_top = not has_neighbour(mask, x, y - 1)
                from_left = not has_neighbour(mask, x - 1, y)
                if from_top or from_left:
                    out[y, x] = (*hex_rgb("#46524f"), 255)
                else:
                    out[y, x] = (*STRUCTURE_OUTLINE, 255)
                continue
            out[y, x] = texture[y, x]
            if not has_neighbour(mask, x, y - 1) or border[y - 1, x]:
                # Inner top frame: a lit rim just below the outline.
                out[y, x] = (*hex_rgb("#8b958d"), 255)
            elif not has_neighbour(mask, x - 1, y) or border[y, x - 1]:
                out[y, x] = (*hex_rgb("#79857e"), 255)
            elif not has_neighbour(mask, x, y + 1) or border[y + 1, x]:
                out[y, x] = (*hex_rgb("#46514f"), 255)
            elif not has_neighbour(mask, x + 1, y) or border[y, x + 1]:
                out[y, x] = (*hex_rgb("#3d4947"), 255)
    return out


def crack_pixels(sheet: Sheet, col: int, row: int) -> list[tuple[int, int, int]]:
    """Dark pixels of a Kenney cracked-slab tile (as offsets from the tile)."""
    source = sheet.tile(col, row)
    pixels: list[tuple[int, int, int]] = []
    for y in range(TILE):
        for x in range(TILE):
            r, g, b, a = (int(v) for v in source[y, x])
            if a == 0:
                continue
            lum = (299 * r + 587 * g + 114 * b) / 1000
            if lum < 200:  # 134/169/184 crack strokes, not the 204+ slab face
                pixels.append((x, y, int(lum)))
    return pixels


def overlay_cracks(
    canvas: np.ndarray,
    sheet: Sheet,
    col: int,
    row: int,
    limit: tuple[int, int, int, int],
) -> None:
    """Composite a Kenney crack map into the interior of a block."""
    left, top, right, bottom = limit
    for x, y, lum in crack_pixels(sheet, col, row):
        if not (left <= x < right and top <= y < bottom):
            continue
        if canvas[y, x, 3] == 0:
            continue
        canvas[y, x, :3] = CRACK_DARK if lum < 150 else CRACK_LIGHT


def overlay_pattern(
    canvas: np.ndarray,
    pattern: list[str],
    x: int,
    y: int,
    colours: dict[str, Colour],
) -> None:
    for j, row in enumerate(pattern):
        for i, char in enumerate(row):
            tx, ty = x + i, y + j
            if char in colours and 0 <= tx < TILE and 0 <= ty < TILE:
                canvas[ty, tx, :3] = colours[char]


MOSS_CLUSTER = [
    ".mM...",
    "mMMl..",
    ".mMl..",
    "..m...",
]
MOSS_CLUSTER_SMALL = [
    ".mM.",
    "mMl.",
    ".m..",
]


def moss_colours() -> dict[str, Colour]:
    return {"m": MOSS_DARK, "M": MOSS_MID, "l": MOSS_LIGHT}


def build_wall(sheet: Sheet, variant: int) -> np.ndarray:
    if variant == 0:
        texture = sheet.tile(6, 2)
        mask = rounded_block_mask()
    elif variant == 1:
        texture = sheet.tile(6, 3)
        mask = rounded_block_mask()
    else:
        texture = sheet.tile(6, 2)[:, ::-1].copy()
        mask = chipped_block_mask()
    art = fill_block_body(texture, mask, WALL_GREYS)
    interior = (2, 2, 14, 14)
    if variant == 0:
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 2, 11, moss_colours())
    elif variant == 1:
        overlay_cracks(art, sheet, 24, 19, interior)
        overlay_pattern(art, MOSS_CLUSTER, 1, 10, moss_colours())
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 10, 12, moss_colours())
    else:
        overlay_cracks(art, sheet, 25, 19, (3, 3, 12, 13))
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 2, 12, moss_colours())
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 8, 11, moss_colours())
    return art


def build_pillar(sheet: Sheet, variant: int) -> np.ndarray:
    cap = sheet.tile(20, 20)        # capital top + lip
    shaft = sheet.tile(21, 20) if variant == 1 else sheet.tile(20, 19)
    base = sheet.tile(21, 20)
    art = np.zeros((TILE, TILE, 4), dtype=np.uint8)
    art[0:9] = cap[0:9]             # cap and its lit lip
    art[9, 2:14] = cap[10, 2:14]
    art[10, 2:14] = cap[11, 2:14]
    art[11, 2:14] = shaft[0, 2:14]
    art[12:16] = base[12:16]
    art = recolor_greys(art, WALL_GREYS)
    # Round off all four corners: cut (0,0)/(1,0)/(0,1) and mirrors.
    for x, y in ((0, 0), (1, 0), (0, 1), (15, 0), (14, 0), (15, 1),
                 (0, 15), (1, 15), (0, 14), (15, 15), (14, 15), (15, 14)):
        art[y, x] = 0
    # Any opaque pixel touching transparency gets the dark Kenney outline.
    opaque = art[..., 3] > 0
    boundary = mask_boundary(opaque)
    for y in range(TILE):
        for x in range(TILE):
            if boundary[y, x]:
                art[y, x, :3] = STRUCTURE_OUTLINE
    if variant == 1:
        # Weathered twin: cracked shaft, moss creeping up the plinth.
        overlay_pattern(art, MOSS_CLUSTER, 1, 11, moss_colours())
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 12, 12, moss_colours())
        for x, y in ((11, 3), (12, 3), (10, 4)):
            art[y, x, :3] = MOSS_DARK
        art[4, 11, :3] = MOSS_MID
    else:
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 2, 12, moss_colours())
    return art


def build_floor(sheet: Sheet, variant: int) -> np.ndarray:
    sources = ((24, 18), (24, 19), (25, 19), (26, 19))
    mask = rounded_block_mask()
    art = fill_block_body(sheet.tile(*sources[variant]), mask, FLOOR_GREYS)
    if variant == 2:
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 2, 11, moss_colours())
    elif variant == 3:
        overlay_pattern(art, MOSS_CLUSTER_SMALL, 11, 2, moss_colours())
    return art


def chip_piece(sheet: Sheet, col: int, row: int, greys: dict[int, Colour]) -> np.ndarray:
    return bbox_crop(recolor_greys(sheet.tile(col, row), greys))


def build_rubble(sheet: Sheet, variant: int) -> np.ndarray:
    art = np.zeros((TILE, TILE, 4), dtype=np.uint8)
    stone = stone_colours(
        {
            "o": STRUCTURE_OUTLINE,
            "H": hex_rgb("#9aa298"),
            "L": hex_rgb("#858f87"),
            "B": hex_rgb("#6f7a74"),
            "S": hex_rgb("#55615c"),
            "D": hex_rgb("#434f4b"),
        }
    )
    if variant == 0:
        stamp_pattern(art, STONE_SMALL, 2, 3, stone)
        stamp_pattern(art, STONE_TINY, 9, 6, stone)
        stamp_pattern(art, STONE_SMALL, 7, 10, stone)
        paint(art, 12, 4, stone["B"])
        paint(art, 13, 4, stone["S"])
    elif variant == 1:
        stamp(art, chip_piece(sheet, 22, 19, WALL_GREYS), 2, 2)
        stamp_pattern(art, STONE_SMALL, 10, 8, stone)
        stamp_pattern(art, STONE_TINY, 10, 3, stone)
        paint(art, 4, 13, stone["B"])
        paint(art, 5, 13, stone["S"])
    elif variant == 2:
        stamp_pattern(art, STONE_MEDIUM, 2, 7, stone)
        stamp(art, chip_piece(sheet, 22, 20, WALL_GREYS), 8, 2)
        stamp_pattern(art, STONE_TINY, 12, 12, stone)
        overlay_pattern(art, [".mM.", "mMl."], 4, 8, moss_colours())
    else:
        stamp_pattern(art, STONE_SMALL, 1, 2, stone)
        stamp_pattern(art, STONE_MEDIUM, 5, 5, stone)
        stamp_pattern(art, STONE_TINY, 11, 11, stone)
        paint(art, 12, 3, stone["B"])
        paint(art, 13, 3, stone["S"])
        overlay_pattern(art, [".mM.", "mMl."], 7, 6, moss_colours())
    return art


def build_structure(sheet: Sheet, kind: str, variant: int) -> np.ndarray:
    if kind == "wall":
        art = build_wall(sheet, variant)
    elif kind == "pillar":
        art = build_pillar(sheet, variant)
    elif kind == "floor":
        art = build_floor(sheet, variant)
    elif kind == "rubble":
        art = build_rubble(sheet, variant)
    else:
        raise KeyError(kind)
    # Every structure sprite has at least one transparent corner.
    for x, y in ((0, 0), (15, 0), (0, 15), (15, 15)):
        if art[y, x, 3] != 0:
            raise AssertionError(f"{kind}_{variant} has an opaque corner at {(x, y)}")
    return art


# --------------------------------------------------------------------------- output


def _wrap_3x3(image: Image.Image) -> Image.Image:
    pixels = np.asarray(image.convert("RGBA"))
    return Image.fromarray(np.tile(pixels, (3, 3, 1)), "RGBA")


def _crop_center(image: Image.Image, size: int) -> Image.Image:
    left = (image.width - size) // 2
    top = (image.height - size) // 2
    return image.crop((left, top, left + size, top + size))


def soften(tile: np.ndarray, *, terrain: bool, size: int = FINAL_SIZE) -> Image.Image:
    """Return the rounded, anti-aliased version of one 16x16 authoring tile.

    The tile is nearest-upscaled 30x to 480 px, blurred by a fraction of a
    source pixel to round hard pixel corners, lightly unsharp-masked to keep
    local contrast, then downsampled with Lanczos to the shipped size.
    Terrain is filtered over a wrapped 3x3 tiling so the tile border stays
    seamless.  Structures are filtered premultiplied (``RGBa``) so transparent
    corners never pick up dark halos.
    """
    source = Image.fromarray(tile, "RGBA")
    if source.size != (TILE, TILE):
        raise ValueError(f"expected 16x16 art, got {source.size}")
    settings = TERRAIN_SOFTEN if terrain else STRUCTURE_SOFTEN
    radius = float(settings["radius"])
    work = source if terrain else source.convert("RGBa")
    if terrain:
        work = _wrap_3x3(work)
    work = work.resize(
        (work.width * SUPERSAMPLE, work.height * SUPERSAMPLE),
        Image.Resampling.NEAREST,
    )
    work = work.filter(ImageFilter.GaussianBlur(radius * SUPERSAMPLE))
    work = work.filter(
        ImageFilter.UnsharpMask(
            radius=radius * SUPERSAMPLE * float(settings["unsharp_factor"]),
            percent=int(settings["unsharp"]),
            threshold=0,
        )
    )
    if terrain:
        work = _crop_center(work, TILE * SUPERSAMPLE)
    final = work.resize((size, size), Image.Resampling.LANCZOS)
    return final.convert("RGBA")


def save_art(tile: np.ndarray, path: Path, *, terrain: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    soften(tile, terrain=terrain).save(path, "PNG")


STYLES = ("grass", "river", "wetland", "stream", "great_river", "ocean", "tundra", "snow", "riverbank")
STRUCTURE_KINDS = (("wall", 3), ("pillar", 2), ("floor", 4), ("rubble", 4))


def terrain_art(sheet: Sheet, style: str, variant: int) -> np.ndarray:
    if style == "grass":
        return build_grass(sheet, variant)
    if style in WATER_PALETTES:
        return build_water(sheet, style, variant)
    if style == "wetland":
        return build_wetland(sheet, variant)
    if style == "tundra":
        return build_tundra(sheet, variant)
    if style == "snow":
        return build_snow(sheet, variant)
    if style == "riverbank":
        return build_riverbank(sheet, variant)
    raise KeyError(style)


def self_check(out: Path) -> None:
    expected = [f"terrain/{style}_{v}.png" for style in STYLES for v in range(4)]
    expected += [
        f"structures/{kind}_{v}.png"
        for kind, count in STRUCTURE_KINDS
        for v in range(count)
    ]
    assert len(expected) == 49
    for relative in expected:
        image = Image.open(out / relative)
        assert image.mode == "RGBA", relative
        assert image.size == (FINAL_SIZE, FINAL_SIZE), (relative, image.size)
        data = np.asarray(image)
        if relative.startswith("terrain/"):
            assert (data[..., 3] == 255).all(), f"{relative} has transparent terrain pixels"
        else:
            assert data[0, 0, 3] < 255, f"{relative} has an opaque corner"
            alpha = data[..., 3]
            assert ((alpha > 0) & (alpha < 255)).any(), (
                f"{relative} has hard binary edges instead of anti-aliased ones"
            )
    # Every terrain variant must be visually distinct from its siblings.
    for style in STYLES:
        seen = {
            (out / f"terrain/{style}_{v}.png").read_bytes() for v in range(4)
        }
        assert len(seen) == 4, f"{style} variants are not unique"
    for kind, count in STRUCTURE_KINDS:
        seen = {
            (out / f"structures/{kind}_{v}.png").read_bytes() for v in range(count)
        }
        assert len(seen) == count, f"{kind} variants are not unique"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheet", type=Path, default=DEFAULT_SHEET)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--only-terrain", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    sheet = load_sheet(args.sheet)
    out = args.out_dir
    for style in STYLES:
        for variant in range(4):
            save_art(
                terrain_art(sheet, style, variant),
                out / "terrain" / f"{style}_{variant}.png",
                terrain=True,
            )
    if not args.only_terrain:
        for kind, count in STRUCTURE_KINDS:
            for variant in range(count):
                save_art(
                    build_structure(sheet, kind, variant),
                    out / "structures" / f"{kind}_{variant}.png",
                    terrain=False,
                )
        self_check(out)
    print(f"wrote 49 sprites to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
