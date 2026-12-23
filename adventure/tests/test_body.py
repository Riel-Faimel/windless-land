"""Tests for per-actor body needs, hidden health and the flu condition."""

from __future__ import annotations

import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from adventure.actors import Actor
from adventure.body import (
    AWAKE_SLEEP_DEBT_PER_HOUR,
    BodyEnvironment,
    BodyState,
    BodyStore,
    COLD_COOLING_C_PER_HOUR,
    DAMP_COOLING_C_PER_HOUR,
    ENERGY_DECAY_PER_DAY,
    FEVER_HYDRATION_LOSS_PER_C_PER_DAY,
    FEVER_HYDRATION_THRESHOLD_C,
    FLU_FEBRILE_CHANCE,
    FLU_FEBRILE_SYMPTOMS,
    FLU_EXPOSURE_THRESHOLD,
    FLU_FEVER_TARGET_C,
    FLU_INCUBATION_DAYS,
    FLU_NAME,
    FLU_NONFEBRILE_SYMPTOMS,
    FLU_RECOVERING_DAYS,
    FLU_RESIDUAL_WINDOW_DAYS,
    FLU_SYMPTOMATIC_DAYS,
    GAME_DAY_SECONDS,
    GAME_HOUR_SECONDS,
    HYPERTHERMIA_STRAIN_THRESHOLD_C,
    HYPOTHERMIA_MILD_LIMIT_C,
    HYPOTHERMIA_MODERATE_LIMIT_C,
    HYPOTHERMIA_STRAIN_PER_DAY,
    HYPOTHERMIA_THRESHOLD_C,
    HYDRATION_DECAY_PER_DAY,
    NEED_KEYS,
    NORMAL_BODY_TEMPERATURE_C,
    RESERVE_DRAIN_PER_DAY,
    RESERVE_DRAIN_SATIETY_THRESHOLD,
    RESERVE_MAX,
    RESERVE_REFILL_PER_DAY,
    RESERVE_REFILL_SATIETY_THRESHOLD,
    SHIVERING_STOPS_C,
    SLEEP_DEBT_CLEAR_PER_HOUR,
    SLEEP_DEBT_DROWSY_HOURS,
    SLEEP_DEBT_MAX_HOURS,
    SLEEP_DEBT_SEVERE_HOURS,
    SLEEP_ENERGY_DECAY_MULTIPLIER,
    SLEEP_ENERGY_RECOVERY_PER_HOUR,
    SLEEP_MIN_GAME_HOURS,
    SNOW_EXTRA_COOLING_C_PER_HOUR,
    STARVATION_STRAIN_PER_DAY,
    WARM_REWARM_C_PER_HOUR,
    WET_COOLING_C_PER_HOUR,
    effective_move_steps,
    flu_symptoms,
    hypothermia_stage,
    move_effort_multiplier,
    sleep_quality,
)
from adventure.errors import SaveError, WorldError
from adventure.tests._save import read_save_payload, write_save_payload
from adventure.world import SAVE_FORMAT, World

DAY = GAME_DAY_SECONDS
HOUR = GAME_HOUR_SECONDS


def _store(seed: str = "body-test") -> BodyStore:
    """BodyStore whose infection rolls never develop into flu."""
    store = BodyStore(seed=seed, rng_factory=lambda key: _NoInfectionRandom())
    store.ensure(["a"])
    return store


def _anchor(store: BodyStore, actor_id: str, environment: BodyEnvironment, clock: float = 0.0) -> float:
    store.advance(clock, [actor_id], {actor_id: environment})
    return clock


def _run_hours(
    store: BodyStore,
    actor_id: str,
    clock: float,
    hours: int,
    environment: BodyEnvironment,
    *,
    each_hour=None,
) -> float:
    """Advance one game hour at a time from an already established anchor."""
    for _ in range(hours):
        if each_hour is not None:
            each_hour(store.require(actor_id))
        clock += HOUR
        store.advance(clock, [actor_id], {actor_id: environment})
    return clock


def _contains_key(value: object, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_contains_key(item, key) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_key(item, key) for item in value)
    return False


class _NoInfectionRandom:
    """Injected RNG that always fails the flu infection roll."""

    def random(self) -> float:
        return 0.99

    def uniform(self, low: float, high: float) -> float:
        raise AssertionError("uniform() must not be called for a failed roll")

    def getrandbits(self, bits: int) -> int:
        raise AssertionError("getrandbits() must not be called for a failed roll")


