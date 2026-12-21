"""Unit tests for the deterministic climate layer."""

from __future__ import annotations

import importlib
import inspect
import math
import unittest
from dataclasses import FrozenInstanceError, dataclass

from adventure.terrain.fields.climate import (
    ClimateField,
    ClimateSample,
    FLOW_RETENTION_DRY_LOSS,
    HUMIDITY_DRY_FALLBACK,
    LAPSE_MAX,
    LAPSE_SCALE,
    OCEAN_HUMIDITY,
    SOURCE_TEMPERATURE_LOSS,
    WIND_BLOCKING_STRENGTH,
)
from adventure.terrain.fields.latitude import (
    BAND_KEYS,
    PLATEAU_TEMPERATURES,
    LatitudeLayout,
)


@dataclass(frozen=True, slots=True)
class _FakeElevationSample:
    elevation: float
    slope: float


class _FunctionElevation:
    """Fake elevation source: a pure Python function is the whole field."""

    __slots__ = ("_function",)

    def __init__(self, function) -> None:
        self._function = function

    def sample(self, x, y) -> _FakeElevationSample:
        elevation, slope = self._function(x, y)
        return _FakeElevationSample(float(elevation), float(slope))


def _flat(elevation: float, slope: float = 0.0) -> _FunctionElevation:
    return _FunctionElevation(lambda x, y: (elevation, slope))


def _coastal_ramp(gradient: float = 0.00025, slope: float = 0.1) -> _FunctionElevation:
    """Land rises eastward from an ocean to the west."""

    return _FunctionElevation(lambda x, y: (gradient * x, slope))


def _diagonal(slope: float) -> _FunctionElevation:
    return _FunctionElevation(lambda x, y: (0.001 * x + 0.0005 * y, slope))


def _ridge_source() -> _FunctionElevation:
    """Coastal ramp with a single ridge at x=704; ocean lies at x < 0."""

    def elevation(x: float, y: float) -> float:
        base = 0.0005 * x
        bump = 0.60 * math.exp(-(((x - 704.0) / 60.0) ** 2))
        return base + bump

    return _FunctionElevation(lambda x, y: (elevation(x, y), 0.1))


_LAYOUT = LatitudeLayout.reference()


def _climate(source: _FunctionElevation, layout: LatitudeLayout = _LAYOUT) -> ClimateField:
    return ClimateField(source, layout)


