import json
import math
import unittest

from adventure.seeds import seed_value
from adventure.solar import (
    AXIAL_TILT_DEGREES,
    CELLS_PER_SOLAR_HOUR,
    LONGITUDE_PERIOD_CELLS,
    SOLAR_DAY_SECONDS,
    SOLAR_YEAR_DAYS,
    SOLAR_YEAR_SECONDS,
    SolarSnapshot,
    day_length_hours,
    daylight_at,
    daylight_from_elevation,
    format_local_clock,
    local_phase,
    longitude_degrees,
    period_from_elevation,
    season_angle,
    solar_declination,
    sun_elevation,
    sunrise_sunset_local_hours,
)
from adventure.terrain.fields.latitude import LatitudeLayout
from adventure.terrain.root.derive import SeedTree

PAYLOAD_KEYS = {
    "epoch",
    "x",
    "latitudeDegrees",
    "longitudeDegrees",
    "longitudePeriodCells",
    "dayLengthSeconds",
    "phase",
    "localHour",
    "localClock",
    "sunElevation",
    "daylight",
    "period",
    "seasonAngleDegrees",
    "declinationDegrees",
    "dayLengthHours",
    "sunriseLocalHour",
    "sunsetLocalHour",
}

SUMMER_SOLSTICE = SOLAR_YEAR_SECONDS / 4.0
WINTER_SOLSTICE = 3.0 * SOLAR_YEAR_SECONDS / 4.0


def x_at_local_hour(epoch: float, hour: float) -> float:
    """World column whose local solar phase is ``hour`` at ``epoch``."""
    return ((hour / 24.0 - epoch / SOLAR_DAY_SECONDS) % 1.0) * LONGITUDE_PERIOD_CELLS


def seeded_layout(seed: str = "solar-season-test") -> LatitudeLayout:
    return LatitudeLayout.from_seed_tree(SeedTree(seed_value(seed), "terrain-v2"))