class BodyStateTests(unittest.TestCase):
    def test_initial_public_shape_has_five_needs_and_no_health(self) -> None:
        body = BodyState()
        payload = body.public_payload()
        self.assertEqual(set(payload), {"needs", "conditions", "symptoms"})
        self.assertEqual(set(payload["needs"]), set(NEED_KEYS))
        self.assertEqual(
            payload["needs"],
            {
                "hydration": 100.0,
                "nutrition": 100.0,
                "bodyTemperatureC": 36.5,
                "energy": 100.0,
                "morale": 100.0,
            },
        )
        self.assertEqual(payload["conditions"], [])
        self.assertEqual(payload["symptoms"], [])
        self.assertEqual(body.health, 100.0)
        self.assertFalse(body.downed)
        self.assertFalse(_contains_key(payload, "health"))

    def test_effects_are_clamped_deltas(self) -> None:
        store = BodyStore()
        store.ensure(["a"])
        self.assertTrue(
            store.apply_effects("a", hydration=-20, morale=-5, energy=10, nutrition=-10)
        )
        body = store.require("a")
        self.assertAlmostEqual(body.hydration, 80.0)
        self.assertAlmostEqual(body.morale, 95.0)
        self.assertAlmostEqual(body.energy, 100.0)  # already at max
        self.assertAlmostEqual(body.nutrition, 90.0)
        self.assertTrue(store.apply_effects("a", hydration=-1000, temperature_delta=-100))
        self.assertEqual(body.hydration, 0.0)
        self.assertEqual(body.body_temperature_c, 25.0)
        self.assertTrue(
            store.apply_effects(
                "a",
                hydration=1000,
                nutrition=1000,
                morale=1000,
                energy=1000,
                temperature_delta=1000,
            )
        )
        self.assertEqual(body.hydration, 100.0)
        self.assertEqual(body.nutrition, 100.0)
        self.assertEqual(body.morale, 100.0)
        self.assertEqual(body.energy, 100.0)
        self.assertEqual(body.body_temperature_c, 45.0)
        # A saturated delta is not a change and must be reported as such.
        self.assertFalse(store.apply_effects("a", hydration=10, energy=10))

    def test_store_advance_uses_only_active_time(self) -> None:
        store = BodyStore(seed="clock-test")
        store.ensure(["a"])
        self.assertEqual(store.advance(1000.0, ["a"]), 0)  # anchor only
        self.assertEqual(store.advance(1000.0 + DAY, ["a"]), 1)
        body = store.require("a")
        self.assertAlmostEqual(body.hydration, 50.0)
        self.assertAlmostEqual(body.nutrition, 75.0)
        frozen = body.signature()

        # Hidden/offline: no values change, anchor is cleared.
        self.assertEqual(store.advance(1000.0 + 100.0 * DAY, []), 0)
        self.assertIsNone(body.anchor)
        self.assertEqual(body.signature(), frozen)
        self.assertEqual(store.advance(1000.0 + 200.0 * DAY, ["b"]), 0)
        self.assertEqual(body.signature(), frozen)

        # Reappearance: the first tick only establishes a new anchor.
        self.assertEqual(store.advance(1000.0 + 300.0 * DAY, ["a"]), 0)
        self.assertEqual(body.signature(), frozen)
        self.assertEqual(store.advance(1000.0 + 300.0 * DAY + 1.0, ["a"]), 1)
        self.assertAlmostEqual(body.hydration, 50.0 - 50.0 / DAY)
        # A backward clock never rolls the body back.
        self.assertEqual(store.advance(1000.0, ["a"]), 0)
        self.assertAlmostEqual(body.hydration, 50.0 - 50.0 / DAY)

    def test_snow_tundra_and_wet_terrain_change_the_body(self) -> None:
        store = BodyStore()
        ids = ("mild", "snow", "tundra", "wet", "damp", "bank")
        store.ensure(ids)
        environments = {
            "mild": BodyEnvironment.from_terrain_key("grass"),
            "snow": BodyEnvironment.from_terrain_key("snow"),
            "tundra": BodyEnvironment.from_terrain_key("tundra"),
            "wet": BodyEnvironment.from_terrain_key("stream"),
            "damp": BodyEnvironment.from_terrain_key("wetland"),
            "bank": BodyEnvironment.from_terrain_key("riverbank"),
        }
        self.assertTrue(environments["snow"].cold and environments["snow"].snow)
        self.assertTrue(environments["tundra"].cold and not environments["tundra"].snow)
        self.assertTrue(environments["wet"].wet)
        # v1.1 tightened wet tagging: riverbank is dry, wetland only damp.
        self.assertFalse(environments["bank"].wet or environments["bank"].damp)
        self.assertFalse(environments["damp"].wet)
        self.assertTrue(environments["damp"].damp)
        self.assertFalse(environments["mild"].cold or environments["mild"].wet)
        store.advance(0.0, ids, environments)
        self.assertEqual(store.advance(DAY, ids, environments), 6)
        mild = store.require("mild")
        snow = store.require("snow")
        tundra = store.require("tundra")
        wet = store.require("wet")
        damp = store.require("damp")
        bank = store.require("bank")
        self.assertAlmostEqual(mild.body_temperature_c, 36.5)
        self.assertLess(snow.body_temperature_c, 35.0)  # hypothermia range
        self.assertLess(tundra.body_temperature_c, mild.body_temperature_c)
        self.assertGreater(tundra.body_temperature_c, snow.body_temperature_c)
        self.assertLess(wet.body_temperature_c, tundra.body_temperature_c)
        self.assertLess(damp.body_temperature_c, mild.body_temperature_c)
        self.assertLess(snow.health, mild.health)
        self.assertLess(wet.hydration, mild.hydration)
        self.assertLess(damp.hydration, mild.hydration)
        self.assertGreater(damp.hydration, wet.hydration)
        self.assertEqual(bank.hydration, mild.hydration)
        self.assertEqual(mild.health, 100.0)

    def test_hunger_two_layer_timeline_satiety_fast_reserve_slow(self) -> None:
        store = _store("hunger-timeline")
        body = store.require("a")
        mild = BodyEnvironment.from_terrain_key("grass")
        clock = _anchor(store, "a", mild)
        marks: dict[str, object] = {}
        while not body.downed and clock < 60.0 * DAY:
            body.hydration = 100.0  # drink water freely, never eat
            clock += HOUR
            store.advance(clock, ["a"], {"a": mild})
            day = clock / DAY
            if "day2" not in marks and day >= 2.0 - 1e-9:
                marks["day2"] = (body.nutrition, body.reserve, body.health)
            if "day4" not in marks and day >= 4.0 - 1e-9:
                marks["day4"] = (body.nutrition, body.reserve, body.health)
            if "day10" not in marks and day >= 10.0 - 1e-9:
                marks["day10"] = body.health
            if "half_reserve_day" not in marks and body.reserve <= 50.0:
                marks["half_reserve_day"] = day
            if "first_strain" not in marks and body.strain > 0.0:
                marks["first_strain"] = (day, body.reserve, body.health)
        downed_day = clock / DAY

        day2 = marks["day2"]
        self.assertAlmostEqual(day2[0], 50.0, delta=0.5)  # satiety falls in days
        self.assertEqual(day2[1], RESERVE_MAX)  # reserve has not started
        self.assertEqual(day2[2], 100.0)
        day4 = marks["day4"]
        self.assertEqual(day4[0], 0.0)
        self.assertLess(day4[1], RESERVE_MAX)
        self.assertGreater(day4[1], 85.0)
        self.assertEqual(day4[2], 100.0)  # hungry but not yet harmed
        self.assertEqual(marks["day10"], 100.0)
        self.assertGreater(marks["half_reserve_day"], 10.0)
        self.assertLess(marks["half_reserve_day"], 25.0)
        first_day, first_reserve, first_health = marks["first_strain"]
        self.assertEqual(first_reserve, 0.0)  # strain only once reserve is gone
        self.assertGreater(first_health, 95.0)
        self.assertGreater(first_day, 25.0)
        self.assertGreaterEqual(downed_day, 28.0)  # 4 game weeks
        self.assertLessEqual(downed_day, 42.0)  # 6 game weeks
        self.assertTrue(body.downed)

    def test_reserve_refills_only_from_surplus_and_drains_only_when_low(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        store = _store("reserve-refill")
        body = store.require("a")
        body.reserve = 40.0
        clock = _anchor(store, "a", mild)

        def keep_full(target: BodyState) -> None:
            target.hydration = 100.0
            target.nutrition = 100.0

        clock = _run_hours(store, "a", clock, 24, mild, each_hour=keep_full)
        self.assertAlmostEqual(
            body.reserve, 40.0 + RESERVE_REFILL_PER_DAY, delta=0.1
        )

        def keep_middle(target: BodyState) -> None:
            target.hydration = 100.0
            target.nutrition = 45.0

        reserve_before = body.reserve
        clock = _run_hours(store, "a", clock, 24, mild, each_hour=keep_middle)
        self.assertAlmostEqual(body.reserve, reserve_before, delta=0.05)

        def keep_low(target: BodyState) -> None:
            target.hydration = 100.0
            target.nutrition = 10.0

        reserve_before = body.reserve
        clock = _run_hours(store, "a", clock, 24, mild, each_hour=keep_low)
        self.assertAlmostEqual(
            body.reserve, reserve_before - RESERVE_DRAIN_PER_DAY, delta=0.1
        )
        self.assertLess(
            RESERVE_DRAIN_SATIETY_THRESHOLD, RESERVE_REFILL_SATIETY_THRESHOLD
        )

    def test_low_satiety_alone_does_not_damage_health_until_reserve_depleted(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        store = _store("starvation-threshold")
        body = store.require("a")
        body.nutrition = 0.0
        body.reserve = 50.0
        clock = _anchor(store, "a", mild)
        clock += DAY
        store.advance(clock, ["a"], {"a": mild})
        self.assertEqual(body.health, 100.0)
        self.assertEqual(body.strain, 0.0)
        self.assertAlmostEqual(
            body.reserve, 50.0 - RESERVE_DRAIN_PER_DAY, delta=0.1
        )
        self.assertEqual(body.nutrition, 0.0)

        body.reserve = 0.0
        body.hydration = 100.0
        clock += DAY
        store.advance(clock, ["a"], {"a": mild})
        self.assertAlmostEqual(body.strain, STARVATION_STRAIN_PER_DAY, delta=0.01)
        self.assertLess(body.health, 100.0)

    def test_sleep_quality_is_computed_from_the_environment(self) -> None:
        grass = BodyEnvironment.from_terrain_key("grass")
        riverbank = BodyEnvironment.from_terrain_key("riverbank")
        wetland = BodyEnvironment.from_terrain_key("wetland")
        snow = BodyEnvironment.from_terrain_key("snow")
        tundra = BodyEnvironment.from_terrain_key("tundra")
        stream = BodyEnvironment.from_terrain_key("stream")
        self.assertFalse(riverbank.wet or riverbank.damp or riverbank.snow)
        self.assertFalse(wetland.wet)
        self.assertTrue(wetland.damp)
        self.assertTrue(stream.wet and not stream.damp)
        self.assertAlmostEqual(sleep_quality(grass), 1.0)
        self.assertAlmostEqual(sleep_quality(riverbank), 1.0)
        self.assertLess(sleep_quality(wetland), sleep_quality(riverbank))
        self.assertLess(sleep_quality(tundra), 1.0)
        self.assertLess(sleep_quality(snow), sleep_quality(tundra))
        self.assertLess(sleep_quality(stream), sleep_quality(tundra))
        self.assertGreater(
            sleep_quality(replace(snow, warm=True)), sleep_quality(snow)
        )
        self.assertAlmostEqual(sleep_quality(replace(grass, warm=True)), 1.0)

    def test_sleep_debt_grows_awake_and_clears_by_quality(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        snow = BodyEnvironment.from_terrain_key("snow")
        store = _store("sleep-debt")
        body = store.require("a")
        clock = _anchor(store, "a", mild)
        clock = _run_hours(store, "a", clock, 16, mild)
        self.assertAlmostEqual(body.sleep_debt, 8.0, delta=0.02)
        self.assertAlmostEqual(
            body.sleep_debt, 16.0 * AWAKE_SLEEP_DEBT_PER_HOUR
        )
        # More awake time caps debt at 24 h.
        clock = _run_hours(store, "a", clock, 40, mild)
        self.assertEqual(body.sleep_debt, SLEEP_DEBT_MAX_HOURS)

        # Good-quality sleep clears the typical 16h-awake debt in 8 hours.
        body.hydration = 100.0
        body.sleep_debt = 8.0
        body.sleeping = True
        clock = _run_hours(store, "a", clock, 8, mild)
        self.assertAlmostEqual(body.sleep_debt, 0.0, places=3)
        self.assertAlmostEqual(
            body.sleep_debt, 8.0 - 8.0 * SLEEP_DEBT_CLEAR_PER_HOUR
        )
        # Sleeping itself does not pause the body tick.
        self.assertLess(body.hydration, 100.0)

        # Snow (quality 0.30) clears much more slowly and keeps cooling.
        body.hydration = 100.0
        body.body_temperature_c = NORMAL_BODY_TEMPERATURE_C
        body.sleep_debt = 8.0
        body.sleeping = True
        clock = _run_hours(store, "a", clock, 8, snow)
        self.assertAlmostEqual(
            body.sleep_debt,
            8.0 - 8.0 * sleep_quality(snow),
            delta=0.05,
        )
        self.assertGreater(body.sleep_debt, 5.0)
        self.assertLess(body.body_temperature_c, NORMAL_BODY_TEMPERATURE_C)

    def test_high_sleep_debt_drowsiness_and_lower_energy_recovery(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        fresh = BodyState()
        tired = BodyState(sleep_debt=SLEEP_DEBT_DROWSY_HOURS)
        self.assertNotIn("困倦", fresh.symptoms())
        self.assertIn("困倦", tired.symptoms())
        self.assertNotIn("昏昏欲睡", tired.symptoms())
        tired.sleep_debt = SLEEP_DEBT_SEVERE_HOURS
        self.assertIn("昏昏欲睡", tired.symptoms())
        self.assertFalse(hasattr(fresh, "attention"))

        store = BodyStore()
        store.ensure(["fresh", "tired"])
        for actor_id in ("fresh", "tired"):
            body = store.require(actor_id)
            body.energy = 50.0
            body.sleep_debt = 24.0 if actor_id == "tired" else 0.0
        environments = {"fresh": mild, "tired": mild}
        store.advance(0.0, ["fresh", "tired"], environments)
        store.advance(HOUR, ["fresh", "tired"], environments)
        fresh_body = store.require("fresh")
        tired_body = store.require("tired")
        self.assertGreater(fresh_body.energy, tired_body.energy)

        # A fully tired actor's recovery ceiling is 100 - 25 = 75, so energy
        # already above that ceiling cannot recover upward.
        for actor_id in ("fresh", "tired"):
            store.require(actor_id).energy = 90.0
        store.advance(2.0 * HOUR, ["fresh", "tired"], environments)
        self.assertAlmostEqual(tired_body.energy, 90.0, places=3)
        self.assertGreater(fresh_body.energy, 90.0)

    def test_sleep_energy_recovery_is_strong_and_ignores_low_health(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        resting = replace(mild, resting=True)
        ids = (
            "sleep_full",
            "sleep_weak",
            "rest_full",
            "rest_weak",
            "awake_full",
            "awake_weak",
        )
        store = BodyStore()
        store.ensure(ids)
        environments = {}
        for actor_id in ids:
            body = store.require(actor_id)
            body.energy = 0.0
            body.hydration = 100.0
            body.nutrition = 100.0
            if actor_id.startswith("sleep"):
                body.sleeping = True
            environments[actor_id] = (
                resting if actor_id.startswith("rest") else mild
            )
            if actor_id.endswith("weak"):
                body.strain = 90.0
        store.advance(0.0, ids, environments)
        store.advance(SLEEP_MIN_GAME_HOURS * HOUR, ids, environments)
        sleep_full = store.require("sleep_full")
        sleep_weak = store.require("sleep_weak")
        rest_full = store.require("rest_full")
        rest_weak = store.require("rest_weak")
        awake_full = store.require("awake_full")
        awake_weak = store.require("awake_weak")
        # Four hours of good sleep restores 0 -> 100 even at low hidden health.
        self.assertEqual(sleep_full.energy, 100.0)
        self.assertEqual(sleep_weak.energy, 100.0)
        self.assertEqual(sleep_full.sleep_elapsed, SLEEP_MIN_GAME_HOURS)
        self.assertEqual(sleep_weak.sleep_elapsed, SLEEP_MIN_GAME_HOURS)
        self.assertLess(sleep_weak.health, 50.0)
        self.assertGreater(sleep_full.health, sleep_weak.health)
        # Awake and campfire-rest recovery still use the health multiplier and
        # the REST_ENERGY_RECOVERY_MULTIPLIER (2.0), so they are weaker.
        self.assertGreater(awake_full.energy, awake_weak.energy)
        self.assertGreater(rest_full.energy, awake_full.energy)
        self.assertGreater(rest_full.energy, rest_weak.energy)
        self.assertLess(rest_full.energy, sleep_full.energy)

    def test_sleep_energy_recovery_scales_with_quality(self) -> None:
        snow = BodyEnvironment.from_terrain_key("snow")
        warm_snow = replace(snow, warm=True)
        self.assertAlmostEqual(sleep_quality(warm_snow), 0.70)
        store = BodyStore()
        store.ensure(["a"])
        body = store.require("a")
        body.energy = 0.0
        body.sleeping = True
        environments = {"a": warm_snow}
        store.advance(0.0, ["a"], environments)
        store.advance(SLEEP_MIN_GAME_HOURS * HOUR, ["a"], environments)
        expected_hourly = (
            SLEEP_ENERGY_RECOVERY_PER_HOUR * sleep_quality(warm_snow)
            - ENERGY_DECAY_PER_DAY * SLEEP_ENERGY_DECAY_MULTIPLIER / 24.0
        )
        self.assertAlmostEqual(
            body.energy, expected_hourly * SLEEP_MIN_GAME_HOURS, places=2
        )
        self.assertGreater(body.energy, 80.0)
        self.assertLess(body.energy, 90.0)
        self.assertAlmostEqual(body.sleep_elapsed, 4.0)
        # Snow + campfire (quality 0.70) reaches the 100 energy cap in ~5 h.
        store.advance(5.0 * HOUR, ["a"], environments)
        self.assertEqual(body.energy, 100.0)
        self.assertAlmostEqual(body.sleep_elapsed, 5.0)

    def test_cold_exposure_cools_core_temperature_directionally(self) -> None:
        expected_drop = {
            "grass": 0.0,
            "tundra": COLD_COOLING_C_PER_HOUR,
            "snow": COLD_COOLING_C_PER_HOUR + SNOW_EXTRA_COOLING_C_PER_HOUR,
            "stream": WET_COOLING_C_PER_HOUR,
            "wetland": DAMP_COOLING_C_PER_HOUR,
        }
        environments = {
            key: BodyEnvironment.from_terrain_key(
                "grass" if key == "grass" else key
            )
            for key in expected_drop
        }
        store = BodyStore()
        ids = tuple(expected_drop)
        store.ensure(ids)
        store.advance(0.0, ids, environments)
        store.advance(HOUR, ids, environments)
        for key, drop in expected_drop.items():
            with self.subTest(terrain=key):
                self.assertAlmostEqual(
                    store.require(key).body_temperature_c,
                    NORMAL_BODY_TEMPERATURE_C - drop,
                    places=3,
                )
        tundra = store.require("tundra")
        snow = store.require("snow")
        stream = store.require("stream")
        wetland = store.require("wetland")
        self.assertLess(snow.body_temperature_c, tundra.body_temperature_c)
        self.assertLess(stream.body_temperature_c, tundra.body_temperature_c)
        self.assertGreater(wetland.body_temperature_c, tundra.body_temperature_c)

    def test_hypothermia_stages_symptoms_and_penalty_escalation(self) -> None:
        self.assertIsNone(hypothermia_stage(HYPOTHERMIA_THRESHOLD_C))
        self.assertEqual(hypothermia_stage(34.9), "mild")
        self.assertEqual(hypothermia_stage(HYPOTHERMIA_MILD_LIMIT_C), "moderate")
        self.assertEqual(hypothermia_stage(HYPOTHERMIA_MODERATE_LIMIT_C), "moderate")
        self.assertEqual(hypothermia_stage(27.99), "severe")

        mild_symptoms = BodyState(body_temperature_c=34.0).symptoms()
        self.assertIn("体温过低", mild_symptoms)
        self.assertIn("寒战", mild_symptoms)
        moderate = BodyState(body_temperature_c=30.0).symptoms()
        self.assertIn("四肢僵硬", moderate)
        self.assertIn("停止颤抖", moderate)
        self.assertNotIn("寒战", moderate)
        self.assertNotIn("呼吸微弱", moderate)
        shivering = BodyState(body_temperature_c=31.5).symptoms()
        self.assertIn("寒战", shivering)
        self.assertNotIn("停止颤抖", shivering)
        severe = BodyState(body_temperature_c=27.0).symptoms()
        self.assertIn("意识模糊", severe)
        self.assertIn("呼吸微弱", severe)

        grass = BodyEnvironment.from_terrain_key("grass")
        temperatures = {
            "normal": NORMAL_BODY_TEMPERATURE_C,
            "mild": 34.0,
            "moderate": 30.0,
            "severe": 27.0,
        }
        store = BodyStore()
        ids = tuple(temperatures)
        store.ensure(ids)
        for actor_id, temperature in temperatures.items():
            body = store.require(actor_id)
            body.body_temperature_c = temperature
            body.energy = 50.0
        environments = {key: grass for key in ids}
        store.advance(0.0, ids, environments)
        store.advance(HOUR, ids, environments)
        strain = {key: store.require(key).strain for key in ids}
        self.assertEqual(strain["normal"], 0.0)
        self.assertAlmostEqual(
            strain["mild"], HYPOTHERMIA_STRAIN_PER_DAY["mild"] / 24.0, delta=0.01
        )
        self.assertAlmostEqual(
            strain["moderate"],
            HYPOTHERMIA_STRAIN_PER_DAY["moderate"] / 24.0,
            delta=0.01,
        )
        self.assertAlmostEqual(
            strain["severe"],
            HYPOTHERMIA_STRAIN_PER_DAY["severe"] / 24.0,
            delta=0.01,
        )
        energy = {key: store.require(key).energy for key in ids}
        self.assertGreater(energy["normal"], energy["mild"])
        self.assertGreater(energy["mild"], energy["moderate"])
        self.assertGreater(energy["moderate"], energy["severe"])

    def test_campfire_rewarms_fast_and_self_rewarming_stops_below_31(self) -> None:
        grass = BodyEnvironment.from_terrain_key("grass")
        snow = BodyEnvironment.from_terrain_key("snow")
        warm_grass = replace(grass, warm=True)
        warm_snow = replace(snow, warm=True)

        def one_hour(environment: BodyEnvironment, temperature: float) -> BodyState:
            store = BodyStore()
            store.ensure(["a"])
            body = store.require("a")
            body.body_temperature_c = temperature
            body.energy = 50.0
            store.advance(0.0, ["a"], {"a": environment})
            store.advance(HOUR, ["a"], {"a": environment})
            return body

        warmed = one_hour(warm_snow, 34.0)
        self.assertAlmostEqual(
            warmed.body_temperature_c, 34.0 + WARM_REWARM_C_PER_HOUR, places=3
        )
        self.assertGreaterEqual(WARM_REWARM_C_PER_HOUR, 0.5)
        self.assertLessEqual(WARM_REWARM_C_PER_HOUR, 1.0)
        # External warmth works even at severe hypothermia (< 31 C).
        severe_warmed = one_hour(warm_grass, 30.0)
        self.assertAlmostEqual(
            severe_warmed.body_temperature_c,
            30.0 + WARM_REWARM_C_PER_HOUR,
            places=3,
        )
        # In neutral weather above 31 C shivering slowly self-rewarms ...
        mid = one_hour(grass, 33.0)
        self.assertGreater(mid.body_temperature_c, 33.0)
        self.assertLess(mid.body_temperature_c, NORMAL_BODY_TEMPERATURE_C)
        # ... but below 31 C self-rewarming is ineffective.
        stuck = one_hour(grass, SHIVERING_STOPS_C - 1.0)
        self.assertEqual(stuck.body_temperature_c, SHIVERING_STOPS_C - 1.0)
        # In snow below 31 C core temperature keeps falling.
        cold_snow = one_hour(snow, SHIVERING_STOPS_C - 1.0)
        self.assertLess(cold_snow.body_temperature_c, SHIVERING_STOPS_C - 1.0)

    def test_thirst_signs_surface_early_while_serious_risk_stays_low_hydration(self) -> None:
        body = BodyState()
        self.assertNotIn("口渴", body.symptoms())
        body.hydration = 79.0
        self.assertIn("口渴", body.symptoms())
        self.assertNotIn("口干", body.symptoms())
        body.hydration = 59.0
        self.assertIn("口渴", body.symptoms())
        self.assertIn("口干", body.symptoms())
        self.assertNotIn("脱水", body.symptoms())
        body.hydration = 29.0
        for label in ("口渴", "口干", "脱水"):
            self.assertIn(label, body.symptoms())

        mild = BodyEnvironment.from_terrain_key("grass")
        store = _store("thirst")
        body = store.require("a")
        body.hydration = 59.0
        clock = _anchor(store, "a", mild) + HOUR
        store.advance(clock, ["a"], {"a": mild})
        self.assertEqual(body.health, 100.0)  # early thirst does not hurt health
        body.hydration = 25.0
        clock += HOUR
        store.advance(clock, ["a"], {"a": mild})
        self.assertGreater(body.strain, 0.0)
        self.assertLess(body.health, 100.0)

    def test_fever_above_37_5_adds_proportional_hydration_loss(self) -> None:
        mild = BodyEnvironment.from_terrain_key("grass")
        store = _store("fever-388")
        body = store.require("a")
        self.assertTrue(
            store.force_flu(
                "a",
                incubation_seconds=1.0,
                symptomatic_seconds=10.0 * DAY,
                recovering_seconds=10.0 * DAY,
                febrile=True,
            )
        )
        body.flu.phase = "symptomatic"
        body.flu.phase_elapsed = 0.0
        body.body_temperature_c = FLU_FEVER_TARGET_C
        clock = _anchor(store, "a", mild) + HOUR
        store.advance(clock, ["a"], {"a": mild})
        self.assertAlmostEqual(body.body_temperature_c, FLU_FEVER_TARGET_C)
        expected = (
            HYDRATION_DECAY_PER_DAY
            + FEVER_HYDRATION_LOSS_PER_C_PER_DAY
            * (FLU_FEVER_TARGET_C - NORMAL_BODY_TEMPERATURE_C)
        ) / 24.0
        self.assertAlmostEqual(body.hydration, 100.0 - expected, places=3)
        self.assertGreater(FLU_FEVER_TARGET_C, FEVER_HYDRATION_THRESHOLD_C)

        # Lower fever loses proportionally less water.
        lower = _store("fever-380")
        lower_body = lower.require("a")
        lower.force_flu(
            "a",
            incubation_seconds=1.0,
            symptomatic_seconds=10.0 * DAY,
            recovering_seconds=10.0 * DAY,
            febrile=True,
        )
        lower_body.flu.phase = "symptomatic"
        lower_body.flu.phase_elapsed = 0.0
        lower_body.body_temperature_c = 38.0
        lower.advance(0.0, ["a"], {"a": mild})
        lower.advance(HOUR, ["a"], {"a": mild})
        self.assertAlmostEqual(lower_body.body_temperature_c, 38.25, places=3)
        lower_expected = (
            HYDRATION_DECAY_PER_DAY
            + FEVER_HYDRATION_LOSS_PER_C_PER_DAY
            * (lower_body.body_temperature_c - NORMAL_BODY_TEMPERATURE_C)
        ) / 24.0
        self.assertAlmostEqual(
            lower_body.hydration, 100.0 - lower_expected, places=3
        )
        # 38.8 C loses more water than 38.25 C (proportional to degrees).
        self.assertLess(body.hydration, lower_body.hydration)

        # Below the 37.5 C threshold there is no fever-driven extra loss.
        below = _store("fever-below")
        below_body = below.require("a")
        below_body.body_temperature_c = 37.4
        below.advance(0.0, ["a"], {"a": mild})
        below.advance(HOUR, ["a"], {"a": mild})
        self.assertAlmostEqual(below_body.body_temperature_c, 37.2, places=3)
        self.assertAlmostEqual(
            below_body.hydration,
            100.0 - HYDRATION_DECAY_PER_DAY / 24.0,
            places=3,
        )

    def test_low_health_costs_more_effort_and_limits_steps(self) -> None:
        self.assertEqual(effective_move_steps(8, 100.0), 8)
        self.assertEqual(effective_move_steps(1, 1.0), 1)
        self.assertTrue(1 <= effective_move_steps(8, 50.0) < 8)
        self.assertGreater(
            move_effort_multiplier(30.0), move_effort_multiplier(100.0)
        )
        self.assertAlmostEqual(move_effort_multiplier(100.0), 1.0)
        self.assertAlmostEqual(move_effort_multiplier(0.0), 3.0)

        store = BodyStore()
        store.ensure(["full", "weak"])
        store.require("weak").strain = 80.0
        full_before = store.require("full").energy
        weak_before = store.require("weak").energy
        store.apply_move_effort("full", 2)
        store.apply_move_effort("weak", 2)
        full_cost = full_before - store.require("full").energy
        weak_cost = weak_before - store.require("weak").energy
        self.assertGreater(weak_cost, full_cost)
        before = store.require("full").energy
        store.apply_move_effort("full", 10)
        self.assertAlmostEqual(before - store.require("full").energy, 0.2)

    def test_low_health_limits_energy_recovery(self) -> None:
        store = BodyStore()
        store.ensure(["full", "weak"])
        for actor_id in ("full", "weak"):
            body = store.require(actor_id)
            body.energy = 40.0
            body.hydration = 100.0
            body.nutrition = 100.0
        store.require("weak").strain = 80.0
        store.advance(0.0, ["full", "weak"])
        store.advance(DAY, ["full", "weak"])
        full = store.require("full")
        weak = store.require("weak")
        # One awake game day grows sleep debt too, so the low-health actor may
        # end below its starting energy; the relative recovery is what matters.
        self.assertGreater(full.energy, weak.energy)
        self.assertGreater(full.energy - 40.0, weak.energy - 40.0)

    def test_campfire_warmth_and_rest_change_the_body_tick(self) -> None:
        cold = BodyEnvironment.from_terrain_key("snow")
        warm = replace(cold, warm=True)
        store = BodyStore()
        store.ensure(["warm", "cold"])
        environments = {"warm": warm, "cold": cold}
        store.advance(0.0, ["warm", "cold"], environments)
        store.advance(DAY, ["warm", "cold"], environments)
        warm_body = store.require("warm")
        cold_body = store.require("cold")
        # A nearby lit campfire cancels snow's temperature penalty, but does
        # not change hydration loss (warmth does not dry wet clothes).
        self.assertAlmostEqual(warm_body.body_temperature_c, 36.5)
        self.assertLess(cold_body.body_temperature_c, 35.0)
        self.assertGreater(warm_body.health, cold_body.health)
        self.assertAlmostEqual(warm_body.hydration, 50.0)
        self.assertAlmostEqual(cold_body.hydration, 50.0)

        resting_store = BodyStore()
        resting_store.ensure(["resting", "awake"])
        for actor_id in ("resting", "awake"):
            body = resting_store.require(actor_id)
            body.energy = 40.0
            body.strain = 50.0
            body.morale = 50.0
        mild = BodyEnvironment.from_terrain_key("grass")
        environments = {
            "resting": replace(mild, resting=True),
            "awake": mild,
        }
        resting_store.advance(0.0, ["resting", "awake"], environments)
        resting_store.advance(DAY, ["resting", "awake"], environments)
        resting = resting_store.require("resting")
        awake = resting_store.require("awake")
        self.assertGreater(resting.energy, awake.energy)
        self.assertLess(resting.strain, awake.strain)
        self.assertGreater(resting.morale, awake.morale)

    def test_flu_phase_timing_symptoms_and_burden(self) -> None:
        store = _store("flu-phases")
        self.assertTrue(
            store.force_flu(
                "a",
                incubation_seconds=100.0,
                symptomatic_seconds=200.0,
                recovering_seconds=50.0,
            )
        )
        self.assertFalse(store.force_flu("a"))
        self.assertEqual(
            store.public_snapshot("a")["conditions"],
            [{"key": "flu", "name": "流感", "phase": "incubating"}],
        )
        self.assertEqual(FLU_NAME, "流感")
        store.advance(0.0, ["a"])
        store.advance(99.0, ["a"])
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"][0]["phase"], "incubating")
        self.assertNotIn("发热", payload["symptoms"])
        store.advance(100.0, ["a"])  # incubation ends at 100 s
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"][0]["phase"], "symptomatic")
        for label in FLU_FEBRILE_SYMPTOMS:
            self.assertIn(label, payload["symptoms"])
        for label in ("咽痛", "鼻塞流涕", "肌肉酸痛", "头痛"):
            self.assertIn(label, payload["symptoms"])
        self.assertLess(store.health("a"), 100.0)
        store.advance(300.0, ["a"])  # symptomatic ends at 300 s
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"][0]["phase"], "recovering")
        self.assertIn("咳嗽", payload["symptoms"])
        self.assertIn("乏力", payload["symptoms"])
        self.assertNotIn("发热", payload["symptoms"])
        store.advance(350.0, ["a"])  # recovering ends at 350 s
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"], [])
        self.assertNotIn("咳嗽", payload["symptoms"])
        self.assertIsNone(store.require("a").flu)

    def test_forced_flu_defaults_are_game_day_scaled(self) -> None:
        store = BodyStore()
        store.ensure(["a"])
        store.force_flu("a")
        flu = store.require("a").flu
        durations = flu.durations
        self.assertGreaterEqual(durations["incubating"], FLU_INCUBATION_DAYS[0] * DAY)
        self.assertLessEqual(durations["incubating"], FLU_INCUBATION_DAYS[1] * DAY)
        self.assertGreaterEqual(durations["symptomatic"], FLU_SYMPTOMATIC_DAYS[0] * DAY)
        self.assertLessEqual(durations["symptomatic"], FLU_SYMPTOMATIC_DAYS[1] * DAY)
        self.assertGreaterEqual(durations["recovering"], FLU_RECOVERING_DAYS[0] * DAY)
        self.assertLessEqual(durations["recovering"], FLU_RECOVERING_DAYS[1] * DAY)
        # The forced default covers the full 14-day post-onset window.
        self.assertAlmostEqual(sum(durations.values()), FLU_RESIDUAL_WINDOW_DAYS * DAY)
        self.assertTrue(flu.febrile)  # deterministic helper defaults to typical fever
        self.assertEqual(flu_symptoms("symptomatic", True), FLU_FEBRILE_SYMPTOMS)
        self.assertEqual(flu_symptoms("symptomatic", False), FLU_NONFEBRILE_SYMPTOMS)

    def test_flu_path_is_chosen_by_seeded_rng_and_mild_path_has_no_fever(self) -> None:
        class SeqRandom:
            def __init__(self, rolls: list[float]) -> None:
                self.rolls = list(rolls)
                self.index = 0

            def random(self) -> float:
                value = self.rolls[self.index]
                self.index += 1
                return value

            def uniform(self, low: float, high: float) -> float:
                return 2.0

            def getrandbits(self, bits: int) -> int:
                return 77

        def infected_with(rolls: list[float]) -> BodyState:
            store = BodyStore(seed="path", rng_factory=lambda key: SeqRandom(rolls))
            store.ensure(["a"])
            store.advance(0.0, ["a"])
            store.require("a").susceptibility = FLU_EXPOSURE_THRESHOLD
            store.advance(
                1.0, ["a"], {"a": BodyEnvironment.from_terrain_key("snow")}
            )
            body = store.require("a")
            self.assertIsNotNone(body.flu)
            return body

        febrile = infected_with([0.0, FLU_FEBRILE_CHANCE - 0.01])
        mild = infected_with([0.0, FLU_FEBRILE_CHANCE + 0.01])
        self.assertTrue(febrile.flu.febrile)
        self.assertFalse(mild.flu.febrile)
        # uniform() = 2 days: incubation 2 + symptomatic 2 + recovering 10 = 14.
        self.assertAlmostEqual(sum(febrile.flu.durations.values()), 14.0 * DAY)
        self.assertAlmostEqual(
            febrile.flu.durations["recovering"], 10.0 * DAY
        )
        # Same seed/situation => same path.
        self.assertEqual(
            infected_with([0.0, FLU_FEBRILE_CHANCE + 0.01]).to_payload(),
            infected_with([0.0, FLU_FEBRILE_CHANCE + 0.01]).to_payload(),
        )

        fever_symptoms = set(flu_symptoms("symptomatic", True))
        mild_symptoms = set(flu_symptoms("symptomatic", False))
        self.assertIn("发热", fever_symptoms)
        self.assertIn("畏寒", fever_symptoms)
        self.assertNotIn("发热", mild_symptoms)
        self.assertNotIn("畏寒", mild_symptoms)
        for label in ("咽痛", "鼻塞流涕", "肌肉酸痛", "头痛", "咳嗽", "乏力", "食欲不振"):
            self.assertIn(label, mild_symptoms)
            self.assertIn(label, fever_symptoms)

        # The mild path never drives a fever: temperature stays normal.
        store = _store("mild-flu")
        body = store.require("a")
        store.force_flu(
            "a",
            incubation_seconds=1.0,
            symptomatic_seconds=DAY,
            recovering_seconds=DAY,
            febrile=False,
        )
        body.flu.phase = "symptomatic"
        body.flu.phase_elapsed = 0.0
        mild_env = BodyEnvironment.from_terrain_key("grass")
        store.advance(0.0, ["a"], {"a": mild_env})
        store.advance(HOUR, ["a"], {"a": mild_env})
        self.assertAlmostEqual(body.body_temperature_c, NORMAL_BODY_TEMPERATURE_C)
        self.assertNotIn("发热", body.symptoms())
        self.assertNotIn("畏寒", body.symptoms())
        self.assertIn("咽痛", body.symptoms())

        # The febrile path raises core temperature and lists fever/chills.
        fever_store = _store("febrile-flu")
        fever_body = fever_store.require("a")
        fever_store.force_flu(
            "a",
            incubation_seconds=1.0,
            symptomatic_seconds=DAY,
            recovering_seconds=DAY,
            febrile=True,
        )
        fever_body.flu.phase = "symptomatic"
        fever_body.flu.phase_elapsed = 0.0
        fever_store.advance(0.0, ["a"], {"a": mild_env})
        fever_store.advance(HOUR, ["a"], {"a": mild_env})
        self.assertGreater(fever_body.body_temperature_c, NORMAL_BODY_TEMPERATURE_C)
        self.assertIn("发热", fever_body.symptoms())
        self.assertIn("畏寒", fever_body.symptoms())

    def test_flu_residual_window_does_not_extend_severe_disability(self) -> None:
        store = _store("flu-residual")
        body = store.require("a")
        store.force_flu("a")  # 2.5 + 5 + 6.5 = 14 days by default
        self.assertAlmostEqual(
            sum(body.flu.durations.values()), FLU_RESIDUAL_WINDOW_DAYS * DAY
        )
        mild = BodyEnvironment.from_terrain_key("grass")
        store.advance(0.0, ["a"], {"a": mild})
        clock = 0.0
        # 8.5 days in (drinking water, no food): the fever has defervesced and
        # the recovering phase is residual cough/fatigue only.
        while clock < 8.5 * DAY - 1e-6:
            body.hydration = 100.0
            clock += HOUR
            store.advance(clock, ["a"], {"a": mild})
        self.assertEqual(body.flu.phase, "recovering")
        self.assertEqual(
            [label for label in body.symptoms() if label in ("发热", "畏寒")], []
        )
        self.assertIn("咳嗽", body.symptoms())
        self.assertIn("乏力", body.symptoms())
        self.assertGreater(body.health, 50.0)
        # 14 days after onset the residual window is over.
        while clock < 14.0 * DAY - 1e-6:
            body.hydration = 100.0
            clock += HOUR
            store.advance(clock, ["a"], {"a": mild})
        self.assertIsNone(body.flu)
        self.assertNotIn("咳嗽", body.symptoms())
        self.assertLess(body.strain, 50.0)

    def test_susceptibility_infection_roll_is_deterministic_and_injectable(self) -> None:
        class FixedRandom:
            def __init__(self, roll: float) -> None:
                self.roll = roll
                self.keys: list[str] = []

            def random(self) -> float:
                return self.roll

            def uniform(self, low: float, high: float) -> float:
                return 1.5

            def getrandbits(self, bits: int) -> int:
                return 77

        store = BodyStore(seed="flu-seed", rng_factory=lambda key: FixedRandom(0.0))
        store.ensure(["a"])
        store.advance(0.0, ["a"])
        store.require("a").susceptibility = FLU_EXPOSURE_THRESHOLD
        snow = {"a": BodyEnvironment.from_terrain_key("snow")}
        self.assertEqual(store.advance(1.0, ["a"], snow), 1)
        body = store.require("a")
        self.assertEqual(body.flu_checks, 1)
        self.assertIsNotNone(body.flu)
        self.assertEqual(body.flu.phase, "incubating")
        self.assertEqual(body.susceptibility, 0.0)
        self.assertAlmostEqual(body.flu.durations["incubating"], 1.5 * DAY)
        self.assertAlmostEqual(body.flu.durations["symptomatic"], 1.5 * DAY)

        # A failed roll consumes the check and resets susceptibility.
        failing = BodyStore(seed="flu-seed", rng_factory=lambda key: FixedRandom(0.99))
        failing.ensure(["a"])
        failing.advance(0.0, ["a"])
        failing.require("a").susceptibility = FLU_EXPOSURE_THRESHOLD
        failing.advance(1.0, ["a"], snow)
        body = failing.require("a")
        self.assertEqual(body.flu_checks, 1)
        self.assertIsNone(body.flu)
        self.assertEqual(body.susceptibility, 0.0)

        # Same seed, same actor and same situation => identical state.
        first = BodyStore(seed="same")
        second = BodyStore(seed="same")
        for current in (first, second):
            current.ensure(["a"])
            current.advance(0.0, ["a"])
            current.require("a").susceptibility = FLU_EXPOSURE_THRESHOLD
            current.advance(5.0, ["a"], snow)
        self.assertEqual(first.require("a").to_payload(), second.require("a").to_payload())

    def test_payload_round_trip_and_strict_validation(self) -> None:
        store = BodyStore(seed="s")
        store.ensure(["a"])
        store.apply_effects("a", hydration=-10, nutrition=-20, morale=-5, energy=-15)
        body = store.require("a")
        body.strain = 22.5
        body.susceptibility = 0.5
        body.flu_checks = 3
        body.reserve = 42.5
        body.sleep_debt = 7.5
        body.sleeping = True
        body.sleep_elapsed = 1.5
        store.force_flu(
            "a",
            incubation_seconds=10.0,
            symptomatic_seconds=20.0,
            recovering_seconds=5.0,
            febrile=False,
        )
        body.flu.phase_elapsed = 4.0
        payload = store.to_payload(["a"])
        self.assertEqual(
            set(payload["a"]),
            {
                "needs",
                "conditions",
                "strain",
                "susceptibility",
                "fluChecks",
                "reserve",
                "sleepDebt",
                "sleeping",
                "sleepElapsed",
            },
        )
        self.assertFalse(payload["a"]["conditions"][0]["febrile"])
        restored = BodyStore.from_payload(payload, ["a"], seed="s")
        self.assertEqual(restored.require("a").to_payload(), payload["a"])
        self.assertIsNone(restored.require("a").anchor)

        # Older format-8 bodies lack the v1.1 fields and old flu payloads lack
        # ``febrile``: they must still load, with sensible defaults.
        legacy = copy.deepcopy(payload)
        for key in ("reserve", "sleepDebt", "sleeping", "sleepElapsed"):
            legacy["a"].pop(key)
        legacy["a"]["conditions"][0].pop("febrile")
        legacy_store = BodyStore.from_payload(legacy, ["a"], seed="s")
        legacy_body = legacy_store.require("a")
        self.assertEqual(legacy_body.reserve, RESERVE_MAX)
        self.assertEqual(legacy_body.sleep_debt, 0.0)
        self.assertFalse(legacy_body.sleeping)
        self.assertEqual(legacy_body.sleep_elapsed, 0.0)
        self.assertTrue(legacy_body.flu.febrile)

        # A format-8 body saved mid-sleep lacks only sleepElapsed: it resumes
        # asleep with elapsed 0.0 (the minimum restarts, no instant wake).
        legacy_mid_sleep = copy.deepcopy(payload)
        legacy_mid_sleep["a"].pop("sleepElapsed")
        legacy_mid = BodyStore.from_payload(
            legacy_mid_sleep, ["a"], seed="s"
        ).require("a")
        self.assertTrue(legacy_mid.sleeping)
        self.assertEqual(legacy_mid.sleep_elapsed, 0.0)
        self.assertFalse(legacy_mid.sleep_can_wake)

        def bad(mutate) -> None:
            broken = copy.deepcopy(payload)
            mutate(broken)
            with self.assertRaises(ValueError):
                BodyStore.from_payload(broken, ["a"], seed="s")

        bad(lambda item: item["a"].pop("strain"))
        bad(lambda item: item["a"].update({"extra": 1}))
        bad(lambda item: item["a"]["needs"].update({"hydration": 101.0}))
        bad(lambda item: item["a"]["needs"].pop("morale"))
        bad(lambda item: item["a"].update({"conditions": [{"key": "wound", "phase": "x"}]}))
        bad(lambda item: item["a"].update({"susceptibility": 2.0}))
        bad(lambda item: item["a"].update({"fluChecks": -1}))
        bad(lambda item: item["a"].update({"reserve": 101.0}))
        bad(lambda item: item["a"].update({"reserve": -1.0}))
        bad(lambda item: item["a"].update({"sleepDebt": 25.0}))
        bad(lambda item: item["a"].update({"sleepDebt": -0.1}))
        bad(lambda item: item["a"].update({"sleeping": 1}))
        bad(lambda item: item["a"].update({"sleepElapsed": -0.1}))
        bad(lambda item: item["a"].update({"sleepElapsed": "1.5"}))
        bad(lambda item: item["a"].update({"sleepElapsed": True}))
        bad(lambda item: item["a"]["conditions"][0].update({"febrile": "yes"}))
        with self.assertRaises(ValueError):
            BodyStore.from_payload(payload, ["a", "b"], seed="s")
        extra = copy.deepcopy(payload)
        extra["b"] = copy.deepcopy(payload["a"])
        with self.assertRaises(ValueError):
            BodyStore.from_payload(extra, ["a"], seed="s")


class WorldBodyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "world.msgpack"

    def _world(self, *, path: Path | None = None, actors: list[Actor] | None = None) -> World:
        return World(
            seed="performance",
            save_path=self.path if path is None else path,
            actors=(
                actors
                if actors is not None
                else [Actor("a", "human", "A", 0, 0, 0)]
            ),
        )

    def test_snapshots_expose_center_body_only_and_never_health(self) -> None:
        world = self._world()
        view = world.view_snapshot("a", 5, 5)
        body = view["body"]
        self.assertEqual(set(body), {"needs", "conditions", "symptoms"})
        self.assertEqual(set(body["needs"]), set(NEED_KEYS))
        self.assertEqual(body["conditions"], [])
        self.assertFalse(_contains_key(body, "health"))
        self.assertFalse(_contains_key(view, "health"))
        self.assertFalse(_contains_key(view, "reserve"))
        self.assertFalse(_contains_key(view, "sleepDebt"))
        self.assertFalse(_contains_key(world.world_snapshot(), "health"))
        self.assertTrue(all("body" not in actor for actor in view["actors"]))
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])

        observation = world.observation_snapshot("a", 1)
        self.assertEqual(observation["body"], body)
        self.assertFalse(observation["sleeping"])
        self.assertEqual(observation["sleepElapsed"], 0.0)
        self.assertIs(observation["sleepCanWake"], False)
        self.assertIsNone(observation["sleepQuality"])
        self.assertIsNone(world.observation_snapshot("missing", 1)["body"])
        missing = world.observation_snapshot("missing", 1)
        self.assertFalse(missing["sleeping"])
        self.assertEqual(missing["sleepElapsed"], 0.0)
        self.assertIs(missing["sleepCanWake"], False)
        self.assertIsNone(missing["sleepQuality"])
        self.assertEqual(world.body_snapshot("a"), body)
        status = world.body_status("a")
        self.assertEqual(status["health"], 100.0)
        self.assertFalse(status["downed"])
        self.assertEqual(status["needs"], body["needs"])
        self.assertEqual(status["reserve"], RESERVE_MAX)
        self.assertEqual(status["sleepDebt"], 0.0)
        self.assertFalse(status["sleeping"])
        self.assertEqual(status["sleepElapsed"], 0.0)
        self.assertFalse(status["sleepCanWake"])
        self.assertNotIn("body", world.world_snapshot())

    def test_tick_advances_body_marks_dirty_and_save_round_trips(self) -> None:
        world = self._world()
        world.save()
        self.assertFalse(world.has_unsaved_changes)
        t0 = 100_000.0
        first = world.tick(t0)
        self.assertEqual(first["bodyChanges"], 0)
        self.assertEqual(world.body_snapshot("a")["needs"]["hydration"], 100.0)

        revision = world.revision
        second = world.tick(t0 + DAY)
        self.assertEqual(second["bodyChanges"], 1)
        self.assertGreater(world.revision, revision)
        self.assertTrue(world.has_unsaved_changes)
        needs = world.body_snapshot("a")["needs"]
        self.assertAlmostEqual(needs["hydration"], 50.0)
        self.assertAlmostEqual(needs["nutrition"], 75.0)
        self.assertAlmostEqual(needs["bodyTemperatureC"], 36.5)

        world.save()
        payload = read_save_payload(self.path)
        self.assertEqual(payload["format"], 8)
        self.assertEqual(SAVE_FORMAT, 8)
        self.assertAlmostEqual(
            payload["bodies"]["a"]["needs"]["hydration"], 50.0
        )
        loaded = World.load(self.path)
        self.assertEqual(loaded.body_snapshot("a"), world.body_snapshot("a"))
        # Anchors are runtime-only, so a load never catches up closed time.
        self.assertIsNone(loaded._bodies.require("a").anchor)
        before = loaded.body_snapshot("a")
        loaded.tick(t0 + 1000.0 * DAY)
        self.assertEqual(loaded.body_snapshot("a"), before)
        loaded.tick(t0 + 1000.0 * DAY + 1.0)
        self.assertNotEqual(loaded.body_snapshot("a"), before)

    def test_apply_body_effect_is_clamped_delta_and_saves(self) -> None:
        world = self._world()
        world.save()
        revision = world.revision
        body = world.apply_body_effect(
            "a", hydration=-10, nutrition=-5, morale=-2, energy=-5, temperature_delta=0.5
        )
        self.assertAlmostEqual(body["needs"]["hydration"], 90.0)
        self.assertAlmostEqual(body["needs"]["nutrition"], 95.0)
        self.assertAlmostEqual(body["needs"]["morale"], 98.0)
        self.assertAlmostEqual(body["needs"]["energy"], 95.0)
        self.assertAlmostEqual(body["needs"]["bodyTemperatureC"], 37.0)
        self.assertGreater(world.revision, revision)
        self.assertFalse(world.has_unsaved_changes)
        saved = read_save_payload(self.path)
        self.assertAlmostEqual(saved["bodies"]["a"]["needs"]["bodyTemperatureC"], 37.0)
        self.assertAlmostEqual(saved["bodies"]["a"]["needs"]["energy"], 95.0)
        self.assertFalse(_contains_key(body, "health"))

        world.apply_body_effect("a", hydration=1000)
        self.assertAlmostEqual(world.body_snapshot("a")["needs"]["hydration"], 100.0)
        # At max a positive delta is a no-op: no revision bump, no save.
        revision = world.revision
        before = self.path.read_bytes()
        unchanged = world.apply_body_effect("a", hydration=50)
        self.assertEqual(world.revision, revision)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertAlmostEqual(unchanged["needs"]["hydration"], 100.0)

        for bad in (float("nan"), float("inf"), "5", True, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    world.apply_body_effect("a", hydration=bad)
        with self.assertRaises(WorldError):
            world.apply_body_effect("missing", hydration=1)

    def test_sleep_command_is_persisted_snapshotted_and_validated(self) -> None:
        world = self._world()
        world.save()
        view = world.view_snapshot("a", 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])

        slept = world.apply_command("a", {"action": "sleep", "sleeping": True})
        result = slept["result"]
        self.assertIs(result["sleeping"], True)
        self.assertEqual(result["sleepElapsed"], 0.0)
        self.assertIs(result["sleepCanWake"], False)
        self.assertIn("sleepQuality", result)
        view = world.view_snapshot("a", 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsInstance(view["sleepQuality"], float)
        self.assertGreaterEqual(view["sleepQuality"], 0.0)
        self.assertLessEqual(view["sleepQuality"], 1.0)
        observation = world.observation_snapshot("a", 1)
        self.assertTrue(observation["sleeping"])
        self.assertEqual(observation["sleepElapsed"], 0.0)
        self.assertIs(observation["sleepCanWake"], False)
        self.assertEqual(observation["sleepQuality"], view["sleepQuality"])
        self.assertFalse(_contains_key(view, "sleepDebt"))
        self.assertFalse(_contains_key(view, "reserve"))

        payload = read_save_payload(self.path)
        self.assertEqual(payload["format"], 8)
        self.assertIs(payload["bodies"]["a"]["sleeping"], True)
        self.assertEqual(payload["bodies"]["a"]["sleepElapsed"], 0.0)
        self.assertIn("reserve", payload["bodies"]["a"])
        self.assertIn("sleepDebt", payload["bodies"]["a"])

        loaded = World.load(self.path)
        view = loaded.view_snapshot("a", 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        revision = loaded.revision
        state_before = loaded._bodies.require("a").to_payload()
        with self.assertRaises(WorldError) as error:
            loaded.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertIn("睡眠至少需要 4.0 游戏小时", str(error.exception))
        self.assertIn("还差 4.0 游戏小时", str(error.exception))
        self.assertEqual(loaded.revision, revision)
        self.assertEqual(loaded._bodies.require("a").to_payload(), state_before)
        self.assertTrue(loaded.view_snapshot("a", 5, 5)["sleeping"])

        t0 = 1000.0
        loaded.tick(t0)  # fresh anchor after load: no wall-time catch-up
        loaded.tick(t0 + SLEEP_MIN_GAME_HOURS * HOUR)
        view = loaded.view_snapshot("a", 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], SLEEP_MIN_GAME_HOURS)
        self.assertIs(view["sleepCanWake"], True)
        woke = loaded.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertEqual(
            woke["result"],
            {"sleeping": False, "sleepElapsed": 0.0, "sleepCanWake": False},
        )
        view = loaded.view_snapshot("a", 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])
        revision = loaded.revision
        again = loaded.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertEqual(again["revision"], revision)
        self.assertEqual(
            again["result"],
            {"sleeping": False, "sleepElapsed": 0.0, "sleepCanWake": False},
        )

        for command in (
            {"action": "sleep"},
            {"action": "sleep", "sleeping": 1},
            {"action": "sleep", "sleeping": "true"},
            {"action": "sleep", "sleeping": True, "x": 1},
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                loaded.apply_command("a", command)

    def test_ordinary_actions_wake_a_sleeping_actor(self) -> None:
        world = self._world()
        now = 1000.0
        world.tick(now)
        # Non-physical commands execute while asleep and do not wake.
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        world.apply_command("a", {"action": "say", "text": "zzz"})
        self.assertTrue(world.view_snapshot("a", 3, 3)["sleeping"])
        world.apply_command("a", {"action": "inventory"})
        self.assertTrue(world.view_snapshot("a", 3, 3)["sleeping"])
        # After the 4 game-hour minimum, physical / rest commands wake first
        # and then execute normally.
        for command in (
            {"action": "move", "dx": 1, "dy": 0},
            {"action": "interact"},
            {"action": "use_item", "hand": "right", "slot": 0},
            {"action": "rest", "resting": False},
        ):
            world.apply_command("a", {"action": "sleep", "sleeping": True})
            now += SLEEP_MIN_GAME_HOURS * HOUR
            world.tick(now)
            view = world.view_snapshot("a", 3, 3)
            self.assertTrue(view["sleeping"])
            self.assertEqual(view["sleepElapsed"], SLEEP_MIN_GAME_HOURS)
            self.assertTrue(view["sleepCanWake"])
            with self.subTest(command=command):
                world.apply_command("a", command)
                view = world.view_snapshot("a", 3, 3)
                self.assertFalse(view["sleeping"])
                self.assertEqual(view["sleepElapsed"], 0.0)
                self.assertIs(view["sleepCanWake"], False)
                self.assertIsNone(view["sleepQuality"])

    def test_minimum_sleep_blocks_early_wake_and_physical_actions(self) -> None:
        world = self._world()
        world.tick(0.0)
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        world.tick(HOUR)
        view = world.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 1.0)
        self.assertIs(view["sleepCanWake"], False)

        expected = "睡眠至少需要 4.0 游戏小时，还差 3.0 游戏小时"
        revision = world.revision
        body_before = world._bodies.require("a").to_payload()
        with self.assertRaises(WorldError) as error:
            world.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertEqual(str(error.exception), expected)
        self.assertEqual(world.revision, revision)
        self.assertEqual(world._bodies.require("a").to_payload(), body_before)

        # Physical actions must not auto-wake first before the minimum.
        for command in (
            {"action": "move", "dx": 1, "dy": 0},
            {"action": "interact"},
            {"action": "use_item", "hand": "right", "slot": 0},
            {"action": "rest", "resting": False},
        ):
            with self.subTest(command=command):
                with self.assertRaises(WorldError) as error:
                    world.apply_command("a", command)
                self.assertEqual(str(error.exception), expected)
                self.assertEqual(world.revision, revision)
                self.assertEqual(
                    world._bodies.require("a").to_payload(), body_before
                )
        view = world.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 1.0)
        self.assertIs(view["sleepCanWake"], False)

    def test_sleep_elapsed_is_idempotent_and_sleep_continues_past_minimum(self) -> None:
        world = self._world()
        world.tick(0.0)
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        world.tick(HOUR)
        revision = world.revision
        again = world.apply_command("a", {"action": "sleep", "sleeping": True})
        self.assertTrue(again["result"]["sleeping"])
        self.assertEqual(again["result"]["sleepElapsed"], 1.0)
        self.assertIs(again["result"]["sleepCanWake"], False)
        self.assertEqual(again["revision"], revision)

        # At the minimum the actor stays asleep; nothing auto-wakes.
        world.tick(SLEEP_MIN_GAME_HOURS * HOUR)
        view = world.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], SLEEP_MIN_GAME_HOURS)
        self.assertIs(view["sleepCanWake"], True)
        # Sleeping may continue past the minimum until a manual wake.
        world.tick(5.0 * HOUR)
        view = world.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 5.0)
        self.assertIs(view["sleepCanWake"], True)
        woke = world.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertIs(woke["result"]["sleeping"], False)
        self.assertEqual(woke["result"]["sleepElapsed"], 0.0)
        self.assertIs(woke["result"]["sleepCanWake"], False)

        # Awake wall time does not count, and starting sleep resets elapsed.
        world.tick(9.0 * HOUR)
        view = world.view_snapshot("a", 3, 3)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        world._bodies.require("a").sleep_elapsed = 2.0
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        view = world.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)

    def test_sleep_elapsed_persists_through_save_load(self) -> None:
        world = self._world()
        t0 = 1000.0
        world.tick(t0)
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        world.tick(t0 + 1.5 * HOUR)
        world.save()
        payload = read_save_payload(self.path)
        self.assertEqual(payload["format"], 8)
        self.assertTrue(payload["bodies"]["a"]["sleeping"])
        self.assertAlmostEqual(payload["bodies"]["a"]["sleepElapsed"], 1.5)

        loaded = World.load(self.path)
        view = loaded.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertAlmostEqual(view["sleepElapsed"], 1.5)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsInstance(view["sleepQuality"], float)
        with self.assertRaises(WorldError):
            loaded.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertTrue(loaded.view_snapshot("a", 3, 3)["sleeping"])

        # After load the first tick only anchors; sleeping elapsed then resumes.
        loaded.tick(t0 + 1.5 * HOUR)
        loaded.tick(t0 + 1.5 * HOUR + 2.5 * HOUR)
        view = loaded.view_snapshot("a", 3, 3)
        self.assertTrue(view["sleeping"])
        self.assertAlmostEqual(view["sleepElapsed"], SLEEP_MIN_GAME_HOURS)
        self.assertIs(view["sleepCanWake"], True)
        woke = loaded.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertIs(woke["result"]["sleeping"], False)
        self.assertEqual(woke["result"]["sleepElapsed"], 0.0)

    def test_downed_actor_is_woken_by_the_next_tick(self) -> None:
        world = self._world()
        world.tick(1000.0)
        world.apply_body_effect("a", hydration=-100)
        body = world._bodies.require("a")
        body.strain = 100.0
        body.sleeping = True
        body.sleep_elapsed = 2.5
        outcome = world.tick(1001.0)
        self.assertEqual(outcome["sleepingCleared"], 1)
        self.assertTrue(world.body_status("a")["downed"])
        self.assertFalse(body.sleeping)
        self.assertEqual(body.sleep_elapsed, 0.0)
        view = world.view_snapshot("a", 3, 3)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])

    def test_legacy_format_8_body_and_flu_payloads_load_as_v11(self) -> None:
        world = self._world()
        world.force_flu(
            "a",
            incubation_seconds=100.0,
            symptomatic_seconds=200.0,
            recovering_seconds=50.0,
        )
        world.save()
        payload = read_save_payload(self.path)
        self.assertEqual(payload["format"], 8)
        body_payload = payload["bodies"]["a"]
        for key in ("reserve", "sleepDebt", "sleeping", "sleepElapsed"):
            body_payload.pop(key)
        body_payload["conditions"][0].pop("febrile")
        write_save_payload(self.path, payload)

        loaded = World.load(self.path)
        body = loaded._bodies.require("a")
        self.assertEqual(body.reserve, RESERVE_MAX)
        self.assertEqual(body.sleep_debt, 0.0)
        self.assertFalse(body.sleeping)
        self.assertEqual(body.sleep_elapsed, 0.0)
        self.assertTrue(body.flu.febrile)
        self.assertEqual(body.flu.name, "流感")
        view = loaded.view_snapshot("a", 3, 3)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)

    def test_zero_health_downs_actor_and_blocks_commands_then_recovers(self) -> None:
        # The injected RNG always fails the opportunistic flu roll, so this
        # test isolates the health recovery path from a concurrent flu.
        world = World(
            seed="forest-warm-197",
            save_path=self.path,
            actors=[Actor("a", "human", "A", 0, 0, 0)],
            bodies=BodyStore(
                seed="forest-warm-197",
                rng_factory=lambda key: _NoInfectionRandom(),
            ),
        )
        world.apply_body_effect(
            "a", hydration=-100, nutrition=-100, energy=-100, morale=-100
        )
        world.tick(500.0)
        world.tick(500.0 + DAY)
        status = world.body_status("a")
        self.assertLess(status["health"], 100.0)
        self.assertFalse(status["downed"])
        # v1.1: visible satiety / fatigue no longer wound health directly;
        # hydration at zero still does, so the third day is the downed one.
        world.tick(500.0 + 2.0 * DAY)
        status = world.body_status("a")
        self.assertFalse(status["downed"])
        world.tick(500.0 + 3.0 * DAY)
        status = world.body_status("a")
        self.assertEqual(status["health"], 0.0)
        self.assertTrue(status["downed"])
        self.assertEqual(status["conditions"], [])
        body = world.body_snapshot("a")
        self.assertIn("倒地不起", body["symptoms"])
        self.assertFalse(_contains_key(body, "health"))
        self.assertIn("倒地不起", world.view_snapshot("a", 3, 3)["body"]["symptoms"])

        for command in (
            {"action": "move", "dx": 1, "dy": 0},
            {"action": "say", "text": "help"},
            {"action": "interact"},
            {"action": "inventory"},
            {"action": "sleep", "sleeping": True},
        ):
            with self.subTest(command=command):
                with self.assertRaises(WorldError):
                    world.apply_command("a", command)

        # Server-side effects may still stabilise a downed actor; health then
        # recovers from sustained deficits and commands work again.
        world.apply_body_effect(
            "a", hydration=100, nutrition=100, energy=100, morale=100
        )
        world.tick(500.0 + 4.0 * DAY)
        status = world.body_status("a")
        self.assertGreater(status["health"], 0.0)
        self.assertFalse(status["downed"])
        self.assertNotIn("倒地不起", world.body_snapshot("a")["symptoms"])
        self.assertEqual(
            world.apply_command("a", {"action": "inventory"})["action"], "inventory"
        )

    def test_low_health_limits_move_steps_and_raises_effort_cost(self) -> None:
        weak = self._world(path=Path(self.temp.name) / "weak.msgpack")
        fit = self._world(path=Path(self.temp.name) / "fit.msgpack")
        weak._bodies.require("a").strain = 90.0
        self.assertAlmostEqual(weak.body_status("a")["health"], 10.0)

        weak_energy = weak.body_snapshot("a")["needs"]["energy"]
        fit_energy = fit.body_snapshot("a")["needs"]["energy"]
        weak_result = weak.apply_command(
            "a", {"action": "move", "dx": 1, "dy": 0, "steps": 4}
        )["result"]
        fit_result = fit.apply_command(
            "a", {"action": "move", "dx": 1, "dy": 0, "steps": 4}
        )["result"]
        self.assertEqual(weak_result["moved"], effective_move_steps(4, 10.0))
        self.assertEqual(weak_result["moved"], 2)
        self.assertEqual(fit_result["moved"], 4)

        weak_cost = weak_energy - weak.body_snapshot("a")["needs"]["energy"]
        fit_cost = fit_energy - fit.body_snapshot("a")["needs"]["energy"]
        self.assertGreater(weak_cost / weak_result["moved"], fit_cost / fit_result["moved"])
        # The move itself must not hide the health damage.
        self.assertAlmostEqual(weak.body_status("a")["health"], 10.0)
        # A healthy actor still keeps the old full-step behaviour.
        self.assertEqual(effective_move_steps(64, 100.0), 64)

    def test_each_actor_body_is_independent_including_new_actors(self) -> None:
        world = self._world(
            actors=[Actor("a", "human", "A", 0, 0, 0), Actor("b", "human", "B", 0, 1, 0)]
        )
        world.apply_body_effect("a", hydration=-30)
        self.assertEqual(world.body_snapshot("b")["needs"]["hydration"], 100.0)
        outcome = world.add_actor("ai", "Bot")
        bot_id = outcome.actor.actor_id
        self.assertEqual(world.body_snapshot(bot_id)["needs"]["hydration"], 100.0)
        world.apply_body_effect(bot_id, nutrition=-20)
        self.assertEqual(world.body_snapshot("a")["needs"]["nutrition"], 100.0)
        self.assertEqual(world.body_snapshot(bot_id)["needs"]["nutrition"], 80.0)
        payload = read_save_payload(world.save_path)
        self.assertEqual(
            set(payload["bodies"]), {actor.actor_id for actor in world.actors}
        )
        self.assertAlmostEqual(payload["bodies"]["a"]["needs"]["hydration"], 70.0)

    def test_logout_freezes_body_and_login_does_not_catch_up(self) -> None:
        world = World.create("performance", self.path)
        _account, _token, actor = world.register_account("Alice", "passw0rd", "human")
        actor_id = actor.actor_id
        _account, _token, actor, restored = world.login_account("Alice", "passw0rd")
        self.assertTrue(restored)
        world.force_flu(
            actor_id,
            incubation_seconds=100.0,
            symptomatic_seconds=200.0,
            recovering_seconds=100.0,
        )
        t0 = 5_000.0
        world.tick(t0)
        world.tick(t0 + 50.0)
        before = world.body_snapshot(actor_id)
        self.assertEqual(before["conditions"][0]["phase"], "incubating")
        self.assertAlmostEqual(world._bodies.require(actor_id).flu.phase_elapsed, 50.0)

        world.logout_account(actor_id)
        self.assertTrue(world.is_actor_hidden(actor_id))
        world.tick(t0 + 50.0 + 500.0 * DAY)
        self.assertEqual(world.body_snapshot(actor_id), before)
        self.assertAlmostEqual(world._bodies.require(actor_id).flu.phase_elapsed, 50.0)

        world.login_account("Alice", "passw0rd")
        self.assertFalse(world.is_actor_hidden(actor_id))
        reappeared = t0 + 50.0 + 500.0 * DAY
        world.tick(reappeared)  # new anchor only: no hidden-time catch-up
        self.assertEqual(world.body_snapshot(actor_id), before)
        self.assertAlmostEqual(world._bodies.require(actor_id).flu.phase_elapsed, 50.0)
        world.tick(reappeared + 10.0)
        self.assertNotEqual(world.body_snapshot(actor_id), before)
        self.assertAlmostEqual(world._bodies.require(actor_id).flu.phase_elapsed, 60.0)

    def test_save_format_8_requires_and_strictly_validates_bodies(self) -> None:
        world = self._world()
        world.tick(1000.0)
        world.tick(1000.0 + DAY)
        world.save()
        payload = read_save_payload(self.path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertEqual(SAVE_FORMAT, 8)
        self.assertIn("bodies", payload)
        self.assertEqual(
            set(payload["bodies"]["a"]),
            {
                "needs",
                "conditions",
                "strain",
                "susceptibility",
                "fluChecks",
                "reserve",
                "sleepDebt",
                "sleeping",
                "sleepElapsed",
            },
        )

        def rejected(mutate) -> None:
            broken = copy.deepcopy(payload)
            mutate(broken)
            write_save_payload(self.path, broken)
            with self.assertRaises(SaveError):
                World.load(self.path)

        rejected(lambda item: item.pop("bodies"))
        rejected(lambda item: item["bodies"].pop("a"))
        rejected(lambda item: item["bodies"].update({"ghost": copy.deepcopy(item["bodies"]["a"])}))
        rejected(lambda item: item["bodies"]["a"]["needs"].update({"hydration": 101.0}))
        rejected(lambda item: item["bodies"]["a"].pop("strain"))
        rejected(lambda item: item["bodies"]["a"].update({"extra": 1}))
        rejected(lambda item: item["bodies"]["a"].update({"reserve": 101.0}))
        rejected(lambda item: item["bodies"]["a"].update({"sleepDebt": 25.0}))
        rejected(lambda item: item["bodies"]["a"].update({"sleeping": "yes"}))
        rejected(lambda item: item["bodies"]["a"].update({"sleepElapsed": -0.1}))
        rejected(lambda item: item["bodies"]["a"].update({"sleepElapsed": "1.5"}))
        rejected(lambda item: item.update({"format": 7}))
        rejected(lambda item: item.update({"format": 7, "bodies": {}}))
        rejected(lambda item: item["bodies"]["a"].update({"conditions": [{"key": "wound"}]}))


if __name__ == "__main__":
    unittest.main()
