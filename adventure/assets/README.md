# Static terrain and structure sprites

These 49 PNGs are the final static art for Windless Land's terrain tiles and
ruined foundation blocks. They are derived from **Kenney's Roguelike/RPG pack**
by Kenney Vleugels, with help by Lynn Evers, released under **CC0 1.0**
(<https://creativecommons.org/publicdomain/zero/1.0/>). The original download is
from <https://kenney.nl/assets/roguelike-rpg-pack>; the official license text
ships beside this file as [`Kenney-License.txt`](Kenney-License.txt).

The pack's bright palette was **modified** for this project: individual tiles
and small motifs were cropped from Kenney's 16×16 sheet, regraded into
Windless Land's darker moss/teal, muted tundra and cool blue-grey snow palette,
and composited with a few matching hand-drawn pixel details (ripples, pebbles,
tufts, drifts, cracks, moss). Kenney's rounded shapes, shadows and tiny
highlights are kept; the sprites are not raw pack tiles. The full Kenney sheet
and all unrelated pack assets are **not** shipped in this repository. The
16×16 authoring art is then supersampled and softened into rounded,
anti-aliased 60×60 sprites (see *Softening pass* below); this revision keeps
the same motifs, palettes, daylight brightness and gameplay semantics.

## Inventory

| Folder | File pattern | Variants | Count |
| --- | --- | --- | --- |
| `terrain/` | `<style>_<variant>.png` | `grass`, `river`, `wetland`, `stream`, `great_river`, `ocean`, `tundra`, `snow`, `riverbank` × variants `0`–`3` | 36 |
| `structures/` | `<kind>_<variant>.png` | `wall` 0–2, `pillar` 0–1, `floor` 0–3, `rubble` 0–3 | 13 |

Variant numbers are zero-based and mirror the terrain appearance palette
indexes and the structure palette counts in code. Style names come from
`terrain/display/appearance.py`; structure kinds and counts come from
`structures/palette.py`.

Gameplay semantics are unchanged:

- `grass_2` is the **flower-bearing** grass variant (`FLOWER_VARIANT = 2`); it
  uses Kenney's four-petal flower motif on a leaf mound. `grass_1` is plain
  non-flower grass (the picked/plain state). `grass_0` is soft grass with one
  small clover sprig; `grass_3` is a clover patch.
- Snow is deliberately cool pale blue-grey rather than bright white; tundra is
  grey-green, wetland olive/teal, and riverbank warm grey-brown.
- `floor` and `rubble` are walkable; `wall` and `pillar` are blocking. Wall
  sprites are chunky framed stone blocks (variants: intact, cracked and mossy,
  chipped). `pillar` is a Kenney stone capital + shaft + plinth composition,
  narrower than a wall and therefore visibly a column. `floor` is a dark
  rounded slab with cracks; `rubble` is scattered broken stone.

## Image rules and sampling

- Every file is a 60×60 RGBA PNG rendered from a 16×16 authoring grid by the
  softening pass below (not hard nearest-neighbour pixels).
- The loader pre-scales each source image **once** to
  `30 px × ceil(devicePixelRatio)` (30 px at DPR 1, 60 px at DPR 2) and caches
  the scaled pixmaps; paint events never read files. `sprites.DEFAULT_SAMPLING`
  is `"smooth"` (`Qt.TransformationMode.SmoothTransformation`), which keeps the
  anti-aliased edges clean at both target sizes. `"nearest"` remains available
  only as an explicit opt-in for tests or other art.
- Terrain tiles are fully opaque so the grid has no gaps. Structure blocks keep
  transparent corners/edges (with anti-aliased partial alpha) and are drawn
  over the terrain cell.
- Every required file is validated when the canvas loads. A missing,
  unreadable, non-PNG, non-square, undersized or alpha-less image raises
  `SpriteAssetError`; there is no procedural fallback.

## Softening pass

The first C1 cut nearest-scaled the 16×16 grid and read as blocky pixel art, so
the shipped pass keeps every tile, ramp and motif but renders it rounder:

1. The 16×16 authoring tile is nearest-upscaled 30× to 480×480 (`SUPERSAMPLE`).
2. Terrain is filtered over a wrapped 3×3 tiling so the 16 px border stays
   seamlessly tileable; structures are filtered premultiplied (`RGBa`) with no
   wrap so transparent corners and edges stay clean.
3. Gaussian blur rounds the hard corners (terrain radius 0.40 source px,
   structures 0.30), then a light UnsharpMask restores local contrast
   (terrain 70%, structures 100%, radius 1.5× the blur radius).
4. Lanczos downsamples the result to the shipped 60×60 RGBA PNG. Terrain alpha
   stays fully opaque; structure edges gain partial alpha.
5. `sprites.DEFAULT_SAMPLING = "smooth"` is used by the loader, so the 60→30
   (DPR 1) and 60→60 (DPR 2) draws stay clean. Tunables are
   `SUPERSAMPLE`, `TERRAIN_SOFTEN` and `STRUCTURE_SOFTEN` in the generator.

Softening does not change the calibrated mean colours: for all nine terrain
styles the mean daylight luminance before and after the pass differs by less
than 0.6 (see *Daylight calibration*).

## Source tile map (Kenney sheet `col,row`)

Each tile is 16×16 px at sheet offset `(col × 17, row × 17)`. "Hand-drawn"
means a small original detail stamped in the same 16 px pixel grid as the
Kenney-derived base; it is always layered over Kenney art.

| Output | Kenney source | Added detail / grade |
| --- | --- | --- |
| `grass_0`–`grass_3` | grass fill `(3,16)`; flower motif `(31,9)` (one blossom + tiny star bud in `grass_2`); single lily pad `(28,11)` recoloured as a clover patch in `grass_3` | dark moss ramp; `grass_1` flattens highlights; `grass_0` gets a tiny clover sprig |
| `stream_0`, `river_0`, `great_river_0`, `ocean_0` | water `(0,0)` | per-style teal→deep-blue ramp, calm |
| `stream_1`, `river_1`, `great_river_1`, `ocean_1` | water `(1,0)` | hand-drawn ripple dash |
| `stream_2`, `river_2`, `great_river_2`, `ocean_2` | textured water `(11,8)` | two glint pixels |
| `stream_3`, `river_3`, `great_river_3`, `ocean_3` | water `(3,1)` | hand-drawn ripple arc + short ripple |
| `wetland_0` | marsh fill `(11,11)` | teal glints and short ripple |
| `wetland_1` | marsh fill `(11,11)` + lily-pad pair `(28,10)` | one glint |
| `wetland_2` | marsh fill `(11,11)` + single lily pad `(28,11)` | three glints |
| `wetland_3` | marsh fill `(11,11)` | hand-drawn reeds, ripple, glint |
| `tundra_0`–`tundra_3` | grass fill `(3,16)` regraded grey-sage | `0` frost flecks; `1` dry tufts; `2` rounded pebbles; `3` frost patch + tuft |
| `snow_0`–`snow_3` | grass fill `(3,16)` regraded cool blue-grey | `0` specks; `1` drift ridge; `2` ice sparkles; `3` two shallow snow prints |
| `riverbank_0` | dirt `(6,0)` | sand ramp; ripples and light grains |
| `riverbank_1` | dirt `(6,1)` | pale-grey gravel ramp; two tiny pebbles and grains |
| `riverbank_2` | dirt `(6,0)` | umber ramp; ripple, small stone and tiny pebble |
| `riverbank_3` | dirt `(6,1)` mirrored | dark grey-brown ramp; ripple, two tiny pebbles and grains |
| `wall_0` | grey bricks `(6,2)` | slate regrade, rounded block frame, inner highlight/shadow, moss |
| `wall_1` | grey bricks `(6,3)` + cracks `(24,19)` | slate regrade, crack overlay, moss |
| `wall_2` | bricks `(6,2)` mirrored + cracks `(25,19)` | chipped top-right silhouette, crack, moss |
| `pillar_0` | capital `(20,20)` rows 0–8 + shaft `(20,19)` + plinth from `(21,20)` rows 12–15 | slate regrade, rounded top, unified outline, small moss |
| `pillar_1` | capital `(20,20)` rows 0–8 + cracked shaft `(21,20)` + plinth `(21,20)` | moss on cap/plinth |
| `floor_0`–`floor_3` | stone slabs `(24,18)`, `(24,19)`, `(25,19)`, `(26,19)` | darker floor ramp, rounded frame, cracks kept, moss on 2/3 |
| `rubble_0` | — | three hand-drawn rounded stones + specks |
| `rubble_1` | broken chip `(22,19)` | two hand-drawn stones + speck |
| `rubble_2` | broken chip `(22,20)` | hand-drawn medium/tiny stones + moss |
| `rubble_3` | — | two hand-drawn stones + tiny stone + moss |

The sheet's stone pieces were used as a **stone kit**, not a ready-made ruined
foundation: the block frames, brick fills, cracks, pillar composition and
rubble arrangements are assembled by the generator.

**Daylight calibration.** `STYLE_GRADE_SHIFT` in the generator applies one
uniform RGB offset per terrain style so the mean luminance of its four variants
stays on the previous art's *daylight* level (measured from the old placeholder
PNGs / `TerrainAppearance` palettes): snow ≈ 213, stream ≈ 100, river ≈ 86,
wetland ≈ 90, grass ≈ 84, great_river ≈ 78, ocean ≈ 64, tundra ≈ 114,
riverbank ≈ 125. The dark night look is produced only by the existing solar
tint layer over these base tiles; do not regrade the sprites from a night
screenshot. The four variants are also bumped +2 RGB per index (as before).
After the softening pass these means are unchanged to within 0.6 luminance.

## Rebuilding the art

The images are reproducible with
[`scripts/build-kenney-art.py`](../scripts/build-kenney-art.py). It is not run
by the game at runtime. After downloading the official CC0 pack and extracting
it, run from the repository root:

```powershell
python scripts/build-kenney-art.py --sheet path\to\extracted\Spritesheet\roguelikeSheet_transparent.png
```

The script checks for the 968×526 RGBA sheet, crops only the tiles/motifs in
the table above, applies the fixed palettes, writes `terrain/` and
`structures/`, and self-checks size, opaque terrain, anti-aliased structure
alpha and variant uniqueness. Without the external sheet it stops with the
download URL; no original sheet is committed. Changing the palette ramps or
soften settings in the script regenerates the same 49 clean names.

## Packaging

The assets ship inside the `adventure` package. `sprites.py` resolves them with
`importlib.resources.files("adventure") / "assets"`; `pyproject.toml` package
data includes the PNGs, `MANIFEST.in` includes the PNG and Markdown files, and
`packaging/adventure.spec` places the folder at `adventure/assets` for
PyInstaller onedir builds. The license text lives at
`adventure/assets/Kenney-License.txt`.
