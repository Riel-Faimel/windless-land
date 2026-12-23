import json
import math
import unittest

from adventure.solar import (
    CELLS_PER_SOLAR_HOUR,
    LONGITUDE_PERIOD_CELLS,
    SOLAR_DAY_SECONDS,
    SolarSnapshot,
    daylight_at,
    daylight_from_elevation,
    format_local_clock,
    local_phase,
    longitude_degrees,
    period_from_elevation,
    sun_elevation,
)

PAYLOAD_KEYS = {
    "epoch",
    "x",
    "longitudeDegrees",
    "longitudePeriodCells",
    "dayLengthSeconds",
    "phase",
    "localHour",
    "localClock",
    "sunElevation",
    "daylight",
    "period",
}


class SolarMathTests(unittest.TestCase):
    def test_game_scale_constants(self) -> None:
        self.assertEqual(SOLAR_DAY_SECONDS, 1440.0)
        self.assertEqual(CELLS_PER_SOLAR_HOUR, 1024.0)
        self.assertEqual(LONGITUDE_PERIOD_CELLS, 24 * 1024.0)
        self.assertEqual(CELLS_PER_SOLAR_HOUR * 24.0, LONGITUDE_PERIOD_CELLS)

    def test_phase_is_a_pure_longitude_and_epoch_function(self) -> None:
        day = SOLAR_DAY_SECONDS
        self.assertEqual(local_phase(0, 0), 0.0)
        self.assertAlmostEqual(local_phase(day * 0.25, 0), 0.25)
        self.assertAlmostEqual(local_phase(day * 0.5, 0), 0.5)
        self.assertAlmostEqual(local_phase(day * 0.75, 0), 0.75)
        # One macro-region column east is exactly one solar hour later.
        self.assertAlmostEqual(
            local_phase(day * 0.5, CELLS_PER_SOLAR_HOUR),
            0.5 + 1.0 / 24.0,
        )
        # Phase repeats after a full longitude circumference and after a day.
        self.assertAlmostEqual(
            local_phase(123.0, 456.0),
            local_phase(123.0, 456.0 + LONGITUDE_PERIOD_CELLS),
        )
        self.assertAlmostEqual(
            local_phase(123.0, 456.0),
            local_phase(123.0 + SOLAR_DAY_SECONDS, 456.0),
        )
        for epoch, x in ((0, 0), (-17.0, -9000), (1e6, 70000)):
            with self.subTest(epoch=epoch, x=x):
                phase = local_phase(epoch, x)
                self.assertGreaterEqual(phase, 0.0)
                self.assertLess(phase, 1.0)

    def test_longitude_degrees_wraps_to_half_open_circle(self) -> None:
        self.assertEqual(longitude_degrees(0), 0.0)
        self.assertAlmostEqual(longitude_degrees(CELLS_PER_SOLAR_HOUR), 15.0)
        self.assertAlmostEqual(longitude_degrees(LONGITUDE_PERIOD_CELLS), 0.0)
        self.assertAlmostEqual(longitude_degrees(-CELLS_PER_SOLAR_HOUR), 345.0)
        self.assertAlmostEqual(
            longitude_degrees(2 * LONGITUDE_PERIOD_CELLS + CELLS_PER_SOLAR_HOUR),
            15.0,
        )
        for x in (-1e7, -1, 0, 1, 1024, 24575.5, 1e7):
            with self.subTest(x=x):
                value = longitude_degrees(x)
                self.assertGreaterEqual(value, 0.0)
                self.assertLess(value, 360.0)

    def test_sun_elevation_and_smooth_daylight_band(self) -> None:
        day = SOLAR_DAY_SECONDS
        for phase, expected in ((0.0, -1.0), (0.25, 0.0), (0.5, 1.0), (0.75, 0.0)):
            with self.subTest(phase=phase):
                self.assertAlmostEqual(sun_elevation(phase), expected, places=12)
        self.assertAlmostEqual(sun_elevation(0.25 + 0.1), -sun_elevation(0.25 - 0.1))

        self.assertEqual(daylight_from_elevation(-0.12), 0.0)
        self.assertEqual(daylight_from_elevation(-2.0), 0.0)
        self.assertEqual(daylight_from_elevation(0.0), 0.5)
        self.assertEqual(daylight_from_elevation(0.12), 1.0)
        self.assertEqual(daylight_from_elevation(2.0), 1.0)
        previous = -1.0
        for step in range(121):
            elevation = -0.12 + step * (0.24 / 120)
            value = daylight_from_elevation(elevation)
            self.assertGreaterEqual(value, previous)
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)
            previous = value

        self.assertEqual(period_from_elevation(-0.1201), "night")
        self.assertEqual(period_from_elevation(-0.12), "night")
        self.assertEqual(period_from_elevation(0.0), "twilight")
        self.assertEqual(period_from_elevation(0.12), "day")
        self.assertEqual(period_from_elevation(0.1201), "day")
        # A midnight sample is fully night; a noon sample is fully day.
        self.assertEqual(SolarSnapshot.sample(0, 0).period, "night")
        self.assertEqual(SolarSnapshot.sample(day * 0.5, 0).period, "day")
        # Just after sunrise is in the smooth twilight band, not yet full day.
        dawn = SolarSnapshot.sample(day * (0.25 + 0.0005), 0)
        self.assertEqual(dawn.period, "twilight")
        self.assertTrue(0.0 < dawn.daylight < 1.0)

    def test_local_clock_floors_to_minute_and_stays_24h(self) -> None:
        self.assertEqual(format_local_clock(0.0), "00:00")
        self.assertEqual(format_local_clock(12.0), "12:00")
        self.assertEqual(format_local_clock(12.999), "12:59")
        self.assertEqual(format_local_clock(23.9999), "23:59")
        self.assertEqual(format_local_clock(24.0), "00:00")
        self.assertEqual(format_local_clock(-0.01), "23:59")
        snapshot = SolarSnapshot.sample(
            (1439.9 / 1440.0) * SOLAR_DAY_SECONDS, 0
        )
        self.assertEqual(snapshot.local_clock, "23:59")
        self.assertGreaterEqual(snapshot.local_hour, 23.0)
        self.assertLess(snapshot.local_hour, 24.0)


