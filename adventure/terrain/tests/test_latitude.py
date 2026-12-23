"""Unit tests for the seeded five-band latitude layout."""

from __future__ import annotations

import math
import unittest

from adventure.seeds import seed_value
from adventure.terrain.fields.latitude import (
    BAND_KEYS,
    BAND_NAMES,
    BAND_WIDTH_JITTER,
    BASE_BAND_WIDTH,
    PLATEAU_TEMPERATURES,
    TRANSITION_FRACTION,
    LatitudeBand,
    LatitudeLayout,
)
from adventure.terrain.root.derive import SeedTree


def _tree(seed: str = "latitude-alpha", generator: str = "terrain-v2") -> SeedTree:
    return SeedTree(seed_value(seed), generator)


def _layout(seed: str = "latitude-alpha") -> LatitudeLayout:
    return LatitudeLayout.from_seed_tree(_tree(seed))


class LatitudeLayoutTests(unittest.TestCase):
    def test_seeded_widths_are_deterministic_bounded_and_independent(self) -> None:
        layout = _layout()
        self.assertEqual(layout, _layout())
        other = _layout("latitude-beta")
        self.assertNotEqual(layout, other)
        self.assertTrue(all(a != b for a, b in zip(layout.widths, other.widths)))

        self.assertEqual(len(layout.widths), 4)
        self.assertEqual(len(set(layout.widths)), 4)
        for width in layout.widths:
            self.assertGreaterEqual(width, BASE_BAND_WIDTH * (1.0 - BAND_WIDTH_JITTER))
            self.assertLessEqual(width, BASE_BAND_WIDTH * (1.0 + BAND_WIDTH_JITTER))
            self.assertGreater(width, 0.0)

        # The generator ID is part of the SeedTree root derivation.
        other_generator = LatitudeLayout.from_seed_tree(
            _tree("latitude-alpha", "other-generator")
        )
        self.assertNotEqual(layout.widths, other_generator.widths)
        self.assertEqual(
            LatitudeLayout.for_seed(seed_value("latitude-alpha"), "terrain-v2"),
            layout,
        )

    def test_center_is_in_five_tropical_widths_and_bands_are_ordered(self) -> None:
        layout = _layout()
        self.assertGreaterEqual(layout.center, 0.0)
        self.assertLess(layout.center, 5.0 * layout.widths[0])
        self.assertEqual(layout.center, layout.equator)

        bands = layout.bands
        self.assertEqual(tuple(band.key for band in bands), BAND_KEYS)
        self.assertEqual(
            tuple(band.name for band in bands),
            tuple(BAND_NAMES[key] for key in BAND_KEYS),
        )
        self.assertEqual(
            tuple(band.plateau_temperature for band in bands),
            tuple(PLATEAU_TEMPERATURES[key] for key in BAND_KEYS),
        )
        self.assertTrue(all(math.isfinite(width) for width in layout.widths))
        self.assertEqual(bands[-1].width, math.inf)
        for key in BAND_KEYS:
            self.assertAlmostEqual(
                layout.plateau_temperature(key), PLATEAU_TEMPERATURES[key]
            )
            self.assertEqual(layout.band_for_key(key).key, key)

        distances = layout.boundary_distances
        self.assertEqual(distances[0], layout.widths[0] / 2.0)
        self.assertTrue(all(a < b for a, b in zip(distances, distances[1:])))
        self.assertEqual(
            layout.north_boundaries,
            tuple(layout.center + distance for distance in distances),
        )
        self.assertEqual(
            layout.south_boundaries,
            tuple(layout.center - distance for distance in distances),
        )
        self.assertEqual(
            layout.boundaries,
            tuple(reversed(layout.south_boundaries)) + layout.north_boundaries,
        )

        # Geometric band order and north/south symmetry at band midpoints.
        centers = (
            0.0,
            (distances[0] + distances[1]) / 2.0,
            (distances[1] + distances[2]) / 2.0,
            (distances[2] + distances[3]) / 2.0,
            distances[3] + layout.widths[3],
        )
        for key, distance in zip(BAND_KEYS, centers):
            with self.subTest(band=key):
                self.assertEqual(layout.band_key_at(layout.center + distance), key)
                self.assertEqual(layout.band_key_at(layout.center - distance), key)

    def test_remote_lands_are_infinite_and_there_is_no_wrap(self) -> None:
        layout = _layout()
        far = 10**30
        for y in (layout.center + far, layout.center - far):
            with self.subTest(y=y):
                self.assertEqual(layout.band_key_at(y), BAND_KEYS[-1])
                self.assertEqual(
                    layout.temperature_at(y), PLATEAU_TEMPERATURES[BAND_KEYS[-1]]
                )
        self.assertEqual(layout.bands[-1].width, math.inf)
        self.assertNotEqual(layout.band_key_at(layout.center + far), BAND_KEYS[0])

    def test_y_zero_is_not_special_across_world_seeds(self) -> None:
        found: set[str] = set()
        for index in range(200):
            layout = _layout(f"latitude-band-seed-{index}")
            found.add(layout.band_key_at(0.0))
            if len(found) == len(BAND_KEYS):
                break
        self.assertEqual(found, set(BAND_KEYS))

    def test_latitude_degrees_at_maps_center_to_equator_and_poles_to_polar_boundary(
        self,
    ) -> None:
        for seed in ("latitude-alpha", "latitude-beta", "latitude-gamma"):
            layout = _layout(seed)
            polar = layout.boundary_distances[3]
            with self.subTest(seed=seed):
                self.assertEqual(layout.latitude_degrees_at(layout.center), 0.0)
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(layout.center - polar), 90.0, places=10
                )
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(layout.center + polar), -90.0, places=10
                )
                # Smaller y is north of the equator and gets positive latitude.
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(layout.center - polar / 2.0),
                    45.0,
                    places=10,
                )
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(layout.center + polar / 2.0),
                    -45.0,
                    places=10,
                )
                # Remote lands clamp to the nearby pole.
                self.assertEqual(
                    layout.latitude_degrees_at(layout.center - 10.0 * polar), 90.0
                )
                self.assertEqual(
                    layout.latitude_degrees_at(layout.center + 10.0 * polar), -90.0
                )
                previous = 90.0
                for step in range(41):
                    y = layout.center - polar + 2.0 * polar * step / 40.0
                    value = layout.latitude_degrees_at(y)
                    self.assertLessEqual(value, previous + 1e-12)
                    self.assertGreaterEqual(value, -90.0)
                    self.assertLessEqual(value, 90.0)
                    previous = value
        # The equator and the degree scale come from the seeded layout, not a
        # fixed world latitude; two seeds disagree at the same row.
        first = _layout("latitude-alpha")
        second = _layout("latitude-beta")
        self.assertNotEqual(
            first.latitude_degrees_at(0.0), second.latitude_degrees_at(0.0)
        )
        for bad in (True, "0"):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                first.latitude_degrees_at(bad)
        with self.assertRaises(ValueError):
            first.latitude_degrees_at(math.nan)

    def test_transition_widths_and_temperature_shape(self) -> None:
        layout = _layout()
        self.assertEqual(layout.transition_fraction, TRANSITION_FRACTION)
        widths = layout.widths + (math.inf,)
        self.assertEqual(
            layout.transition_half_widths,
            tuple(
                TRANSITION_FRACTION * min(widths[i], widths[i + 1]) for i in range(4)
            ),
        )

        boundaries = layout.boundary_distances
        half_widths = layout.transition_half_widths
        # Transition zones do not overlap: every band keeps a plateau.
        for index in range(3):
            self.assertLess(
                boundaries[index] + half_widths[index],
                boundaries[index + 1] - half_widths[index + 1],
            )

        # Each boundary is the midpoint of the smoothstep transition; both
        # ends equal the adjacent plateaus and the function is continuous.
        for index in range(4):
            high = PLATEAU_TEMPERATURES[BAND_KEYS[index]]
            low = PLATEAU_TEMPERATURES[BAND_KEYS[index + 1]]
            half = half_widths[index]
            for boundary in (
                layout.center + boundaries[index],
                layout.center - boundaries[index],
            ):
                with self.subTest(index=index, boundary=boundary):
                    equatorward = (
                        boundary - half if boundary > layout.center else boundary + half
                    )
                    poleward = (
                        boundary + half if boundary > layout.center else boundary - half
                    )
                    self.assertAlmostEqual(
                        layout.temperature_at(equatorward), high, places=12
                    )
                    self.assertAlmostEqual(
                        layout.temperature_at(poleward), low, places=12
                    )
                    self.assertAlmostEqual(
                        layout.temperature_at(boundary),
                        (high + low) / 2.0,
                        places=12,
                    )
                    epsilon = 1e-6
                    self.assertAlmostEqual(
                        layout.temperature_at(boundary - epsilon),
                        layout.temperature_at(boundary + epsilon),
                        places=5,
                    )

        max_distance = boundaries[-1] + half_widths[-1] + layout.widths[3]
        previous = layout.temperature_at(layout.center)
        self.assertAlmostEqual(previous, PLATEAU_TEMPERATURES["tropical"], places=12)
        for step in range(1, 501):
            distance = max_distance * step / 500.0
            north = layout.temperature_at(layout.center + distance)
            south = layout.temperature_at(layout.center - distance)
            self.assertLessEqual(north, previous + 1e-12)
            self.assertAlmostEqual(north, south, places=12)
            previous = north
        self.assertAlmostEqual(previous, PLATEAU_TEMPERATURES["remote_lands"])

    def test_layout_validation_and_reference(self) -> None:
        reference = LatitudeLayout.reference()
        self.assertEqual(reference.widths, (BASE_BAND_WIDTH,) * 4)
        self.assertEqual(reference.center, 0.0)
        self.assertEqual(len(reference.bands), 5)

        with self.assertRaises(ValueError):
            LatitudeLayout((1.0, 2.0, 3.0), 0.0)
        with self.assertRaises(ValueError):
            LatitudeLayout((1.0, 2.0, -3.0, 4.0), 0.0)
        with self.assertRaises(ValueError):
            LatitudeLayout((1.0, 2.0, 3.0, 4.0), math.inf)
        with self.assertRaises(ValueError):
            LatitudeLayout((1.0, 2.0, 3.0, 4.0), 0.0, 0.5)
        with self.assertRaises(TypeError):
            LatitudeLayout.from_seed_tree("not a tree")
        with self.assertRaises(ValueError):
            reference.band_at(math.nan)
        with self.assertRaises(TypeError):
            reference.band_at(True)
        with self.assertRaises(ValueError):
            reference.plateau_temperature("missing")
        with self.assertRaises(ValueError):
            LatitudeBand("missing", "Missing", 0.5, 1.0)

    def test_transition_fraction_is_configurable_and_bounded(self) -> None:
        self.assertEqual(TRANSITION_FRACTION, 0.15)
        for fraction in (0.12, 0.15, 0.18, 0.25):
            layout = LatitudeLayout(
                widths=(BASE_BAND_WIDTH,) * 4,
                center=0.0,
                transition_fraction=fraction,
            )
            with self.subTest(fraction=fraction):
                self.assertEqual(layout.transition_fraction, fraction)
                self.assertEqual(
                    layout.transition_half_widths,
                    tuple(fraction * BASE_BAND_WIDTH for _ in range(4)),
                )
                for index in range(4):
                    high = PLATEAU_TEMPERATURES[BAND_KEYS[index]]
                    low = PLATEAU_TEMPERATURES[BAND_KEYS[index + 1]]
                    boundary = layout.north_boundaries[index]
                    half = layout.transition_half_widths[index]
                    self.assertAlmostEqual(
                        layout.temperature_at(boundary - half), high, places=12
                    )
                    self.assertAlmostEqual(
                        layout.temperature_at(boundary + half), low, places=12
                    )
        with self.assertRaises(ValueError):
            LatitudeLayout(
                widths=(BASE_BAND_WIDTH,) * 4,
                center=0.0,
                transition_fraction=0.26,
            )
        with self.assertRaises(ValueError):
            LatitudeLayout(
                widths=(BASE_BAND_WIDTH,) * 4,
                center=0.0,
                transition_fraction=0.0,
            )


if __name__ == "__main__":
    unittest.main()
