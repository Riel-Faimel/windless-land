import fnmatch
import os
import shutil
import tempfile
import unittest
import uuid
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Image loading and scaling work headless without a QApplication; only the
# pixmap/canvas tests below create one.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from adventure import sprites
from adventure.sprites import (
    DEFAULT_SAMPLING,
    MIN_SOURCE_PIXELS,
    SAMPLING_MODES,
    STRUCTURE_SPRITE_VARIANTS,
    TERRAIN_SPRITE_VARIANTS,
    SpriteAssetError,
    SpriteBank,
    assets_dir,
    clear_sprite_cache,
    get_sprite_bank,
    load_structure_pixmaps,
    load_terrain_pixmaps,
    required_asset_names,
    validate_assets,
)
from adventure.structures.palette import (
    FLOOR_KIND,
    FLOOR_VARIANTS,
    PILLAR_KIND,
    PILLAR_VARIANTS,
    RUBBLE_KIND,
    RUBBLE_VARIANTS,
    WALL_KIND,
    WALL_VARIANTS,
)
from adventure.terrain import VARIANTS_PER_TERRAIN, get_generator_appearance
from adventure.ui import CELL_SIZE, GameCanvas


REPO_ROOT = Path(sprites.__file__).resolve().parents[1]
_SCRATCH_ROOT = REPO_ROOT / ".cache"


def _scratch_directory() -> Path:
    """Prefer the repo-local ignored cache, which also works when TEMP is locked.

    ``Path.mkdir`` is deliberate: ``tempfile.mkdtemp`` creates restricted
    permissions that some confined runners cannot later write into.
    """
    for root in (_SCRATCH_ROOT, Path(tempfile.gettempdir())):
        try:
            root.mkdir(parents=True, exist_ok=True)
            directory = root / f"sprite-assets-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            directory.mkdir()
            return directory
        except OSError:
            continue
    raise RuntimeError("could not create a scratch directory for sprite asset tests")