class SolarSnapshotTests(unittest.TestCase):
    def test_sample_properties_and_resampling(self) -> None:
        day = SOLAR_DAY_SECONDS
        noon = SolarSnapshot.sample(day * 0.5, 0)
        self.assertEqual(noon.epoch, day * 0.5)
        self.assertEqual(noon.x, 0)
        self.assertEqual(noon.local_hour, 12.0)
        self.assertEqual(noon.local_clock, "12:00")
        self.assertEqual(noon.period, "day")
        self.assertEqual(noon.daylight, 1.0)
        self.assertEqual(noon.day_length_seconds, SOLAR_DAY_SECONDS)
        self.assertEqual(noon.longitude_period_cells, LONGITUDE_PERIOD_CELLS)
        self.assertEqual(noon.longitude_degrees, 0.0)
        self.assertAlmostEqual(noon.sun_elevation, 1.0)

        east = noon.sample_at(CELLS_PER_SOLAR_HOUR)
        self.assertEqual(east.epoch, noon.epoch)
        self.assertEqual(east.x, CELLS_PER_SOLAR_HOUR)
        self.assertEqual(east.local_clock, "13:00")
        self.assertEqual(east.longitude_degrees, 15.0)
        self.assertEqual(east.daylight, noon.daylight)
        west = noon.sample_at(-6 * CELLS_PER_SOLAR_HOUR)
        self.assertEqual(west.local_clock, "06:00")
        self.assertEqual(west.period, "twilight")
        self.assertLess(west.daylight, noon.daylight)

        wrapped = noon.sample_at(LONGITUDE_PERIOD_CELLS)
        self.assertEqual(wrapped.local_clock, noon.local_clock)
        self.assertEqual(wrapped.period, noon.period)
        self.assertAlmostEqual(wrapped.daylight, noon.daylight)
        self.assertEqual(wrapped.longitude_degrees, 0.0)

        later = noon.advance(60.0)
        self.assertEqual(later.epoch, noon.epoch + 60.0)
        self.assertEqual(later.x, noon.x)
        self.assertEqual(later.local_clock, "13:00")
        self.assertEqual(noon.advance(1.0).local_clock, "12:01")
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(float("nan"), 0)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, True)

    def test_two_longitudes_same_epoch_have_different_local_conditions(self) -> None:
        # 00:00 at x=0; +6 hours of longitude (6144 cells) is local 06:00.
        midnight_west = SolarSnapshot.sample(0, 0)
        dawn_east = SolarSnapshot.sample(0, CELLS_PER_SOLAR_HOUR * 6)
        self.assertEqual(midnight_west.local_clock, "00:00")
        self.assertEqual(dawn_east.local_clock, "06:00")
        self.assertEqual(midnight_west.period, "night")
        self.assertEqual(dawn_east.period, "twilight")
        self.assertLess(midnight_west.daylight, dawn_east.daylight)
        # Far enough east is noon while x=0 is midnight.
        noon_east = SolarSnapshot.sample(0, CELLS_PER_SOLAR_HOUR * 12)
        self.assertEqual(noon_east.local_clock, "12:00")
        self.assertEqual(noon_east.daylight, 1.0)

    def test_payload_has_exact_documented_shape_and_round_trips(self) -> None:
        snapshot = SolarSnapshot.sample(123456.75, -2048)
        payload = snapshot.to_payload()
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertTrue(all(isinstance(key, str) for key in payload))
        self.assertEqual(payload["x"], -2048)
        self.assertEqual(payload["localClock"], snapshot.local_clock)
        self.assertEqual(payload["period"], snapshot.period)
        json_round_trip = json.loads(json.dumps(payload))
        self.assertEqual(json_round_trip, payload)
        self.assertEqual(SolarSnapshot.from_payload(json_round_trip), snapshot)

    def test_from_payload_is_robust_to_absent_or_invalid_data(self) -> None:
        snapshot = SolarSnapshot.sample(0, 0)
        payload = snapshot.to_payload()
        for invalid in (None, [], "solar", 42, {}, {**payload, "phase": "x"}):
            with self.subTest(invalid=invalid):
                self.assertIsNone(SolarSnapshot.from_payload(invalid))
        for missing in PAYLOAD_KEYS:
            broken = dict(payload)
            broken.pop(missing)
            with self.subTest(missing=missing):
                self.assertIsNone(SolarSnapshot.from_payload(broken))
        for key, value in (
            ("phase", 0.5),
            ("localHour", 3.0),
            ("localClock", "23:59"),
            ("sunElevation", 0.9),
            ("daylight", 0.9),
            ("period", "day"),
            ("longitudeDegrees", 15.0),
            ("longitudePeriodCells", 1000.0),
            ("dayLengthSeconds", 1000.0),
            ("epoch", float("nan")),
            ("x", True),
        ):
            broken = dict(payload)
            broken[key] = value
            with self.subTest(key=key):
                self.assertIsNone(SolarSnapshot.from_payload(broken))
        # Unknown extra keys are tolerated; the documented sample wins.
        extra = {**payload, "future": True}
        self.assertEqual(SolarSnapshot.from_payload(extra), snapshot)

    def test_daylight_helper_for_arbitrary_columns(self) -> None:
        self.assertEqual(daylight_at(None, 123), 1.0)
        day = SOLAR_DAY_SECONDS
        snapshot = SolarSnapshot.sample(day * 0.25, 0)  # sunrise at x=0
        self.assertEqual(daylight_at(snapshot, 0), 0.5)
        # Far east is noon; far west is midnight, at this same epoch.
        self.assertEqual(daylight_at(snapshot, CELLS_PER_SOLAR_HOUR * 6), 1.0)
        self.assertEqual(daylight_at(snapshot, -CELLS_PER_SOLAR_HOUR * 6), 0.0)
        self.assertEqual(
            daylight_at(snapshot, CELLS_PER_SOLAR_HOUR * 6),
            snapshot.sample_at(CELLS_PER_SOLAR_HOUR * 6).daylight,
        )


if __name__ == "__main__":
    unittest.main()