class SolarMathTests(unittest.TestCase):
    def test_game_scale_constants(self) -> None:
        self.assertEqual(SOLAR_DAY_SECONDS, 1440.0)
        self.assertEqual(CELLS_PER_SOLAR_HOUR, 1024.0)
        self.assertEqual(LONGITUDE_PERIOD_CELLS, 24 * 1024.0)
        self.assertEqual(CELLS_PER_SOLAR_HOUR * 24.0, LONGITUDE_PERIOD_CELLS)
        self.assertEqual(SOLAR_YEAR_DAYS, 365.2422)
        self.assertEqual(SOLAR_YEAR_SECONDS, SOLAR_DAY_SECONDS * SOLAR_YEAR_DAYS)
        self.assertEqual(AXIAL_TILT_DEGREES, 23.44)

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

    def test_season_angle_and_declination_follow_the_axial_tilt(self) -> None:
        self.assertEqual(season_angle(0), 0.0)
        self.assertAlmostEqual(season_angle(SUMMER_SOLSTICE), math.pi / 2.0)
        self.assertAlmostEqual(season_angle(SOLAR_YEAR_SECONDS / 2.0), math.pi)
        self.assertAlmostEqual(season_angle(WINTER_SOLSTICE), 3.0 * math.pi / 2.0)
        # The season repeats every game year and wraps negative epochs.
        self.assertAlmostEqual(
            season_angle(1234.5), season_angle(1234.5 + SOLAR_YEAR_SECONDS)
        )
        self.assertAlmostEqual(
            season_angle(SOLAR_YEAR_SECONDS / 4.0),
            season_angle(SOLAR_YEAR_SECONDS / 4.0 - SOLAR_YEAR_SECONDS),
        )
        for epoch in (-1.0, 0.0, 1.0, SOLAR_YEAR_SECONDS / 7.0, 45_678.9):
            self.assertGreaterEqual(season_angle(epoch), 0.0)
            self.assertLess(season_angle(epoch), math.tau)

        # epoch 0 is the northern spring equinox; quarter year is the northern
        # summer solstice (positive declination, sun over the north).
        self.assertAlmostEqual(solar_declination(0), 0.0, places=12)
        self.assertAlmostEqual(solar_declination(SUMMER_SOLSTICE), AXIAL_TILT_DEGREES)
        self.assertAlmostEqual(solar_declination(SOLAR_YEAR_SECONDS / 2.0), 0.0, places=9)
        self.assertAlmostEqual(solar_declination(WINTER_SOLSTICE), -AXIAL_TILT_DEGREES)
        self.assertAlmostEqual(
            solar_declination(SUMMER_SOLSTICE + SOLAR_YEAR_SECONDS),
            AXIAL_TILT_DEGREES,
        )
        for step in range(721):
            epoch = SOLAR_YEAR_SECONDS * step / 720.0
            with self.subTest(step=step):
                declination = solar_declination(epoch)
                self.assertLessEqual(abs(declination), AXIAL_TILT_DEGREES + 1e-9)
                expected = math.degrees(
                    math.asin(
                        math.sin(math.radians(AXIAL_TILT_DEGREES))
                        * math.sin(season_angle(epoch))
                    )
                )
                self.assertAlmostEqual(declination, expected, places=12)
        # Declination increases through northern spring toward the solstice.
        previous = solar_declination(0.0)
        for step in range(1, 101):
            value = solar_declination(SUMMER_SOLSTICE * step / 100.0)
            self.assertGreaterEqual(value, previous)
            previous = value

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

    def test_equator_equinox_reproduces_the_longitude_only_elevation(self) -> None:
        # At latitude 0 and declination 0 the geometric hour-angle formula is
        # identical to the previous longitude-only sine curve.
        for phase in (-0.4, -0.1, 0.0, 0.1, 0.25, 0.37, 0.5, 0.75, 0.9, 1.3):
            with self.subTest(phase=phase):
                self.assertAlmostEqual(
                    sun_elevation(phase),
                    math.sin(math.tau * (phase - 0.25)),
                    places=12,
                )
        for step in range(97):
            phase = (step % 96) / 96.0
            # epoch 0 is the spring equinox and the equator is latitude 0, so
            # varying x alone spans every local phase at that same geometry.
            snapshot = SolarSnapshot.sample(0.0, phase * LONGITUDE_PERIOD_CELLS)
            with self.subTest(phase=phase):
                self.assertEqual(snapshot.latitude_degrees, 0.0)
                self.assertAlmostEqual(snapshot.declination_degrees, 0.0, places=9)
                self.assertAlmostEqual(snapshot.phase, phase, places=12)
                old_elevation = math.sin(math.tau * (phase - 0.25))
                self.assertAlmostEqual(snapshot.sun_elevation, old_elevation, places=12)
                self.assertAlmostEqual(
                    snapshot.daylight, daylight_from_elevation(old_elevation), places=12
                )
                self.assertEqual(
                    snapshot.period, period_from_elevation(old_elevation)
                )

    def test_geometric_elevation_uses_latitude_declination_and_hour_angle(self) -> None:
        latitude = 60.0
        declination = 23.44
        for phase in (0.0, 0.1, 0.25, 0.4, 0.5, 0.61, 0.75, 0.9):
            with self.subTest(phase=phase):
                expected = (
                    math.sin(math.radians(latitude))
                    * math.sin(math.radians(declination))
                    + math.cos(math.radians(latitude))
                    * math.cos(math.radians(declination))
                    * math.cos(math.tau * (phase - 0.5))
                )
                self.assertAlmostEqual(
                    sun_elevation(phase, latitude, declination), expected, places=12
                )
        # At local noon the sun is highest; at local midnight it is lowest.
        noon = max(
            (sun_elevation(step / 240.0, latitude, declination) for step in range(240))
        )
        self.assertAlmostEqual(noon, sun_elevation(0.5, latitude, declination), places=12)

    def test_equator_equinox_daylight_window_and_polar_limit(self) -> None:
        self.assertAlmostEqual(day_length_hours(0.0, 0.0), 12.0, places=12)
        self.assertEqual(
            sunrise_sunset_local_hours(0.0, 0.0), (6.0, 18.0)
        )
        equator = SolarSnapshot.sample(0.0, x_at_local_hour(0.0, 12.0), 0.0)
        self.assertAlmostEqual(equator.day_length_hours, 12.0, places=12)
        self.assertAlmostEqual(equator.sunrise_local_hour, 6.0, places=12)
        self.assertAlmostEqual(equator.sunset_local_hour, 18.0, places=12)
        # The horizon crossing is elevation 0, which lies in the twilight band
        # used by daylight/period (that band remains unchanged at +/-0.12).
        dawn = SolarSnapshot.sample(0.0, x_at_local_hour(0.0, 6.0), 0.0)
        self.assertAlmostEqual(dawn.sun_elevation, 0.0, places=12)
        self.assertEqual(dawn.period, "twilight")
        self.assertAlmostEqual(dawn.daylight, 0.5, places=12)
        # The exact pole at an equinox is degenerate; it keeps the 12-hour limit.
        pole = SolarSnapshot.sample(0.0, 0.0, 90.0)
        self.assertAlmostEqual(pole.day_length_hours, 12.0, places=12)
        self.assertAlmostEqual(pole.sunrise_local_hour, 6.0, places=12)
        self.assertAlmostEqual(pole.sunset_local_hour, 18.0, places=12)

    def test_latitude_changes_seasonal_day_length_in_both_hemispheres(self) -> None:
        north = 60.0
        south = -60.0
        north_summer = SolarSnapshot.sample(
            SUMMER_SOLSTICE, x_at_local_hour(SUMMER_SOLSTICE, 12.0), north
        )
        north_winter = SolarSnapshot.sample(
            WINTER_SOLSTICE, x_at_local_hour(WINTER_SOLSTICE, 12.0), north
        )
        south_summer = SolarSnapshot.sample(
            WINTER_SOLSTICE, x_at_local_hour(WINTER_SOLSTICE, 12.0), south
        )
        south_winter = SolarSnapshot.sample(
            SUMMER_SOLSTICE, x_at_local_hour(SUMMER_SOLSTICE, 12.0), south
        )
        for snapshot in (north_summer, north_winter, south_summer, south_winter):
            self.assertEqual(snapshot.local_clock, "12:00")
        # Long northern summer day, short northern winter day.
        self.assertGreater(north_summer.day_length_hours, 18.0)
        self.assertLess(north_winter.day_length_hours, 6.0)
        self.assertAlmostEqual(
            north_summer.day_length_hours + north_winter.day_length_hours, 24.0, places=9
        )
        self.assertGreater(north_summer.day_length_hours, north_winter.day_length_hours)
        # The southern hemisphere is reversed.
        self.assertAlmostEqual(
            south_summer.day_length_hours, north_summer.day_length_hours, places=9
        )
        self.assertAlmostEqual(
            south_winter.day_length_hours, north_winter.day_length_hours, places=9
        )
        self.assertGreater(south_summer.day_length_hours, south_winter.day_length_hours)
        # At the same solstice the north/south daylight hours are complementary.
        self.assertAlmostEqual(
            north_summer.day_length_hours + south_winter.day_length_hours,
            24.0,
            places=9,
        )
        # The sunrise/sunset window matches the day length and is symmetric
        # around local noon; compare it with the horizon-crossing formula.
        expected = 24.0 * math.acos(
            -math.tan(math.radians(north)) * math.tan(math.radians(AXIAL_TILT_DEGREES))
        ) / math.pi
        self.assertAlmostEqual(north_summer.day_length_hours, expected, places=9)
        self.assertAlmostEqual(
            north_summer.sunrise_local_hour,
            12.0 - north_summer.day_length_hours / 2.0,
            places=9,
        )
        self.assertAlmostEqual(
            north_summer.sunset_local_hour,
            12.0 + north_summer.day_length_hours / 2.0,
            places=9,
        )
        self.assertLess(north_summer.sunrise_local_hour, north_winter.sunrise_local_hour)
        # Equator: still 12 hours all year, rising at 06:00 and setting at 18:00.
        for epoch in (0.0, SUMMER_SOLSTICE, SOLAR_YEAR_SECONDS / 2.0):
            equatorial = SolarSnapshot.sample(epoch, x_at_local_hour(epoch, 12.0), 0.0)
            self.assertAlmostEqual(equatorial.day_length_hours, 12.0, places=9)
            self.assertAlmostEqual(equatorial.sunrise_local_hour, 6.0, places=9)
            self.assertAlmostEqual(equatorial.sunset_local_hour, 18.0, places=9)
        # Noon is day in northern summer and keeps the sun above the horizon;
        # at northern winter noon the low sun is only in the twilight band.
        self.assertEqual(north_summer.period, "day")
        self.assertEqual(north_summer.daylight, 1.0)
        self.assertEqual(north_winter.period, "twilight")
        self.assertGreater(north_summer.sun_elevation, north_winter.sun_elevation)

    def test_high_latitude_polar_day_and_night(self) -> None:
        cases = (
            (80.0, SUMMER_SOLSTICE, 24.0, "day", 1.0),
            (80.0, WINTER_SOLSTICE, 0.0, "night", 0.0),
            (-80.0, SUMMER_SOLSTICE, 0.0, "night", 0.0),
            (-80.0, WINTER_SOLSTICE, 24.0, "day", 1.0),
        )
        for latitude, epoch, hours, period, daylight in cases:
            with self.subTest(latitude=latitude, epoch=epoch):
                noon = SolarSnapshot.sample(
                    epoch, x_at_local_hour(epoch, 12.0), latitude
                )
                midnight = noon.sample_at(x_at_local_hour(epoch, 0.0))
                self.assertAlmostEqual(noon.day_length_hours, hours, places=9)
                self.assertIsNone(noon.sunrise_local_hour)
                self.assertIsNone(noon.sunset_local_hour)
                self.assertEqual(noon.period, period)
                self.assertEqual(midnight.period, period)
                self.assertEqual(noon.daylight, daylight)
                self.assertEqual(midnight.daylight, daylight)
        # The exact poles follow the same polar day/night rule.
        self.assertAlmostEqual(
            SolarSnapshot.sample(SUMMER_SOLSTICE, 0.0, 90.0).day_length_hours, 24.0
        )
        self.assertAlmostEqual(
            SolarSnapshot.sample(WINTER_SOLSTICE, 0.0, 90.0).day_length_hours, 0.0
        )
        self.assertIsNone(SolarSnapshot.sample(SUMMER_SOLSTICE, 0.0, 90.0).sunrise_local_hour)

    def test_longitude_still_changes_local_time_at_latitude_and_season(self) -> None:
        epoch = SUMMER_SOLSTICE
        base = SolarSnapshot.sample(epoch, x_at_local_hour(epoch, 0.0), 60.0)
        east = base.sample_at(base.x + 6.0 * CELLS_PER_SOLAR_HOUR)
        self.assertAlmostEqual(
            east.local_hour, (base.local_hour + 6.0) % 24.0, places=9
        )
        self.assertNotEqual(east.local_clock, base.local_clock)
        self.assertNotEqual(east.daylight, base.daylight)
        # Longitude never changes the location's latitude or the season.
        self.assertEqual(east.latitude_degrees, base.latitude_degrees)
        self.assertEqual(east.declination_degrees, base.declination_degrees)
        self.assertEqual(east.day_length_hours, base.day_length_hours)
        self.assertEqual(east.sunrise_local_hour, base.sunrise_local_hour)
        self.assertEqual(east.sunset_local_hour, base.sunset_local_hour)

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
        self.assertEqual(noon.latitude_degrees, 0.0)
        self.assertEqual(noon.local_hour, 12.0)
        self.assertEqual(noon.local_clock, "12:00")
        self.assertEqual(noon.period, "day")
        self.assertEqual(noon.daylight, 1.0)
        self.assertEqual(noon.day_length_seconds, SOLAR_DAY_SECONDS)
        self.assertEqual(noon.longitude_period_cells, LONGITUDE_PERIOD_CELLS)
        self.assertEqual(noon.longitude_degrees, 0.0)
        # At the equator noon, sin(elevation) is cos(declination); epoch 720 is
        # slightly after the spring equinox so declination is a tiny positive.
        self.assertGreater(noon.sun_elevation, 0.99999)
        self.assertAlmostEqual(
            noon.sun_elevation,
            math.cos(math.radians(noon.declination_degrees)),
            places=12,
        )

        east = noon.sample_at(CELLS_PER_SOLAR_HOUR)
        self.assertEqual(east.epoch, noon.epoch)
        self.assertEqual(east.x, CELLS_PER_SOLAR_HOUR)
        self.assertEqual(east.local_clock, "13:00")
        self.assertEqual(east.longitude_degrees, 15.0)
        self.assertEqual(east.daylight, noon.daylight)
        self.assertEqual(east.latitude_degrees, noon.latitude_degrees)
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
        self.assertEqual(later.latitude_degrees, noon.latitude_degrees)
        self.assertEqual(later.local_clock, "13:00")
        self.assertEqual(noon.advance(1.0).local_clock, "12:01")
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(float("nan"), 0)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, True)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, 0, 90.0001)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, 0, -90.0001)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, 0, True)
        with self.assertRaises(ValueError):
            SolarSnapshot.sample(0, 0, float("nan"))
        self.assertEqual(SolarSnapshot.sample(0, 0, 90).latitude_degrees, 90.0)
        self.assertEqual(SolarSnapshot.sample(0, 0, -90).latitude_degrees, -90.0)

    def test_sample_at_keeps_latitude_and_advance_rederives_the_season(self) -> None:
        epoch = SUMMER_SOLSTICE
        base = SolarSnapshot.sample(epoch, 0.0, 60.0)
        self.assertAlmostEqual(base.declination_degrees, AXIAL_TILT_DEGREES)
        self.assertAlmostEqual(base.day_length_hours, 18.4898, places=3)

        other = base.sample_at(5.0 * CELLS_PER_SOLAR_HOUR)
        self.assertEqual(other.epoch, epoch)
        self.assertEqual(other.latitude_degrees, 60.0)
        self.assertEqual(other.declination_degrees, base.declination_degrees)
        self.assertEqual(other.day_length_hours, base.day_length_hours)
        self.assertEqual(other.sunrise_local_hour, base.sunrise_local_hour)
        self.assertEqual(other.sunset_local_hour, base.sunset_local_hour)
        self.assertNotEqual(other.local_hour, base.local_hour)

        # Advancing a quarter year from northern summer reaches autumn: the
        # season is re-derived from the new epoch, while latitude is unchanged.
        autumn = base.advance(SOLAR_YEAR_SECONDS / 4.0)
        self.assertEqual(autumn.epoch, epoch + SOLAR_YEAR_SECONDS / 4.0)
        self.assertEqual(autumn.x, base.x)
        self.assertEqual(autumn.latitude_degrees, 60.0)
        self.assertAlmostEqual(autumn.declination_degrees, 0.0, places=9)
        self.assertAlmostEqual(autumn.day_length_hours, 12.0, places=9)
        self.assertAlmostEqual(autumn.sunrise_local_hour, 6.0, places=9)
        winter = base.advance(SOLAR_YEAR_SECONDS / 2.0)
        self.assertAlmostEqual(winter.declination_degrees, -AXIAL_TILT_DEGREES)
        self.assertLess(winter.day_length_hours, base.day_length_hours)
        self.assertGreater(winter.day_length_hours, 5.0)
        self.assertEqual(base.advance(0.0), base)
        with self.assertRaises(ValueError):
            base.advance(float("nan"))
        with self.assertRaises(ValueError):
            base.advance(True)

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

    def test_latitude_mapping_comes_from_the_seeded_layout(self) -> None:
        layouts = [
            seeded_layout("solar-season-test"),
            seeded_layout("solar-season-other"),
        ]
        for layout in layouts:
            with self.subTest(center=layout.center):
                polar = layout.boundary_distances[3]
                equator = layout.center
                self.assertEqual(layout.latitude_degrees_at(equator), 0.0)
                north = equator - polar / 2.0
                south = equator + polar / 2.0
                self.assertAlmostEqual(layout.latitude_degrees_at(north), 45.0, places=9)
                self.assertAlmostEqual(layout.latitude_degrees_at(south), -45.0, places=9)
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(equator - polar), 90.0, places=9
                )
                self.assertAlmostEqual(
                    layout.latitude_degrees_at(equator + polar), -90.0, places=9
                )
                # Remote lands beyond the polar boundary clamp at the pole.
                self.assertEqual(layout.latitude_degrees_at(equator - 3.0 * polar), 90.0)
                self.assertEqual(layout.latitude_degrees_at(equator + 3.0 * polar), -90.0)
                # A World-compatible snapshot carries that derived latitude and
                # the same location latitude at every longitudes.
                snapshot = SolarSnapshot.sample(
                    0.0, 0.0, layout.latitude_degrees_at(north)
                )
                self.assertAlmostEqual(snapshot.latitude_degrees, 45.0, places=9)
                self.assertEqual(
                    snapshot.sample_at(9.0 * CELLS_PER_SOLAR_HOUR).latitude_degrees,
                    snapshot.latitude_degrees,
                )
        # Different world seeds produce different equator rows and mappings;
        # latitude is seeded, not a fixed latitude independent of the world.
        self.assertNotEqual(layouts[0].center, layouts[1].center)
        self.assertNotEqual(
            layouts[0].latitude_degrees_at(0.0),
            layouts[1].latitude_degrees_at(0.0),
        )

    def test_payload_has_exact_documented_shape_and_round_trips(self) -> None:
        snapshot = SolarSnapshot.sample(123456.75, -2048, 45.3)
        payload = snapshot.to_payload()
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertTrue(all(isinstance(key, str) for key in payload))
        self.assertEqual(payload["x"], -2048)
        self.assertEqual(payload["latitudeDegrees"], 45.3)
        self.assertEqual(payload["localClock"], snapshot.local_clock)
        self.assertEqual(payload["period"], snapshot.period)
        self.assertAlmostEqual(
            payload["declinationDegrees"], snapshot.declination_degrees
        )
        self.assertAlmostEqual(payload["dayLengthHours"], snapshot.day_length_hours)
        self.assertAlmostEqual(
            payload["sunriseLocalHour"], snapshot.sunrise_local_hour
        )
        self.assertAlmostEqual(
            payload["sunsetLocalHour"], snapshot.sunset_local_hour
        )
        json_round_trip = json.loads(json.dumps(payload))
        self.assertEqual(json_round_trip, payload)
        self.assertEqual(SolarSnapshot.from_payload(json_round_trip), snapshot)

        # Polar day has no sunrise/sunset: payload uses JSON null and survives
        # a round trip through from_payload.
        polar = SolarSnapshot.sample(SUMMER_SOLSTICE, -2048, 85.0)
        polar_payload = json.loads(json.dumps(polar.to_payload()))
        self.assertIsNone(polar_payload["sunriseLocalHour"])
        self.assertIsNone(polar_payload["sunsetLocalHour"])
        self.assertAlmostEqual(polar_payload["dayLengthHours"], 24.0, places=9)
        self.assertEqual(SolarSnapshot.from_payload(polar_payload), polar)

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
            ("latitudeDegrees", None),
            ("latitudeDegrees", 1.0),
            ("latitudeDegrees", 91.0),
            ("latitudeDegrees", True),
            ("seasonAngleDegrees", 10.0),
            ("declinationDegrees", 1.0),
            ("dayLengthHours", 13.0),
            ("sunriseLocalHour", 7.0),
            ("sunriseLocalHour", None),
            ("sunsetLocalHour", 19.0),
            ("sunsetLocalHour", float("inf")),
        ):
            broken = dict(payload)
            broken[key] = value
            with self.subTest(key=key):
                self.assertIsNone(SolarSnapshot.from_payload(broken))
        # Unknown extra keys are tolerated; the documented sample wins.
        extra = {**payload, "future": True}
        self.assertEqual(SolarSnapshot.from_payload(extra), snapshot)

        # Polar payloads require null sunrise/sunset and reject numbers.
        polar = SolarSnapshot.sample(SUMMER_SOLSTICE, 0, 85.0).to_payload()
        self.assertEqual(
            SolarSnapshot.from_payload(polar),
            SolarSnapshot.sample(SUMMER_SOLSTICE, 0, 85.0),
        )
        for key in ("sunriseLocalHour", "sunsetLocalHour"):
            broken = dict(polar)
            broken[key] = 6.0
            with self.subTest(polar_key=key):
                self.assertIsNone(SolarSnapshot.from_payload(broken))

    def test_daylight_helper_for_arbitrary_columns(self) -> None:
        self.assertEqual(daylight_at(None, 123), 1.0)
        day = SOLAR_DAY_SECONDS
        snapshot = SolarSnapshot.sample(day * 0.25, 0)  # near sunrise at x=0
        self.assertAlmostEqual(daylight_at(snapshot, 0), 0.5, places=12)
        # Far east is noon; far west is midnight, at this same epoch.
        self.assertEqual(daylight_at(snapshot, CELLS_PER_SOLAR_HOUR * 6), 1.0)
        self.assertEqual(daylight_at(snapshot, -CELLS_PER_SOLAR_HOUR * 6), 0.0)
        self.assertEqual(
            daylight_at(snapshot, CELLS_PER_SOLAR_HOUR * 6),
            snapshot.sample_at(CELLS_PER_SOLAR_HOUR * 6).daylight,
        )
        # A latitude/season-carrying snapshot resamples columns at that same
        # latitude: daylight_at agrees with sample_at for every x.
        high = SolarSnapshot.sample(SUMMER_SOLSTICE, 0, 60.0)
        for x in (-6144.0, 0.0, 3072.0, 12288.0, 24576.0):
            with self.subTest(x=x):
                self.assertEqual(daylight_at(high, x), high.sample_at(x).daylight)
                self.assertEqual(high.sample_at(x).latitude_degrees, 60.0)


if __name__ == "__main__":
    unittest.main()