def _pixels(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return bytes(converted.constBits())


def _rgba_image(width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(60, 120, 80, 200))
    return image


class AssetInventoryTests(unittest.TestCase):
    def test_exact_required_pngs_are_checked_in(self) -> None:
        names = required_asset_names()
        self.assertEqual(len(names), 49)
        self.assertEqual(len(set(names)), 49)
        on_disk = {
            path.relative_to(assets_dir()).as_posix()
            for path in assets_dir().rglob("*.png")
        }
        self.assertEqual(on_disk, set(names))
        for relative in names:
            self.assertTrue((assets_dir() / relative).is_file(), relative)

    def test_inventory_matches_terrain_and_structure_metadata(self) -> None:
        appearances = get_generator_appearance("terrain-v2")
        self.assertEqual(
            dict(TERRAIN_SPRITE_VARIANTS),
            {appearance.style: len(appearance.palette) for appearance in appearances.values()},
        )
        self.assertEqual(
            set(TERRAIN_SPRITE_VARIANTS),
            {
                "grass",
                "river",
                "wetland",
                "stream",
                "great_river",
                "ocean",
                "tundra",
                "snow",
                "riverbank",
            },
        )
        self.assertEqual(
            dict(STRUCTURE_SPRITE_VARIANTS),
            {
                WALL_KIND: WALL_VARIANTS,
                PILLAR_KIND: PILLAR_VARIANTS,
                FLOOR_KIND: FLOOR_VARIANTS,
                RUBBLE_KIND: RUBBLE_VARIANTS,
            },
        )
        self.assertEqual(
            dict(STRUCTURE_SPRITE_VARIANTS),
            {"wall": 3, "pillar": 2, "floor": 4, "rubble": 4},
        )
        self.assertEqual(sum(TERRAIN_SPRITE_VARIANTS.values()), 36)
        self.assertEqual(sum(STRUCTURE_SPRITE_VARIANTS.values()), 13)

    def test_assets_dir_resolves_inside_the_adventure_package(self) -> None:
        directory = assets_dir()
        self.assertTrue(directory.is_dir())
        self.assertEqual(
            directory.resolve(),
            (Path(sprites.__file__).resolve().parent / "assets").resolve(),
        )
        self.assertEqual(
            directory.resolve(),
            Path(resources.files("adventure").joinpath("assets")).resolve(),
        )

    def test_validate_assets_accepts_the_shipped_inventory(self) -> None:
        validate_assets()  # never raises for the checked-in set

    def test_every_shipped_png_is_square_loadable_rgba(self) -> None:
        for relative in required_asset_names():
            with self.subTest(relative=relative):
                path = assets_dir() / relative
                self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                image = QImage(str(path))
                self.assertFalse(image.isNull())
                self.assertEqual(image.width(), image.height())
                self.assertGreaterEqual(image.width(), MIN_SOURCE_PIXELS)
                self.assertTrue(image.hasAlphaChannel())
                if relative.startswith("structures/"):
                    # Block art has transparent corners, not an opaque backdrop.
                    self.assertLess(image.pixelColor(0, 0).alpha(), 255)


class SpriteBankTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_sprite_cache()

    def test_every_sprite_round_trips_to_the_scaled_cell_size(self) -> None:
        for cell_pixels in (CELL_SIZE, 64):
            bank = SpriteBank(cell_pixels)
            for style, variants in TERRAIN_SPRITE_VARIANTS.items():
                for variant in range(variants):
                    with self.subTest(cell=cell_pixels, style=style, variant=variant):
                        image = bank.terrain_image(style, variant)
                        self.assertFalse(image.isNull())
                        self.assertEqual(image.size(), QSize(cell_pixels, cell_pixels))
                        self.assertEqual(
                            image.format(), QImage.Format.Format_ARGB32_Premultiplied
                        )
                        self.assertTrue(image.hasAlphaChannel())
            for kind, variants in STRUCTURE_SPRITE_VARIANTS.items():
                for variant in range(variants):
                    with self.subTest(cell=cell_pixels, kind=kind, variant=variant):
                        image = bank.structure_image(kind, variant)
                        self.assertFalse(image.isNull())
                        self.assertEqual(image.size(), QSize(cell_pixels, cell_pixels))
                        self.assertEqual(
                            image.format(), QImage.Format.Format_ARGB32_Premultiplied
                        )
                        self.assertTrue(image.hasAlphaChannel())

    def test_bank_cache_reuses_scaled_images_per_target_size(self) -> None:
        clear_sprite_cache()
        first = get_sprite_bank(cell_pixels=CELL_SIZE)
        second = get_sprite_bank(cell_pixels=CELL_SIZE)
        self.assertIs(first, second)
        self.assertIs(
            first.terrain_image("grass", 0), second.terrain_image("grass", 0)
        )
        self.assertIs(
            first.structure_image("wall", 0), second.structure_image("wall", 0)
        )
        larger = get_sprite_bank(cell_pixels=CELL_SIZE * 2)
        self.assertIsNot(larger, first)
        self.assertEqual(
            larger.terrain_image("grass", 0).size(),
            QSize(CELL_SIZE * 2, CELL_SIZE * 2),
        )
        self.assertEqual(first.sampling, "nearest")
        smooth = get_sprite_bank(cell_pixels=CELL_SIZE, sampling="smooth")
        self.assertIsNot(smooth, first)
        self.assertEqual(smooth.sampling, "smooth")
        self.assertIsNot(smooth, get_sprite_bank(cell_pixels=CELL_SIZE))
        clear_sprite_cache()
        self.assertIsNot(get_sprite_bank(cell_pixels=CELL_SIZE), first)

    def test_sampling_mode_is_applied_to_scaled_images(self) -> None:
        self.assertEqual(DEFAULT_SAMPLING, "nearest")
        self.assertEqual(set(SAMPLING_MODES), {"smooth", "nearest"})
        # The shipped 60px sprites are exact 2x2 blocks, so at the 30px target
        # smooth and nearest happen to agree.  Scale to a non-integer target to
        # prove the two transform modes are actually wired to the loader.
        smooth = SpriteBank(23, sampling="smooth")
        nearest = SpriteBank(23, sampling="nearest")
        differs = False
        for style, variants in TERRAIN_SPRITE_VARIANTS.items():
            for variant in range(variants):
                if _pixels(smooth.terrain_image(style, variant)) != _pixels(
                    nearest.terrain_image(style, variant)
                ):
                    differs = True
                    break
            if differs:
                break
        self.assertTrue(differs, "nearest and smooth sampling produced identical images")

    def test_invalid_scale_target_or_sampling_mode_is_rejected(self) -> None:
        for cell_pixels in (0, -1, True, "30", 30.0):
            with self.subTest(cell_pixels=cell_pixels):
                with self.assertRaises(ValueError):
                    SpriteBank(cell_pixels)
        with self.assertRaises(ValueError):
            SpriteBank(CELL_SIZE, sampling="bilinear")

    def test_unknown_style_kind_or_variant_has_no_sprite(self) -> None:
        bank = SpriteBank(CELL_SIZE)
        with self.assertRaises(SpriteAssetError) as caught:
            bank.terrain_image("lava", 0)
        self.assertIn("lava", str(caught.exception))
        with self.assertRaises(SpriteAssetError):
            bank.terrain_image("grass", 4)
        with self.assertRaises(SpriteAssetError):
            bank.structure_image("wall", WALL_VARIANTS)
        with self.assertRaises(SpriteAssetError):
            bank.structure_image("unknown", 0)


class SpriteValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = _scratch_directory()
        self.addCleanup(shutil.rmtree, scratch, ignore_errors=True)
        self.root = scratch / "assets"
        shutil.copytree(assets_dir(), self.root)

    def _save_image(self, relative: str, image: QImage) -> None:
        self.assertTrue(image.save(str(self.root / relative), "PNG"))

    def _assert_invalid(self, *fragments: str) -> SpriteAssetError:
        with self.assertRaises(SpriteAssetError) as caught:
            validate_assets(self.root)
        for fragment in fragments:
            self.assertIn(fragment, str(caught.exception))
        return caught.exception

    def test_copy_of_shipped_assets_is_valid(self) -> None:
        validate_assets(self.root)

    def test_missing_file_names_the_relative_path(self) -> None:
        (self.root / "terrain" / "grass_0.png").unlink()
        self._assert_invalid("missing sprite asset", "terrain/grass_0.png")

    def test_missing_structure_file_is_not_ignored(self) -> None:
        (self.root / "structures" / "pillar_1.png").unlink()
        self._assert_invalid("missing sprite asset", "structures/pillar_1.png")

    def test_missing_assets_directory_is_reported(self) -> None:
        with self.assertRaises(SpriteAssetError) as caught:
            validate_assets(self.root / "does-not-exist")
        self.assertIn("asset directory not found", str(caught.exception))

    def test_too_small_image_is_rejected(self) -> None:
        self._save_image(
            "structures/wall_0.png",
            _rgba_image(MIN_SOURCE_PIXELS - 1, MIN_SOURCE_PIXELS - 1),
        )
        self._assert_invalid("structures/wall_0.png", "too small")

    def test_non_square_image_is_rejected(self) -> None:
        self._save_image("terrain/grass_0.png", _rgba_image(32, 16))
        self._assert_invalid("terrain/grass_0.png", "must be square", "32x16")

    def test_non_png_file_is_rejected(self) -> None:
        (self.root / "terrain" / "grass_0.png").write_bytes(b"not a PNG file")
        self._assert_invalid("terrain/grass_0.png", "not a PNG file")

    def test_corrupt_png_is_rejected_as_unreadable(self) -> None:
        (self.root / "structures" / "rubble_3.png").write_bytes(
            b"\x89PNG\r\n\x1a\ncorrupt"
        )
        self._assert_invalid("structures/rubble_3.png", "unreadable sprite asset")

    def test_image_without_alpha_channel_is_rejected(self) -> None:
        opaque = QImage(32, 32, QImage.Format.Format_RGB32)
        opaque.fill(QColor(60, 120, 80))
        self._save_image("terrain/river_0.png", opaque)
        self._assert_invalid("terrain/river_0.png", "alpha channel")

    def test_bank_fails_fast_on_invalid_asset_without_fallback(self) -> None:
        (self.root / "terrain" / "ocean_2.png").unlink()
        with self.assertRaises(SpriteAssetError) as caught:
            SpriteBank(CELL_SIZE, root=self.root)
        self.assertIn("terrain/ocean_2.png", str(caught.exception))


class _StaticWorld:
    """Minimal world stand-in for constructing and grabbing a GameCanvas."""

    def __init__(self) -> None:
        self.generator = "terrain-v2"
        self.actor_id = "self"
        self.actors = (
            SimpleNamespace(
                actor_id="self", kind="human", name="self", x=0, y=0, steps=0
            ),
        )

    @property
    def self_actor(self):
        return self.actors[0]

    def tile_code(self, x: int, y: int) -> int:
        return 0

    def speech_for(self, actor_id: str) -> str | None:
        return None

    def refresh_view(self, cols: int, rows: int) -> int:
        return 0


class SpritePixmapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def tearDown(self) -> None:
        clear_sprite_cache()

    def test_terrain_pixmap_codes_map_to_the_right_style_and_variant(self) -> None:
        appearances = get_generator_appearance("terrain-v2")
        bank = get_sprite_bank(cell_pixels=CELL_SIZE)
        pixmaps = load_terrain_pixmaps(appearances, cell_pixels=CELL_SIZE)
        expected_codes = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in appearances.items()
            for variant in range(len(appearance.palette))
        }
        self.assertEqual(set(pixmaps), expected_codes)
        for terrain_id, appearance in appearances.items():
            for variant in range(len(appearance.palette)):
                with self.subTest(style=appearance.style, variant=variant):
                    code = terrain_id * VARIANTS_PER_TERRAIN + variant
                    pixmap = pixmaps[code]
                    self.assertFalse(pixmap.isNull())
                    self.assertEqual(pixmap.size(), QSize(CELL_SIZE, CELL_SIZE))
                    self.assertEqual(
                        _pixels(pixmap.toImage()),
                        _pixels(bank.terrain_image(appearance.style, variant)),
                    )

    def test_structure_pixmaps_cover_every_kind_and_variant(self) -> None:
        bank = get_sprite_bank(cell_pixels=CELL_SIZE)
        pixmaps = load_structure_pixmaps(cell_pixels=CELL_SIZE)
        expected = {
            (kind, variant)
            for kind, variants in STRUCTURE_SPRITE_VARIANTS.items()
            for variant in range(variants)
        }
        self.assertEqual(set(pixmaps), expected)
        self.assertEqual(len(pixmaps), 13)
        for kind, variant in sorted(pixmaps):
            with self.subTest(kind=kind, variant=variant):
                pixmap = pixmaps[kind, variant]
                self.assertFalse(pixmap.isNull())
                self.assertEqual(pixmap.size(), QSize(CELL_SIZE, CELL_SIZE))
                self.assertEqual(
                    _pixels(pixmap.toImage()),
                    _pixels(bank.structure_image(kind, variant)),
                )

    def test_game_canvas_uses_loaded_image_pixmaps_without_disk_reads_in_paint(self) -> None:
        canvas = GameCanvas(_StaticWorld())
        self.addCleanup(canvas.deleteLater)
        self.assertEqual(len(canvas._tile_pixmaps), 36)
        self.assertEqual(len(canvas._structure_pixmaps), 13)
        cell_pixels = CELL_SIZE * canvas._tile_scale
        bank = get_sprite_bank(cell_pixels=cell_pixels)
        appearances = get_generator_appearance("terrain-v2")
        for terrain_id, appearance in appearances.items():
            for variant in range(len(appearance.palette)):
                code = terrain_id * VARIANTS_PER_TERRAIN + variant
                self.assertEqual(
                    _pixels(canvas._tile_pixmaps[code].toImage()),
                    _pixels(bank.terrain_image(appearance.style, variant)),
                )
        for (kind, variant), pixmap in canvas._structure_pixmaps.items():
            self.assertEqual(
                _pixels(pixmap.toImage()),
                _pixels(bank.structure_image(kind, variant)),
            )
        # The widget holds its pixmaps; painting must not need the loader or
        # touch the asset files (even with the module-level cache emptied).
        clear_sprite_cache()
        with patch.object(
            sprites,
            "_load_validated_image",
            side_effect=AssertionError("disk read during paint"),
        ):
            image = canvas.grab().toImage()
        self.assertFalse(image.isNull())
        self.app.processEvents()


@unittest.skipUnless(
    (REPO_ROOT / "pyproject.toml").is_file(), "source checkout packaging files only"
)
class AssetPackagingTests(unittest.TestCase):
    def test_pyproject_package_data_covers_every_required_png(self) -> None:
        import tomllib

        config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = config["tool"]["setuptools"]["package-data"]["adventure"]
        for relative in required_asset_names():
            packaged = f"assets/{relative}"
            with self.subTest(relative=relative):
                self.assertTrue(
                    any(fnmatch.fnmatch(packaged, pattern) for pattern in patterns),
                    f"{packaged} is not covered by package-data {patterns}",
                )

    def test_manifest_and_pyinstaller_spec_ship_the_assets_folder(self) -> None:
        manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("recursive-include adventure/assets *.png *.md", manifest)
        spec = (REPO_ROOT / "packaging" / "adventure.spec").read_text(encoding="utf-8")
        self.assertIn('ASSETS = ROOT / "adventure" / "assets"', spec)
        self.assertIn('datas=[(str(ASSETS), "adventure/assets")]', spec)


if __name__ == "__main__":
    unittest.main()
