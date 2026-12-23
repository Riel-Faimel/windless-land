from __future__ import annotations

import unittest

from adventure.terrain import (
    VARIANTS_PER_TERRAIN,
    TerrainAppearance,
    get_generator,
    get_generator_appearance,
)

GENERATOR_ID = "terrain-v2"

# terrain id -> (style, expected walk animation scale)
EXPECTED_TERRAINS = {
    0: ("grass", 1.0),
    1: ("river", 1.0),
    2: ("wetland", 1.8),
    3: ("stream", 1.8),
    4: ("great_river", 1.0),
    5: ("ocean", 1.0),
    6: ("tundra", 1.0),
    7: ("snow", 1.0),
    8: ("riverbank", 1.0),
}


class TerrainAppearanceMetadataTests(unittest.TestCase):
    def test_all_terrains_have_four_variants_and_matching_styles(self) -> None:
        appearances = get_generator_appearance(GENERATOR_ID)
        modules = {module.spec.id: module for module in get_generator(GENERATOR_ID).modules}
        self.assertEqual(set(appearances), set(EXPECTED_TERRAINS))
        self.assertEqual(set(modules), set(EXPECTED_TERRAINS))
        for terrain_id, (style, scale) in EXPECTED_TERRAINS.items():
            appearance = appearances[terrain_id]
            with self.subTest(terrain_id=terrain_id, style=style):
                self.assertEqual(appearance.style, style)
                self.assertEqual(len(appearance.palette), 4)
                self.assertEqual(
                    len(appearance.palette),
                    modules[terrain_id].spec.variants,
                )
                self.assertEqual(modules[terrain_id].spec.variants, 4)
                self.assertEqual(appearance.walk_animation_scale, scale)
                for top_color, bottom_color in appearance.palette:
                    self.assertTrue(top_color)
                    self.assertTrue(bottom_color)

    def test_wetland_and_stream_slow_the_walk_animation(self) -> None:
        appearances = get_generator_appearance(GENERATOR_ID)
        for terrain_id, style in ((2, "wetland"), (3, "stream")):
            with self.subTest(style=style):
                self.assertEqual(appearances[terrain_id].style, style)
                self.assertGreater(
                    appearances[terrain_id].walk_animation_scale,
                    1.0,
                )
        for terrain_id in (0, 1, 4, 5, 6, 7, 8):
            with self.subTest(terrain_id=terrain_id):
                self.assertEqual(appearances[terrain_id].walk_animation_scale, 1.0)

    def test_walk_scale_validation_rejects_bad_values(self) -> None:
        palette = (("#000000", "#111111"),)
        for scale in (
            0.5,
            0.999,
            0.0,
            -1.0,
            True,
            False,
            "2",
            None,
            float("nan"),
            float("inf"),
            float("-inf"),
        ):
            with self.subTest(scale=scale):
                with self.assertRaises(ValueError):
                    TerrainAppearance(
                        "grass",
                        palette,
                        walk_animation_scale=scale,
                    )

    def test_walk_scale_validation_accepts_valid_values(self) -> None:
        palette = (("#000000", "#111111"),)
        for scale in (1, 1.0, 1.8, 2):
            with self.subTest(scale=scale):
                appearance = TerrainAppearance(
                    "grass",
                    palette,
                    walk_animation_scale=scale,
                )
                self.assertEqual(appearance.walk_animation_scale, float(scale))

    def test_tile_codes_cover_all_registered_terrains(self) -> None:
        appearances = get_generator_appearance(GENERATOR_ID)
        codes = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in appearances.items()
            for variant in range(len(appearance.palette))
        }
        expected = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id in EXPECTED_TERRAINS
            for variant in range(4)
        }
        self.assertEqual(codes, expected)


if __name__ == "__main__":
    unittest.main()
