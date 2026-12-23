"""Integration tests for the composed terrain-v2 field graph."""

from __future__ import annotations

import unittest

from adventure.seeds import seed_value
from adventure.terrain.fields import make_world_model
from adventure.terrain.fields.hydrology import HydrologyField
from adventure.terrain.fields.latitude import LatitudeLayout
from adventure.terrain.fields.sample import FIELD_NAMES, FieldSample
from adventure.terrain.root.derive import SeedTree


class WorldModelIntegrationTests(unittest.TestCase):
    def test_field_sample_keeps_legacy_positional_construction_valid(self) -> None:
        legacy = FieldSample(0.2, 0.1, 0.5, 0.4, 0.3, 0.1, -0.1)
        self.assertEqual(legacy.solar_energy, 0.0)
        self.assertEqual(legacy.value("solar_energy"), 0.0)
        with self.assertRaises(ValueError):
            FieldSample(0.2, 0.1, 0.5, 0.4, 0.3, 0.1, -0.1, -1.0)

    def test_latitude_layout_is_derived_once_and_shared_with_climate(self) -> None:
        seed_int = seed_value("latitude-wiring")
        model = make_world_model(seed_int, "terrain-v2")
        expected = LatitudeLayout.from_seed_tree(
            SeedTree(seed_int, "terrain-v2")
        )
        self.assertEqual(model.latitude_layout, expected)
        self.assertIs(model.latitude, model.latitude_layout)
        self.assertIs(model.climate.latitude_layout, model.latitude_layout)
        for x, y in ((-700.0, 200.0), (0.0, 0.0), (123.0, 100_000.0)):
            with self.subTest(x=x, y=y):
                self.assertEqual(
                    model.climate.temperature(x, y),
                    model.climate.sample(x, y).temperature,
                )

        other = make_world_model(seed_int, "terrain-v2")
        self.assertEqual(model.latitude_layout, other.latitude_layout)
        different = make_world_model(seed_value("latitude-wiring-other"), "terrain-v2")
        self.assertNotEqual(model.latitude_layout, different.latitude_layout)

    def test_real_seed_solar_energy_tracks_the_seeded_latitude(self) -> None:
        model = make_world_model(seed_value("performance"), "terrain-v2")
        layout = model.latitude
        equator = model.climate.solar_energy(0, layout.center)
        polar = model.climate.solar_energy(
            0, layout.center + layout.boundary_distances[3]
        )
        self.assertAlmostEqual(equator, 9.972884, places=4)
        self.assertAlmostEqual(polar, 4.136126, places=4)
        self.assertGreater(equator, polar)
        row = layout.center - 1000.0
        self.assertEqual(
            model.climate.sample(123.5, row).solar_energy,
            model.climate.solar_energy(-9000, row),
        )

    def test_sample_is_the_composition_of_its_field_layers(self) -> None:
        model = make_world_model(seed_value("performance"), "terrain-v2")
        # A land point inside the hydrology tile around (-704, 192).  Sampling
        # it exercises elevation, climate, and the climate-driven hydrology.
        point = (-700.0, 200.0)
        sample = model.sample(*point)
        elevation = model.elevation.sample(*point)
        climate = model.climate.sample(*point)
        self.assertEqual(
            (sample.elevation, sample.slope),
            (float(elevation.elevation), float(elevation.slope)),
        )
        self.assertEqual(
            (
                sample.temperature,
                sample.humidity,
                sample.wind_x,
                sample.wind_y,
                sample.solar_energy,
            ),
            (
                float(climate.temperature),
                float(climate.humidity),
                float(climate.wind_x),
                float(climate.wind_y),
                float(climate.solar_energy),
            ),
        )
        self.assertEqual(
            sample.solar_energy, model.climate.solar_energy(*point)
        )
        self.assertIn("solar_energy", FIELD_NAMES)
        self.assertEqual(sample.flow, float(model.hydrology.sample(*point)))
        for name in FIELD_NAMES:
            with self.subTest(field=name):
                self.assertEqual(sample.value(name), float(getattr(sample, name)))

    def test_hydrology_is_wired_to_climate_source_and_retention(self) -> None:
        model = make_world_model(seed_value("performance"), "terrain-v2")
        expected = HydrologyField(
            model.elevation,
            source=model.climate.hydrology_source,
            retention=model.climate.hydrology_retention,
        )
        for point in ((-700.0, 200.0), (-640.0, 240.0), (64.0, 64.0)):
            with self.subTest(point=point):
                self.assertEqual(
                    model.hydrology.sample(*point), expected.sample(*point)
                )
                self.assertEqual(
                    model.hydrology.sample(*point), model.sample(*point).flow
                )


if __name__ == "__main__":
    unittest.main()