class ClimateFieldTests(unittest.TestCase):
    # ------------------------------------------------------------------
    # Temperature
    # ------------------------------------------------------------------
    def test_temperature_is_continuous_symmetric_and_banded(self) -> None:
        layout = _LAYOUT
        field = _climate(_flat(0.0, 0.0), layout)
        boundaries = layout.boundary_distances
        plateau_distances = (
            0.0,
            (boundaries[0] + boundaries[1]) / 2.0,
            (boundaries[1] + boundaries[2]) / 2.0,
            (boundaries[2] + boundaries[3]) / 2.0,
            boundaries[3] + layout.widths[3],
        )
        for key, distance in zip(BAND_KEYS, plateau_distances):
            with self.subTest(band=key):
                for sign in (1.0, -1.0):
                    y = layout.center + sign * distance
                    self.assertAlmostEqual(
                        field.sample(0, y).temperature,
                        PLATEAU_TEMPERATURES[key],
                        places=12,
                    )
                    self.assertAlmostEqual(
                        field.temperature(0, y),
                        PLATEAU_TEMPERATURES[key],
                        places=12,
                    )

        # Each boundary is the midpoint of a smoothstep transition between
        # the adjacent plateaus; north and south have the same shape.
        for index in range(4):
            high = PLATEAU_TEMPERATURES[BAND_KEYS[index]]
            low = PLATEAU_TEMPERATURES[BAND_KEYS[index + 1]]
            half = layout.transition_half_widths[index]
            for boundary in (
                layout.north_boundaries[index],
                layout.south_boundaries[index],
            ):
                with self.subTest(index=index, boundary=boundary):
                    equatorward = (
                        boundary - half
                        if boundary > layout.center
                        else boundary + half
                    )
                    poleward = (
                        boundary + half
                        if boundary > layout.center
                        else boundary - half
                    )
                    self.assertAlmostEqual(
                        field.sample(0, boundary).temperature,
                        (high + low) / 2.0,
                        places=12,
                    )
                    self.assertAlmostEqual(
                        field.sample(0, equatorward).temperature,
                        high,
                        places=12,
                    )
                    self.assertAlmostEqual(
                        field.sample(0, poleward).temperature,
                        low,
                        places=12,
                    )
                    epsilon = 1e-6
                    self.assertAlmostEqual(
                        field.sample(0, boundary - epsilon).temperature,
                        field.sample(0, boundary + epsilon).temperature,
                        places=5,
                    )

        # Moving away from the equator never raises sea-level temperature.
        max_distance = (
            boundaries[-1]
            + layout.transition_half_widths[-1]
            + layout.widths[3]
        )
        previous = field.sample(0, layout.center).temperature
        for step in range(1, 501):
            distance = max_distance * step / 500.0
            north = field.sample(0, layout.center + distance).temperature
            south = field.sample(0, layout.center - distance).temperature
            self.assertLessEqual(north, previous + 1e-12)
            self.assertAlmostEqual(north, south, places=12)
            previous = north

        # No longitude term: same latitude and elevation, different x.
        y = layout.north_boundaries[1] + layout.widths[1]
        self.assertEqual(
            field.sample(-5000, y).temperature,
            field.sample(5000, y).temperature,
        )

    def test_temperature_follows_shifted_supplied_layout(self) -> None:
        layout = LatitudeLayout(
            widths=(1000.0, 2000.0, 3000.0, 4000.0),
            center=12345.0,
        )
        field = _climate(_flat(0.0, 0.0), layout)
        self.assertEqual(layout.center, layout.equator)
        tropical = PLATEAU_TEMPERATURES["tropical"]
        temperate = PLATEAU_TEMPERATURES["temperate"]
        remote = PLATEAU_TEMPERATURES["remote_lands"]
        self.assertAlmostEqual(field.sample(0, 12345.0).temperature, tropical)
        self.assertAlmostEqual(
            field.sample(0, 12345.0 + 300.0).temperature, tropical
        )
        self.assertAlmostEqual(
            field.sample(0, 12345.0 + 500.0).temperature,
            (tropical + temperate) / 2.0,
        )
        self.assertAlmostEqual(
            field.sample(0, 12345.0 - 500.0).temperature,
            (tropical + temperate) / 2.0,
        )
        self.assertAlmostEqual(field.sample(0, 0.0).temperature, remote)
        far_y = layout.north_boundaries[-1] + layout.transition_half_widths[-1] + 1.0
        self.assertAlmostEqual(
            field.sample(0, far_y).temperature, remote
        )

    def test_temperature_depends_on_its_band_not_y_zero(self) -> None:
        shift = LatitudeLayout(
            widths=(1000.0, 2000.0, 3000.0, 4000.0),
            center=12345.0,
        )
        field = _climate(_flat(0.0, 0.0), shift)
        # y=0 lies in remote lands for this layout, far colder than the
        # equator at the layout centre.
        self.assertEqual(shift.band_key_at(0.0), "remote_lands")
        self.assertAlmostEqual(
            field.sample(0, 0.0).temperature,
            PLATEAU_TEMPERATURES["remote_lands"],
        )
        self.assertAlmostEqual(
            field.sample(0, shift.center).temperature,
            PLATEAU_TEMPERATURES["tropical"],
        )

    def test_elevation_lapse_cools_above_sea_level_and_clamps(self) -> None:
        field = _climate(_FunctionElevation(lambda x, y: (x, 0.0)))

        elevations = (0.0, 0.5, 1.0, 2.0, 5.0, 20.0)
        temperatures = [field.sample(x, 0).temperature for x in elevations]
        for value, elevation in zip(temperatures, elevations):
            expected = PLATEAU_TEMPERATURES["tropical"] - (
                LAPSE_MAX * elevation / (elevation + LAPSE_SCALE)
            )
            self.assertAlmostEqual(value, expected, places=12)
        self.assertTrue(all(a > b for a, b in zip(temperatures, temperatures[1:])))

        # Ocean elevation adds no lapse; it is only latitude and clamp.
        self.assertAlmostEqual(
            field.sample(-100, 0).temperature,
            PLATEAU_TEMPERATURES["tropical"],
            places=12,
        )
        # A huge elevation on the remote-lands plateau clamps at zero.
        remote_y = _LAYOUT.north_boundaries[-1] + _LAYOUT.widths[3]
        self.assertEqual(field.sample(1_000_000_000, remote_y).temperature, 0.0)

    # ------------------------------------------------------------------
    # Wind
    # ------------------------------------------------------------------
    def test_wind_is_onshore_on_both_coast_orientations(self) -> None:
        east_coast = _climate(_coastal_ramp(0.0005, 0.0))
        for x, y in ((100, 0), (500, 0), (-100, 0), (-1000, 0)):
            with self.subTest(x=x, y=y):
                sample = east_coast.sample(x, y)
                self.assertGreater(sample.wind_x, 0.9)
                self.assertAlmostEqual(sample.wind_y, 0.0, places=12)

        # Ocean to the east: the geometry, not a fixed direction, wins.
        west_coast = _climate(_coastal_ramp(-0.0005, 0.0))
        for x, y in ((-100, 0), (-500, 0)):
            with self.subTest(reverse_x=x, reverse_y=y):
                sample = west_coast.sample(x, y)
                self.assertLess(sample.wind_x, -0.9)
                self.assertAlmostEqual(sample.wind_y, 0.0, places=12)

    def test_terrain_blocking_reduces_speed_but_keeps_direction(self) -> None:
        gradient_x = 0.001
        gradient_y = 0.0005
        length = math.hypot(gradient_x, gradient_y)
        unit_x = gradient_x / length
        unit_y = gradient_y / length

        speeds = []
        for slope in (0.0, 0.25, 0.5, 0.75, 1.0):
            with self.subTest(slope=slope):
                sample = _climate(_diagonal(slope)).sample(0, 0)
                speed = math.hypot(sample.wind_x, sample.wind_y)
                speeds.append(speed)
                expected = 1.0 - WIND_BLOCKING_STRENGTH * slope
                self.assertAlmostEqual(speed, expected, places=12)
                self.assertAlmostEqual(sample.wind_x / speed, unit_x, places=12)
                self.assertAlmostEqual(sample.wind_y / speed, unit_y, places=12)
        self.assertTrue(all(a > b for a, b in zip(speeds, speeds[1:])))

    def test_zero_gradient_and_zero_wind_are_safe(self) -> None:
        sample = _climate(_flat(0.5, 0.7)).sample(0, 0)
        self.assertEqual(sample.wind_x, 0.0)
        self.assertEqual(sample.wind_y, 0.0)
        self.assertEqual(sample.humidity, HUMIDITY_DRY_FALLBACK)

    # ------------------------------------------------------------------
    # Humidity
    # ------------------------------------------------------------------
    def test_humidity_is_high_at_sea_and_declines_inland(self) -> None:
        field = _climate(_coastal_ramp(0.00025, 0.1))

        self.assertEqual(field.sample(-50, 0).humidity, OCEAN_HUMIDITY)

        near_sea = field.sample(8, 0).humidity
        self.assertGreater(near_sea, 0.9)
        self.assertLess(near_sea, OCEAN_HUMIDITY)
        self.assertLessEqual(field.sample(0, 0).humidity, OCEAN_HUMIDITY)

        humids = [field.sample(x, 0).humidity for x in (8, 200, 600, 1000)]
        self.assertTrue(all(a > b for a, b in zip(humids, humids[1:])))
        self.assertGreater(humids[0], 0.9)
        self.assertGreater(humids[1], 0.8)

        # Inside one coarse cell the humidity is the bilinear interpolation of
        # its lattice corners.  This source does not vary in y, so at y=0 the
        # midpoint in x is the exact average of the two integer lattice values.
        left = field.sample(400, 0).humidity
        right = field.sample(408, 0).humidity
        middle = field.sample(404, 0).humidity
        self.assertAlmostEqual(middle, 0.5 * (left + right), places=12)

    def test_rain_shadow_makes_the_leeward_side_drier(self) -> None:
        field = _climate(_ridge_source())

        windward = field.sample(400, 0)
        leeward = field.sample(896, 0)

        # Both sides sit in the same onshore wind, so the dryness difference
        # comes from the ridge crossing rather than from a reversed wind.
        self.assertGreater(windward.wind_x, 0.0)
        self.assertGreater(leeward.wind_x, 0.0)
        self.assertGreater(windward.humidity - leeward.humidity, 0.3)
        self.assertGreater(leeward.humidity, HUMIDITY_DRY_FALLBACK)
        self.assertLess(leeward.humidity, windward.humidity)

    def test_trace_distance_bound_returns_dry_fallback(self) -> None:
        # Ocean is at x < -4000; sampling 3000 cells inland exceeds the bound.
        field = _climate(_FunctionElevation(lambda x, y: (0.00025 * x + 1.0, 0.1)))
        self.assertEqual(field.sample(-2000, 0).humidity, HUMIDITY_DRY_FALLBACK)
        # Just inside the bound the same terrain still reaches the ocean.
        self.assertGreater(field.sample(-3900, 0).humidity, 0.8)

    # ------------------------------------------------------------------
    # Bounds, coordinates, determinism, dependencies
    # ------------------------------------------------------------------
    def test_all_values_stay_in_contract_bounds(self) -> None:
        cases = (
            (
                _coastal_ramp(),
                [(0, 0), (123.5, -456.25), (-(10**9), 10**9), (10**9, -(10**9))],
            ),
            (
                _ridge_source(),
                [(400, 0), (896, 0), (404.5, -0.25)],
            ),
            (
                _flat(10**6, 0.5),
                [(0, 0), (10**30, -(10**30))],
            ),
            (
                _flat(0.0, 0.0),
                [(10**30, 10**30)],
            ),
        )
        for source, points in cases:
            field = _climate(source)
            for x, y in points:
                with self.subTest(x=x, y=y):
                    sample = field.sample(x, y)
                    self.assertIsInstance(sample, ClimateSample)
                    for value in (
                        sample.temperature,
                        sample.humidity,
                        sample.wind_x,
                        sample.wind_y,
                    ):
                        self.assertTrue(math.isfinite(value))
                    self.assertGreaterEqual(sample.temperature, 0.0)
                    self.assertLessEqual(sample.temperature, 1.0)
                    self.assertGreaterEqual(sample.humidity, 0.0)
                    self.assertLessEqual(sample.humidity, 1.0)
                    self.assertGreaterEqual(sample.wind_x, -1.0)
                    self.assertLessEqual(sample.wind_x, 1.0)
                    self.assertGreaterEqual(sample.wind_y, -1.0)
                    self.assertLessEqual(sample.wind_y, 1.0)
                    self.assertLessEqual(
                        math.hypot(sample.wind_x, sample.wind_y), 1.0 + 1e-12
                    )

    def test_float_coordinates_and_cache_purity(self) -> None:
        def source() -> _FunctionElevation:
            return _coastal_ramp(0.00025, 0.1)

        points = [
            (404.5, -0.25),
            (896, 0),
            (-50, 0),
            (123, -456),
            (200, 0),
            (1000, 0),
        ]
        unrelated = [
            (10_000.5, 500.25),
            (-2000, -1000),
            (700.75, 300.5),
            (-40, 17.125),
        ]

        cold = _climate(source())
        warm = _climate(source())
        # Warm in reverse order with unrelated extra samples first.
        for x, y in reversed(unrelated + points):
            warm.sample(x, y)
        for x, y in points:
            with self.subTest(x=x, y=y):
                self.assertEqual(cold.sample(x, y), warm.sample(x, y))
                self.assertEqual(warm.sample(x, y), warm.sample(x, y))

        # A fresh field agrees with the warmed cache in any sampling order.
        fresh = _climate(source())
        for x, y in reversed(points):
            self.assertEqual(fresh.sample(x, y), warm.sample(x, y))

        # Integral floats fold to the same coordinate path as integers.
        self.assertEqual(cold.sample(400.0, 0.0), cold.sample(400, 0))
        # Fractional coordinates are deterministic and valid.
        first = cold.sample(404.5, -0.25)
        second = cold.sample(404.5, -0.25)
        self.assertEqual(first, second)
        self.assertNotEqual(first, cold.sample(400.0, 0.0))
        for value in (
            first.temperature,
            first.humidity,
            first.wind_x,
            first.wind_y,
        ):
            self.assertTrue(math.isfinite(value))

    def test_source_strength_uses_humidity_and_temperature(self) -> None:
        field = _climate(_coastal_ramp(0.00025, 0.1))
        cold_y = _LAYOUT.north_boundaries[-1] + _LAYOUT.widths[3]
        for x, y in ((200, 0), (400, 0), (900, 0), (400, cold_y)):
            with self.subTest(x=x, y=y):
                sample = field.sample(x, y)
                expected = sample.humidity ** 2 - (
                    SOURCE_TEMPERATURE_LOSS * sample.temperature
                )
                expected = min(1.0, max(0.0, expected))
                self.assertAlmostEqual(
                    field.source_strength(x, y), expected, places=12
                )

        # At equal humidity, colder (higher-latitude) air leaves more effective
        # moisture for runoff because evaporative demand is lower.
        warm = field.sample(400, 0)
        cold = field.sample(400, cold_y)
        self.assertAlmostEqual(warm.humidity, cold.humidity, places=12)
        self.assertLess(cold.temperature, warm.temperature)
        self.assertGreater(
            field.source_strength(400, cold_y), field.source_strength(400, 0)
        )

    def test_hydrology_source_lattice_interpolates_exact_nodes(self) -> None:
        field = _climate(_coastal_ramp(0.00025, 0.1))
        # At lattice nodes the hydrology inputs equal the direct climate
        # fields, so the coarse lattice is only an interpolation shortcut.
        for x, y in ((0, 0), (16, 16), (-32, 48), (400, 0)):
            with self.subTest(x=x, y=y):
                self.assertAlmostEqual(
                    field.hydrology_source(x, y),
                    field.source_strength(x, y),
                    places=12,
                )
                self.assertAlmostEqual(
                    field.hydrology_retention(x, y),
                    field.flow_retention(x, y),
                    places=12,
                )

        # Between nodes it is bounded by the four surrounding node values.
        x, y = 200, 8
        value = field.hydrology_source(x, y)
        corners = [
            field.source_strength(192, 0),
            field.source_strength(208, 0),
            field.source_strength(192, 16),
            field.source_strength(208, 16),
        ]
        self.assertGreaterEqual(value, min(corners) - 1e-12)
        self.assertLessEqual(value, max(corners) + 1e-12)

        # A fresh field with an unrelated sample order agrees exactly.
        values = [
            (field.hydrology_source(px, py), field.hydrology_retention(px, py))
            for px, py in ((200, 8), (399, 7), (-17, 260), (640, -32))
        ]
        fresh = _climate(_coastal_ramp(0.00025, 0.1))
        for px, py in ((900, 400), (-60, -60)):
            fresh.hydrology_source(px, py)
        self.assertEqual(
            values,
            [
                (fresh.hydrology_source(px, py), fresh.hydrology_retention(px, py))
                for px, py in ((200, 8), (399, 7), (-17, 260), (640, -32))
            ],
        )

    def test_flow_retention_conserves_wet_regions_and_loses_in_dry_air(self) -> None:
        field = _climate(_coastal_ramp(0.00025, 0.1))
        wet_humidity = field.sample(100, 0).humidity
        dry_humidity = field.sample(2200, 0).humidity
        self.assertGreater(wet_humidity, dry_humidity)
        wet_retention = field.flow_retention(100, 0)
        dry_retention = field.flow_retention(2200, 0)
        self.assertGreater(wet_retention, dry_retention)
        self.assertAlmostEqual(
            wet_retention,
            1.0 - FLOW_RETENTION_DRY_LOSS * (1.0 - wet_humidity),
            places=12,
        )
        self.assertGreaterEqual(wet_retention, 1.0 - FLOW_RETENTION_DRY_LOSS)
        self.assertLessEqual(wet_retention, 1.0)

        fully_wet = _climate(_flat(-1.0, 0.0))
        self.assertAlmostEqual(fully_wet.flow_retention(0, 0), 1.0, places=12)

    def test_climate_has_no_random_or_chunk_dependencies(self) -> None:
        module = importlib.import_module("adventure.terrain.fields.climate")
        for name in ("random", "SeedTree", "Chunk", "ChunkManager"):
            self.assertNotIn(name, vars(module))
        source = inspect.getsource(module)
        self.assertNotIn("import random", source)
        self.assertNotIn("SeedTree", source)
        self.assertNotIn("ChunkManager", source)

    def test_climate_sample_is_frozen_and_slotted(self) -> None:
        sample = _climate(_flat(0.0, 0.0)).sample(0, 0)
        self.assertIsInstance(sample, ClimateSample)
        self.assertFalse(hasattr(sample, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            sample.temperature = 0.5  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            sample.humidity = 0.5  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
