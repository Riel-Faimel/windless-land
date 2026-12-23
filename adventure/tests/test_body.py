"""Tests for per-actor body needs, hidden health and the flu condition."""

from __future__ import annotations

import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from adventure.actors import Actor
from adventure.body import (
    BodyEnvironment,
    BodyState,
    BodyStore,
    FLU_EXPOSURE_THRESHOLD,
    FLU_INCUBATION_DAYS,
    FLU_RECOVERING_DAYS,
    FLU_SYMPTOMATIC_DAYS,
    GAME_DAY_SECONDS,
    NEED_KEYS,
    effective_move_steps,
    move_effort_multiplier,
)
from adventure.errors import SaveError, WorldError
from adventure.tests._save import read_save_payload, write_save_payload
from adventure.world import SAVE_FORMAT, World

DAY = GAME_DAY_SECONDS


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
        ids = ("mild", "snow", "tundra", "wet")
        store.ensure(ids)
        environments = {
            "mild": BodyEnvironment.from_terrain_key("grass"),
            "snow": BodyEnvironment.from_terrain_key("snow"),
            "tundra": BodyEnvironment.from_terrain_key("tundra"),
            "wet": BodyEnvironment.from_terrain_key("riverbank"),
        }
        self.assertTrue(environments["snow"].cold and environments["snow"].snow)
        self.assertTrue(environments["tundra"].cold and not environments["tundra"].snow)
        self.assertTrue(environments["wet"].wet)
        self.assertFalse(environments["mild"].cold or environments["mild"].wet)
        store.advance(0.0, ids, environments)
        self.assertEqual(store.advance(DAY, ids, environments), 4)
        mild = store.require("mild")
        snow = store.require("snow")
        tundra = store.require("tundra")
        wet = store.require("wet")
        self.assertAlmostEqual(mild.body_temperature_c, 36.5)
        self.assertLess(snow.body_temperature_c, 35.0)  # hypothermia range
        self.assertLess(tundra.body_temperature_c, mild.body_temperature_c)
        self.assertGreater(tundra.body_temperature_c, snow.body_temperature_c)
        self.assertLess(snow.health, mild.health)
        self.assertLess(wet.hydration, mild.hydration)
        self.assertEqual(mild.health, 100.0)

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
        self.assertGreater(full.energy, 40.0)
        self.assertGreater(weak.energy, 40.0)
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
        store = BodyStore()
        store.ensure(["a"])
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
            [{"key": "flu", "name": "感冒", "phase": "incubating"}],
        )
        store.advance(0.0, ["a"])
        store.advance(99.0, ["a"])
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"][0]["phase"], "incubating")
        self.assertNotIn("发热", payload["symptoms"])
        store.advance(100.0, ["a"])  # incubation ends at 100 s
        payload = store.public_snapshot("a")
        self.assertEqual(payload["conditions"][0]["phase"], "symptomatic")
        for label in ("发热", "畏寒", "乏力", "食欲不振", "咳嗽"):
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
        durations = store.require("a").flu.durations
        self.assertGreaterEqual(durations["incubating"], FLU_INCUBATION_DAYS[0] * DAY)
        self.assertLessEqual(durations["incubating"], FLU_INCUBATION_DAYS[1] * DAY)
        self.assertGreaterEqual(durations["symptomatic"], FLU_SYMPTOMATIC_DAYS[0] * DAY)
        self.assertLessEqual(durations["symptomatic"], FLU_SYMPTOMATIC_DAYS[1] * DAY)
        self.assertGreaterEqual(durations["recovering"], FLU_RECOVERING_DAYS[0] * DAY)
        self.assertLessEqual(durations["recovering"], FLU_RECOVERING_DAYS[1] * DAY)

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
        store.force_flu("a", incubation_seconds=10.0, symptomatic_seconds=20.0, recovering_seconds=5.0)
        body.flu.phase_elapsed = 4.0
        payload = store.to_payload(["a"])
        self.assertEqual(
            set(payload["a"]),
            {"needs", "conditions", "strain", "susceptibility", "fluChecks"},
        )
        restored = BodyStore.from_payload(payload, ["a"], seed="s")
        self.assertEqual(restored.require("a").to_payload(), payload["a"])
        self.assertIsNone(restored.require("a").anchor)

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
        self.assertFalse(_contains_key(world.world_snapshot(), "health"))
        self.assertTrue(all("body" not in actor for actor in view["actors"]))

        observation = world.observation_snapshot("a", 1)
        self.assertEqual(observation["body"], body)
        self.assertIsNone(world.observation_snapshot("missing", 1)["body"])
        self.assertEqual(world.body_snapshot("a"), body)
        status = world.body_status("a")
        self.assertEqual(status["health"], 100.0)
        self.assertFalse(status["downed"])
        self.assertEqual(status["needs"], body["needs"])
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
        world.tick(500.0 + 2.0 * DAY)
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
        ):
            with self.subTest(command=command):
                with self.assertRaises(WorldError):
                    world.apply_command("a", command)

        # Server-side effects may still stabilise a downed actor; health then
        # recovers from sustained deficits and commands work again.
        world.apply_body_effect(
            "a", hydration=100, nutrition=100, energy=100, morale=100
        )
        world.tick(500.0 + 3.0 * DAY)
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
            {"needs", "conditions", "strain", "susceptibility", "fluChecks"},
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
        rejected(lambda item: item.update({"format": 7}))
        rejected(lambda item: item.update({"format": 7, "bodies": {}}))
        rejected(lambda item: item["bodies"]["a"].update({"conditions": [{"key": "wound"}]}))


if __name__ == "__main__":
    unittest.main()
