"""Climate acceptance, hard rejection and global coverage for terrain habitats."""

from __future__ import annotations

import math
import unittest

from adventure.seeds import seed_value
from adventure.terrain.core.generators import TERRAIN_V2
from adventure.terrain.fields.model import make_world_model
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.modules import (
    GrassTerrain,
    RiverbankTerrain,
    SnowTerrain,
    TundraTerrain,
)
from adventure.terrain.selection.generator import ChunkGenerator

#: Values a FieldSample accepts for each bounded field.  A band edge that would
#: need a value outside these limits cannot be expressed as a sample and is
#: skipped by the hard-rejection test below.
_FIELD_LIMITS = {
    "slope": (0.0, 1.0),
    "temperature": (0.0, 1.0),
    "humidity": (0.0, 1.0),
    "flow": (0.0, 1.0),
    "solar_energy": (0.0, math.inf),
}
_DEFAULTS = {
    "elevation": 0.20,
    "slope": 0.10,
    "temperature": 0.60,
    "humidity": 0.70,
    "flow": 0.45,
    "wind_x": 0.0,
    "wind_y": 0.0,
    "solar_energy": 8.0,
}


def _inside_values(spec) -> dict[str, float]:
    """Pick a sample inside the core of every band declared by one spec."""
    values = dict(_DEFAULTS)
    for band in spec.habitat:
        if math.isinf(band.minimum):
            values[band.field] = band.maximum - 1.0
        elif math.isinf(band.maximum):
            values[band.field] = band.minimum + 1.0
        else:
            values[band.field] = (band.minimum + band.maximum) / 2.0
    return values


def _field_sample(
    *,
    elevation: float,
    temperature: float,
    slope: float = 0.10,
    solar_energy: float = 4.37,
) -> FieldSample:
    return FieldSample(
        elevation=elevation,
        slope=slope,
        temperature=temperature,
        humidity=0.50,
        flow=0.0,
        wind_x=0.0,
        wind_y=0.0,
        solar_energy=solar_energy,
    )


def _real_sample(model, x: int, y: int) -> tuple[FieldSample, float]:
    """Build a land-cover sample from the cheap elevation/climate fields.

    Hydrology (flow) is deliberately zero here: no land-cover module reads it,
    so this keeps real-seed coverage tests fast without hiding a hole.
    """
    elevation = model.elevation.sample(x, y)
    temperature = float(model.climate.temperature(x, y))
    solar_energy = float(model.climate.solar_energy(x, y))
    sample = _field_sample(
        elevation=float(elevation.elevation),
        temperature=temperature,
        slope=float(elevation.slope),
        solar_energy=solar_energy,
    )
    return sample, temperature


class HabitatBandContractTests(unittest.TestCase):
    def test_land_cover_modules_declare_a_climate_band(self) -> None:
        climate_fields = {"temperature", "solar_energy", "humidity"}
        for terrain_class in (
            GrassTerrain,
            TundraTerrain,
            SnowTerrain,
            RiverbankTerrain,
        ):
            with self.subTest(terrain=terrain_class.__name__):
                fields = {band.field for band in terrain_class.spec.habitat}
                self.assertTrue(fields & climate_fields)
        grass_fields = {band.field for band in GrassTerrain.spec.habitat}
        self.assertIn("temperature", grass_fields)

    def test_every_band_is_hard_rejected_just_outside_its_range(self) -> None:
        for module in TERRAIN_V2.modules:
            spec = module.spec
            inside = _inside_values(spec)
            inside_sample = FieldSample(**inside)
            with self.subTest(terrain=spec.key, side="inside"):
                self.assertGreater(spec.membership(inside_sample), 0.0)
            tested = 0
            for band in spec.habitat:
                for side in ("minimum", "maximum"):
                    boundary = getattr(band, side)
                    if not math.isfinite(boundary):
                        continue
                    if side == "minimum":
                        value = boundary - band.softness - 0.01
                    else:
                        value = boundary + band.softness + 0.01
                    limits = _FIELD_LIMITS.get(band.field)
                    if limits is not None and not limits[0] <= value <= limits[1]:
                        continue
                    values = dict(inside)
                    values[band.field] = value
                    outside = FieldSample(**values)
                    with self.subTest(
                        terrain=spec.key, band=band.field, side=side
                    ):
                        self.assertEqual(spec.membership(outside), 0.0)
                    tested += 1
            with self.subTest(terrain=spec.key, side="tested"):
                self.assertGreater(tested, 0)


class ClimateGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.grass = GrassTerrain().spec
        self.tundra = TundraTerrain().spec
        self.snow = SnowTerrain().spec
        self.riverbank = RiverbankTerrain().spec

    def test_grass_rejects_cold_and_polar_samples(self) -> None:
        for temperature in (0.0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.39):
            with self.subTest(temperature=temperature):
                sample = _field_sample(elevation=0.20, temperature=temperature)
                self.assertEqual(self.grass.membership(sample), 0.0)

    def test_grass_is_full_on_mild_land_and_has_a_smooth_temperature_shoulder(self) -> None:
        warm = _field_sample(elevation=0.20, temperature=0.60)
        self.assertEqual(self.grass.membership(warm), 1.0)
        shoulder = _field_sample(elevation=0.20, temperature=0.425)
        self.assertAlmostEqual(self.grass.membership(shoulder), 0.5, places=6)

    def test_cold_land_is_accepted_by_tundra_or_snow_at_every_slope(self) -> None:
        # The climate gate on grass must not open a no-candidate hole on cold,
        # steep land (a slope cap on snow/tundra used to reject these cells).
        for temperature in (0.0, 0.05, 0.10, 0.12, 0.15, 0.20, 0.30, 0.39):
            for slope in (0.60, 0.80, 0.99, 1.0):
                sample = _field_sample(
                    elevation=0.50, temperature=temperature, slope=slope
                )
                accepting = [
                    module.spec.key
                    for module in TERRAIN_V2.modules
                    if module.spec.membership(sample) > 0.0
                ]
                with self.subTest(temperature=temperature, slope=slope):
                    self.assertTrue(accepting)
                    self.assertNotIn("grass", accepting)

    def test_riverbank_is_gated_to_mild_climate(self) -> None:
        def riverbank_sample(temperature: float) -> FieldSample:
            return FieldSample(
                elevation=0.10,
                slope=0.06,
                temperature=temperature,
                humidity=0.85,
                flow=0.20,
                wind_x=0.0,
                wind_y=0.0,
                solar_energy=8.0,
            )

        self.assertEqual(
            self.riverbank.membership(riverbank_sample(0.1)),
            0.0,
        )
        self.assertGreater(
            self.riverbank.membership(riverbank_sample(0.8)),
            0.0,
        )


class HabitatCoverageTests(unittest.TestCase):
    def test_every_field_grid_cell_has_an_accepting_terrain(self) -> None:
        modules = TERRAIN_V2.modules
        elevations = (
            -5.0,
            -0.2,
            -0.01,
            0.0,
            0.04,
            0.08,
            0.081,
            0.2,
            1.0,
            5.0,
            50.0,
        )
        slopes = (0.0, 0.1, 0.55, 0.65, 0.8, 1.0)
        solars = (0.0, 4.136, 4.37, 6.0, 9.973)
        for elevation in elevations:
            for index in range(41):
                temperature = index / 40.0
                for slope in slopes:
                    for solar_energy in solars:
                        sample = FieldSample(
                            elevation=elevation,
                            slope=slope,
                            temperature=temperature,
                            humidity=0.50,
                            flow=0.0,
                            wind_x=0.0,
                            wind_y=0.0,
                            solar_energy=solar_energy,
                        )
                        if any(
                            module.spec.membership(sample) > 0.0
                            for module in modules
                        ):
                            continue
                        self.fail(
                            "no terrain candidate at "
                            f"elevation={elevation}, temperature={temperature}, "
                            f"slope={slope}, solar_energy={solar_energy}"
                        )

    def test_real_seed_rows_cover_equator_and_poles(self) -> None:
        for seed_name in ("terrain-v2-preview", "ui-test-seed"):
            model = make_world_model(seed_value(seed_name), "terrain-v2")
            layout = model.latitude
            for latitude in (0.0, 30.0, 50.0, 77.0, 90.0):
                y = layout.center - latitude / 90.0 * layout.boundary_distances[3]
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(y), latitude, places=6
                )
                with self.subTest(seed=seed_name, latitude=latitude):
                    for x in range(0, 512, 4):
                        sample, _temperature = _real_sample(model, x, y)
                        accepting = [
                            module.spec.key
                            for module in TERRAIN_V2.modules
                            if module.spec.membership(sample) > 0.0
                        ]
                        self.assertTrue(accepting, f"{seed_name} x={x} y={y}")

    def test_high_latitude_real_samples_reject_grass(self) -> None:
        model = make_world_model(seed_value("terrain-v2-preview"), "terrain-v2")
        layout = model.latitude
        y = layout.center - 77.0 / 90.0 * layout.boundary_distances[3]
        self.assertAlmostEqual(layout.latitude_degrees_at(y), 77.0, places=6)
        grass = TERRAIN_V2.registry.get_by_key("grass").spec
        samples = 0
        for x in range(0, 512):
            sample, temperature = _real_sample(model, x, y)
            if sample.elevation <= 0.0:
                continue
            samples += 1
            self.assertEqual(grass.membership(sample), 0.0, f"x={x}")
            self.assertLess(sample.solar_energy, 4.6)
            self.assertLess(temperature, 0.25)
            self.assertTrue(
                any(
                    module.spec.membership(sample) > 0.0
                    for module in TERRAIN_V2.modules
                )
            )
        self.assertGreater(samples, 20)

    def test_polar_and_remote_chunks_generate_without_no_candidate_errors(self) -> None:
        chunk_generator = ChunkGenerator(
            TERRAIN_V2, seed_value("terrain-v2-preview")
        )
        for chunk_x, chunk_y in ((0, 1383), (0, 839)):
            with self.subTest(chunk=(chunk_x, chunk_y)):
                chunk = chunk_generator.generate_chunk(chunk_x, chunk_y)
                TERRAIN_V2.registry.validate_chunk(chunk)
                self.assertEqual(len(chunk.tiles), 16)
                self.assertTrue(all(len(row) == 16 for row in chunk.tiles))


if __name__ == "__main__":
    unittest.main()
