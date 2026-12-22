"""P2 regional ecology tests: carrying capacity, forage, interest/TTL, saves."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adventure.actors import Actor
from adventure.ecology import (
    DEFAULT_ECOLOGY_REGISTRY,
    EcologyConfig,
    ForageField,
    RegionKey,
)
from adventure.ecology.interest import (
    DEFAULT_INTEREST_TTL_SECONDS,
    DEFAULT_MAX_ACTIVE_LOCAL_REGIONS,
)
from adventure.world import SAVE_FORMAT, World


def _forage(
    g_max: float = 1000.0,
    biomass: float = 500.0,
    regeneration_rate: float = 0.1,
) -> dict:
    return {
        "gMax": g_max,
        "biomass": biomass,
        "regenerationRate": regeneration_rate,
    }


def _local_state(
    x: int = 0,
    y: int = 0,
    *,
    agents: tuple[dict, ...] = (),
    populations: dict | None = None,
    forage: dict | None = None,
) -> dict:
    return {
        "x": x,
        "y": y,
        "forage": dict(forage or {}),
        "populations": dict(populations or {}),
        "agents": [dict(agent) for agent in agents],
    }


def _ecology_state(local: tuple[dict, ...] = (), macro: tuple[dict, ...] = ()) -> dict:
    return {"version": 1, "local": list(local), "macro": list(macro)}


def _creature(
    kind: str,
    x: int,
    y: int,
    creature_id: str | None = None,
    *,
    facing: str = "east",
    next_move_at: float = 0.0,
    sequence: int = 0,
    variant: int = 0,
) -> dict:
    return {
        "id": creature_id or f"{kind}:test",
        "kind": kind,
        "x": x,
        "y": y,
        "variant": variant,
        "facing": facing,
        "nextMoveAt": next_move_at,
        "sequence": sequence,
    }


class _P2TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"

    def _world(
        self,
        *,
        seed: str = "performance",
        path: Path | None = None,
        actors: list[Actor] | None = None,
        ecology: dict | None = None,
        config: EcologyConfig | None = None,
        clock: list[float] | None = None,
        **kwargs,
    ) -> World:
        return World(
            seed=seed,
            save_path=path or self.save_path,
            actors=actors
            if actors is not None
            else [Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology=ecology,
            ecology_config=config,
            ecology_clock=(lambda: clock[0]) if clock is not None else None,
            **kwargs,
        )


class P2RegionGenerationTests(_P2TestCase):
    def test_habitat_temperature_matches_field_model_climate(self) -> None:
        world = self._world()
        model = world.chunk_manager.field_model
        for region in (
            RegionKey.local(0, 0),
            RegionKey.local(3, -5),
            RegionKey.macro(-1, 2),
        ):
            with self.subTest(region=region):
                habitat = world.ecology.region_habitat(region, now=1000.0)
                center_x = region.origin[0] + region.size / 2.0
                center_y = region.origin[1] + region.size / 2.0
                self.assertAlmostEqual(
                    habitat.fields["temperature"],
                    model.climate.temperature(center_x, center_y),
                    places=12,
                )

    def test_same_seed_and_region_are_deterministic_without_chunk_generation(self) -> None:
        first = self._world(path=Path(self.temp.name) / "first.json")
        second = self._world(path=Path(self.temp.name) / "second.json")
        first_region = RegionKey.local(0, 0)
        second_region = RegionKey.local(0, 0)
        first_state = first.ecology.region_state(first_region, now=1000.0)
        second_state = second.ecology.region_state(second_region, now=1000.0)
        self.assertEqual(first_state.to_payload(), second_state.to_payload())
        self.assertEqual(first.ecology.to_payload(), second.ecology.to_payload())
        self.assertEqual(first.chunk_count, 0)
        self.assertEqual(second.chunk_count, 0)
        self.assertGreaterEqual(first_state.populations.get("rabbit", 0), 1)
        self.assertTrue(first_state.agents.creatures)

        other = self._world(
            seed="other-entities", path=Path(self.temp.name) / "other.json"
        )
        other_state = other.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        self.assertNotEqual(first_state.to_payload(), other_state.to_payload())

        macro = RegionKey.macro(0, 0)
        first_macro = first.ecology.region_state(macro, now=1000.0)
        second_macro = second.ecology.region_state(macro, now=1000.0)
        self.assertEqual(first_macro.to_payload(), second_macro.to_payload())
        self.assertIn(first_macro.populations.get("fox", 0), (0, 1))
        self.assertEqual(first.chunk_count, 0)

    def test_resource_poor_ocean_region_has_zero_population(self) -> None:
        world = self._world()
        ocean_key = None
        for rx in range(-5, 6):
            for ry in range(-5, 6):
                key = RegionKey("local", rx, ry)
                if world.ecology.land_fraction(key) == 0.0:
                    ocean_key = key
                    break
            if ocean_key is not None:
                break
        self.assertIsNotNone(ocean_key)
        state = world.ecology.region_state(ocean_key, now=1000.0)
        self.assertEqual(world.ecology.carrying_capacity(ocean_key, "rabbit"), 0.0)
        self.assertEqual(world.ecology.carrying_capacity(ocean_key, "bird"), 0.0)
        self.assertEqual(state.populations.get("rabbit", 0), 0)
        self.assertEqual(state.populations.get("bird", 0), 0)
        self.assertEqual(state.agents.creatures, ())
        self.assertEqual(state.forage, {})
        self.assertEqual(state.populations, {})
        self.assertIsNotNone(state.food_web)
        self.assertEqual(state.food_web.species, ())

    def test_typical_local_and_macro_targets_are_calibrated(self) -> None:
        seeds = ("performance", "api-test", "first")
        local_sampled = 0
        macro_sampled = 0
        macro_targets: set[int] = set()
        with tempfile.TemporaryDirectory() as directory:
            for seed in seeds:
                world = self._world(
                    seed=seed, path=Path(directory) / f"{seed}.json"
                )
                eco = world.ecology
                for rx in range(-2, 3):
                    for ry in range(-2, 3):
                        key = RegionKey("local", rx, ry)
                        land = eco.land_fraction(key)
                        if land < 0.5:
                            continue
                        state = eco.region_state(key, now=1000.0)
                        rabbit_capacity = eco.carrying_capacity(key, "rabbit")
                        bird_capacity = eco.carrying_capacity(key, "bird")
                        self.assertGreaterEqual(rabbit_capacity, 4.0)
                        self.assertLessEqual(rabbit_capacity, 10.0)
                        self.assertGreaterEqual(state.populations["rabbit"], 4)
                        self.assertLessEqual(state.populations["rabbit"], 10)
                        self.assertGreaterEqual(bird_capacity, 1.0)
                        self.assertLessEqual(bird_capacity, 3.1)
                        # P2 capacity is in pairs; P7 populations report live
                        # individuals (1-3 pairs -> 2-6 birds).
                        self.assertGreaterEqual(state.populations["bird"], 2)
                        self.assertLessEqual(state.populations["bird"], 6)
                        local_sampled += 1
                for mx in range(-1, 2):
                    for my in range(-1, 2):
                        key = RegionKey("macro", mx, my)
                        state = eco.region_state(key, now=1000.0)
                        capacity = eco.carrying_capacity(key, "fox")
                        self.assertGreaterEqual(capacity, 0.0)
                        self.assertLessEqual(capacity, 1.0)
                        target = state.populations["fox"]
                        self.assertIn(target, (0, 1))
                        macro_targets.add(target)
                        macro_sampled += 1
        self.assertGreater(local_sampled, 0)
        self.assertGreater(macro_sampled, 0)
        self.assertEqual(macro_targets, {0, 1})

    def test_carrying_capacity_matches_p0_formula_and_forage_production(self) -> None:
        world = self._world()
        eco = world.ecology
        local = RegionKey.local(0, 0)
        local_state = eco.region_state(local, now=1000.0)
        rabbit = DEFAULT_ECOLOGY_REGISTRY.get_species("rabbit").population
        producer = DEFAULT_ECOLOGY_REGISTRY.get_species("grass").forage
        grass = local_state.forage["grass"]
        expected_rabbit = (
            grass.g_max * producer.regeneration_rate * rabbit.efficiency / rabbit.daily_demand
        )
        self.assertAlmostEqual(eco.carrying_capacity(local, "rabbit"), expected_rabbit)

        macro = RegionKey.macro(0, 0)
        macro_state = eco.region_state(macro, now=1000.0)
        fox = DEFAULT_ECOLOGY_REGISTRY.get_species("fox").population
        macro_grass = macro_state.forage["grass"]
        macro_rabbit_capacity = (
            macro_grass.g_max
            * producer.regeneration_rate
            * rabbit.efficiency
            / rabbit.daily_demand
        )
        expected_fox = (
            macro_rabbit_capacity
            * rabbit.turnover_rate
            * fox.efficiency
            / fox.daily_demand
        )
        self.assertAlmostEqual(eco.carrying_capacity(macro, "fox"), expected_fox)

    def test_generating_chunks_or_entities_does_not_spawn_per_chunk_creatures(self) -> None:
        world = self._world()
        world.ensure_rect(0, 0, 32, 32, save=False)
        self.assertGreater(world.chunk_count, 0)
        self.assertEqual(world.creatures, ())
        world.tile_code(0, 0)
        self.assertEqual(world.creatures, ())
        world.register_interest_rect(0, 0, 0, 0, now=1000.0)
        self.assertTrue(world.creatures)

    def test_active_tick_never_materializes_terrain_chunks(self) -> None:
        world = self._world(
            config=EcologyConfig(interest_ttl_seconds=10000.0)
        )
        active = world.register_interest_rect(-512, -512, 511, 511, now=1000.0)
        self.assertEqual(len(active), 16)
        self.assertEqual(world.chunk_count, 0)
        result = world.tick(1001.0)
        self.assertEqual(result["activeRegions"], 16)
        self.assertGreater(result["ecologyRegionsAdvanced"], 0)
        self.assertEqual(world.chunk_count, 0)


class P2ForageTests(_P2TestCase):
    def test_forage_field_logistic_regeneration_and_consumption(self) -> None:
        field_value = ForageField("grass", g_max=1000.0, biomass=500.0, regeneration_rate=0.1)
        self.assertAlmostEqual(field_value.regrow(1.0), 50.0)
        self.assertAlmostEqual(field_value.biomass, 550.0)
        self.assertAlmostEqual(field_value.consume(100.0), 100.0)
        self.assertAlmostEqual(field_value.biomass, 450.0)
        self.assertAlmostEqual(field_value.consume(10000.0), 450.0)
        self.assertEqual(field_value.biomass, 0.0)
        field_value.regrow(1000.0)
        self.assertEqual(field_value.biomass, 1000.0)
        with self.assertRaises(ValueError):
            field_value.consume(-1.0)

    def test_active_regions_regrow_forage_and_inactive_regions_stay_frozen(self) -> None:
        clock = [1000.0]
        active_key = RegionKey("local", 0, 0)
        frozen_key = RegionKey("local", 1, 0)
        ecology = _ecology_state(
            local=(
                _local_state(
                    agents=(_creature("bird", 5, 5, "bird:active"),),
                    forage={"grass": _forage()},
                ),
                _local_state(
                    x=1,
                    agents=(_creature("bird", 300, 5, "bird:frozen"),),
                    forage={"grass": _forage()},
                ),
            )
        )
        world = self._world(
            ecology=ecology,
            config=EcologyConfig(interest_ttl_seconds=10_000_000.0),
            clock=clock,
        )
        world.register_interest_rect(0, 0, 0, 0, now=1000.0)
        frozen_before = world.ecology.region_state(frozen_key).to_payload()
        frozen_agents_before = world.creatures_at(300, 5)

        result = world.tick(1000.0 + 86400.0)
        self.assertEqual(result["activeRegions"], 1)
        self.assertEqual(result["ecologyRegionsAdvanced"], 1)
        self.assertGreaterEqual(result["forageChanged"], 1)
        active_state = world.ecology.region_state(active_key)
        self.assertAlmostEqual(active_state.forage["grass"].biomass, 550.0)
        self.assertEqual(world.ecology.region_state(frozen_key).to_payload(), frozen_before)
        self.assertEqual(world.creatures_at(300, 5), frozen_agents_before)

        consumed = world.consume_forage(active_key, "grass", 100.0)
        self.assertAlmostEqual(consumed, 100.0)
        self.assertAlmostEqual(active_state.forage["grass"].biomass, 450.0)


class P2InterestTests(_P2TestCase):
    def test_default_ttl_and_active_region_cap_constants(self) -> None:
        config = EcologyConfig()
        self.assertEqual(config.interest_ttl_seconds, 60.0)
        self.assertEqual(config.max_active_local_regions, 16)
        self.assertEqual(DEFAULT_INTEREST_TTL_SECONDS, 60.0)
        self.assertEqual(DEFAULT_MAX_ACTIVE_LOCAL_REGIONS, 16)
        world = self._world(interest_ttl_seconds=5.0, max_active_local_regions=3)
        self.assertEqual(world.ecology.interest_ttl_seconds, 5.0)
        self.assertEqual(world.ecology.max_active_local_regions, 3)
        world.ecology.interest_ttl_seconds = 7.0
        world.ecology.max_active_local_regions = 4
        self.assertEqual(world.ecology.interest_ttl_seconds, 7.0)
        self.assertEqual(world.ecology.max_active_local_regions, 4)
        with self.assertRaises(ValueError):
            world.ecology.interest_ttl_seconds = 0
        with self.assertRaises(ValueError):
            world.ecology.max_active_local_regions = 0

    def test_interest_union_refresh_and_exact_ttl_expiry(self) -> None:
        world = self._world()
        world.register_interest_rect(0, 0, 0, 0, now=1000.0)
        world.register_interest_rect(256, 0, 256, 0, now=1010.0)
        self.assertEqual(
            world.active_local_regions(now=1059.9),
            (RegionKey("local", 0, 0), RegionKey("local", 1, 0)),
        )
        # Refresh the first region before its 60 second TTL expires.
        world.register_interest_rect(0, 0, 0, 0, now=1055.0)
        self.assertEqual(
            world.active_local_regions(now=1060.0),
            (RegionKey("local", 0, 0), RegionKey("local", 1, 0)),
        )
        self.assertEqual(
            world.active_local_regions(now=1070.0),
            (RegionKey("local", 0, 0),),
        )
        self.assertEqual(world.active_local_regions(now=1115.0), ())

    def test_active_region_cap_evicts_least_recent_deterministically(self) -> None:
        config = EcologyConfig(
            interest_ttl_seconds=10_000.0, max_active_local_regions=3
        )
        first = self._world(
            path=Path(self.temp.name) / "first.json", config=config
        )
        second = self._world(
            path=Path(self.temp.name) / "second.json", config=config
        )
        for now, x in ((1.0, 0), (2.0, 256), (3.0, 512), (4.0, 768), (5.0, 1024)):
            first.register_interest_rect(x, 0, x, 0, now=now)
            second.register_interest_rect(x, 0, x, 0, now=now)
        expected = (
            RegionKey("local", 2, 0),
            RegionKey("local", 3, 0),
            RegionKey("local", 4, 0),
        )
        self.assertEqual(first.active_local_regions(now=5.0), expected)
        self.assertEqual(second.active_local_regions(now=5.0), expected)
        # Refreshing an active region renews recency; the next new region
        # evicts the least-recently interested one.
        first.register_interest_rect(512, 0, 512, 0, now=6.0)
        first.register_interest_rect(1280, 0, 1280, 0, now=7.0)
        self.assertEqual(
            first.active_local_regions(now=7.0),
            (
                RegionKey("local", 2, 0),
                RegionKey("local", 4, 0),
                RegionKey("local", 5, 0),
            ),
        )

    def test_view_and_observe_register_their_request_rectangles(self) -> None:
        clock = [2000.0]
        world = self._world(
            actors=[
                Actor("actor-1", "human", "Human", 8, 8, 0),
                Actor("actor-2", "ai", "FarAI", 300, 8, 0),
            ],
            clock=clock,
        )

        def fake_rect(x0, y0, width, height):
            return (
                [[0] * width for _ in range(height)],
                [[True] * width for _ in range(height)],
            )

        with mock.patch.object(world, "ensure_rect", return_value=0), mock.patch.object(
            world, "_rect_tiles", side_effect=fake_rect
        ):
            world.view_snapshot("actor-1", 9, 5)
            self.assertEqual(
                world.active_local_regions(now=2000.0),
                (RegionKey("local", 0, 0),),
            )
            world.observation_snapshot("actor-2", 2)
            self.assertEqual(
                world.active_local_regions(now=2000.0),
                (
                    RegionKey("local", 0, 0),
                    RegionKey("local", 1, 0),
                ),
            )
        self.assertEqual(world.chunk_count, 0)


class P2PersistenceTests(_P2TestCase):
    def test_ecology_save_roundtrip_and_top_level_creatures_removal(self) -> None:
        world = self._world()
        world.register_interest_rect(0, 0, 0, 0, now=1000.0)
        world.tick(1060.0)
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], SAVE_FORMAT)
        for key in (
            "actors",
            "chunks",
            "entities",
            "inventories",
            "flower_regrowth",
            "ecology",
        ):
            self.assertIn(key, payload)
        self.assertNotIn("creatures", payload)
        self.assertEqual(payload["ecology"]["version"], 4)
        self.assertTrue(payload["ecology"]["local"])

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.ecology.to_payload(), world.ecology.to_payload())
        self.assertEqual(loaded.creatures, world.creatures)
        self.assertEqual(loaded.chunks, world.chunks)

    def test_old_save_without_ecology_generates_regions_on_demand(self) -> None:
        world = self._world()
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload.pop("ecology")
        payload["creatures"] = {
            "populatedChunks": ["0,0"],
            "list": [_creature("rabbit", 5, 5, "rabbit:legacy-only")],
        }
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.ecology.to_payload()["local"], [])
        self.assertEqual(loaded.creatures, ())
        loaded.register_interest_rect(0, 0, 0, 0, now=1000.0)
        self.assertNotIn(
            "rabbit:legacy-only", {creature.creature_id for creature in loaded.creatures}
        )
        self.assertTrue(loaded.creatures)


if __name__ == "__main__":
    unittest.main()
