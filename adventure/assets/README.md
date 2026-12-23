# Static sprite assets

These 49 PNGs are **temporary placeholders** for static terrain tiles and
structure blocks. The original 37 were exported at 128×128 px from the
procedural Qt painters that the image pipeline replaced (the painters exist in
the parent commit `9a8e5db`); the tundra/snow/riverbank tiles are simple
generated placeholders from their terrain modules. They are not final art and
should not be treated as an art direction choice.

## Inventory

| Folder | File pattern | Variants | Count |
| --- | --- | --- | --- |
| `terrain/` | `<style>_<variant>.png` | `grass`, `river`, `wetland`, `stream`, `great_river`, `ocean`, `tundra`, `snow`, `riverbank` × variants `0`–`3` | 36 |
| `structures/` | `<kind>_<variant>.png` | `wall` 0–2, `pillar` 0–1, `floor` 0–3, `rubble` 0–3 | 13 |

Variant numbers are zero-based and mirror the terrain appearance palette
indexes and the structure palette counts in code. The exact style names come
from `terrain/display/appearance.py`; the structure kinds and counts come from
`structures/palette.py`.

## Image rules

- Square PNG with an alpha channel (RGBA), at least 16 px on each edge.
  Placeholders are 128×128 px. Future art may be 64, 128, 256 px, and so on —
  no source dimension is hard-coded beyond being square and large enough.
- Source art is pre-scaled **once** by the loader to the target cell pixel size:
  `30 px × ceil(devicePixelRatio)` (30 px at DPR 1, 60 px at DPR 2). The
  renderer keeps those pixmaps and never reads files during paint events.
- The current placeholder sampling mode is `smooth` (bilinear). If the chosen
  art has hard pixel edges, switch `DEFAULT_SAMPLING = "nearest"` in
  `adventure/sprites.py` (or pass `sampling="nearest"` to the loader) to use
  nearest-neighbour scaling.
- Every required file is validated when the canvas loads. A missing,
  unreadable, non-PNG, non-square, undersized or alpha-less image raises
  `SpriteAssetError`; there is no procedural fallback.

## Replacing the placeholders

The file names and folders are the contract. When final art is chosen, drop in
new square RGBA PNGs with the same names (optionally selecting the sampling
mode) — no rendering code needs to change. Keep this README accurate about the
current art if it is no longer a placeholder.

The assets ship inside the `adventure` package. `sprites.py` resolves them with
`importlib.resources.files("adventure") / "assets"`; `pyproject.toml` package
data includes them in wheels, `MANIFEST.in` in source distributions, and
`packaging/adventure.spec` places them at `adventure/assets` for PyInstaller
onedir builds.
