"""P8 tests: lazy offline catch-up, macro fox migration and interest persistence."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from adventure.actors import Actor
from adventure.ecology import (
    ECOLOGY_VERSION,
    EcologyConfig,
    FoodWeb,
    RegionKey,
)
from adventure.world import World

DAY = 86400.0
BASE = 1000.0


class _P8TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "world.json"

    def _world(
        self,
        *,
        seed: str = "performance",
        path: Path | None = None,
        ttl: float = 60.0,
        max_active: int = 16,
        clock: float = BASE,
        **config_kwargs,
    ) -> World:
        return World(
            seed=seed,
            save_path=path or self.path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=ttl,
                max_active_local_regions=max_active,
                **config_kwargs,
            ),
            ecology_clock=lambda: clock,
        )

    @staticmethod
    def _host_fox(world: World):
        if not world.ecology.macro_states():
            world.ecology.region_state(RegionKey("local", 1, 0), now=BASE)
        macro = next(
            state
            for state in world.ecology.macro_states()
            if state.populations.get("fox", 0) > 0
        )
        return macro, macro.home_local["fox"]

    def _activate_and_tick(
        self, world: World, now: float, region: RegionKey | None = None
    ) -> dict:
        region = region or RegionKey("local", 0, 0)
        world.register_interest_rect(
            region.origin[0], region.origin[1],
            region.origin[0], region.origin[1], now=now - 1.0,
        )
        return world.tick(now)


class P8OfflineTests(_P8TestCase):
    def test_lazy_catch_up_changes_forage_and_energy_but_not_while_inactive(self) -> None:
        world = self._world()
        state = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        before = (
            state.populations.copy(),
            state.forage["grass"].biomass,
            state.forage["seeds_insects"].biomass,
            {c.creature_id: (c.energy, c.age) for c in state.agents.creatures},
        )
        # Let the TTL expire; inactive is still frozen until reactivation.
        expired = world.tick(BASE + 100.0)
        self.assertEqual(expired["activeRegions"], 0)
        self.assertEqual(expired["offlineRegionsAdvanced"], 0)
        self.assertEqual(state.populations, before[0])
        self.assertEqual(state.forage["grass"].biomass, before[1])

        target = BASE + 1.0 * DAY
        world.register_interest_rect(0, 0, 0, 0, now=target - 1.0)
        result = world.tick(target)
        self.assertEqual(result["activeRegions"], 1)
        self.assertEqual(result["offlineRegionsAdvanced"], 1)
        self.assertGreater(result["offlineAgentSteps"], 0)
        self.assertNotEqual(state.forage["grass"].biomass, before[1])
        self.assertNotEqual(state.forage["seeds_insects"].biomass, before[2])
        after_energies = {c.creature_id: c.energy for c in state.agents.creatures}
        shared = set(after_energies) & set(before[3])
        self.assertTrue(shared)
        self.assertTrue(
            any(abs(after_energies[key] - before[3][key][0]) > 1e-6 for key in shared)
        )
        self.assertEqual(
            state.populations.get("rabbit", 0),
            sum(1 for c in state.agents.creatures if c.kind == "rabbit"),
        )
        self.assertEqual(
            state.populations.get("bird", 0),
            sum(1 for c in state.agents.creatures if c.kind == "bird"),
        )

    def test_long_gaps_are_bounded_and_extinction_does_not_revive(self) -> None:
        world = self._world()
        state = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        self.assertTrue(state.agents.creatures)

        now = BASE + 1.0
        for _ in range(3):
            # Expire, then reactivate at a much later target time.
            world.tick(now + 100.0)
            now = now + 30.0 * DAY
            world.register_interest_rect(0, 0, 0, 0, now=now - 1.0)
            result = world.tick(now)
            self.assertEqual(result["offlineRegionsAdvanced"], 1)
            self.assertLessEqual(
                len(state.agents.creatures), world.ecology._config.offline_agent_budget
            )
            for creature in state.agents.creatures:
                self.assertTrue(math.isfinite(creature.energy))
                self.assertLessEqual(creature.energy, 100.0)
            self.assertEqual(
                state.populations.get("rabbit", 0),
                sum(1 for c in state.agents.creatures if c.kind == "rabbit"),
            )
        self.assertLessEqual(
            len(state.agents.creatures), world.ecology._config.offline_agent_budget
        )

        # Extinction is absorbing; no target refill happens offline.
        for creature in list(state.agents.creatures):
            state.agents.remove(creature.creature_id)
        world.ecology._sync_life_populations(state, state.key)
        before = dict(state.populations)
        world.tick(now + 100.0)
        now = now + 30.0 * DAY
        world.register_interest_rect(0, 0, 0, 0, now=now - 1.0)
        result = world.tick(now)
        self.assertEqual(result["offlineRegionsAdvanced"], 1)
        self.assertEqual(state.agents.creatures, ())
        self.assertEqual(
            {key: state.populations.get(key, 0) for key in before},
            {key: 0 for key in before},
        )

    def test_offline_keeps_genes_and_is_deterministic_across_save(self) -> None:
        stats = []
        for index in range(2):
            world = self._world(
                path=Path(self.temp.name) / f"deterministic-{index}.json"
            )
            state = world.ecology.region_state(
                RegionKey("local", 0, 0), now=BASE
            )
            world.register_interest_rect(0, 0, 0, 0, now=BASE)
            world.tick(BASE + 1.0)
            before_genes = {
                c.creature_id: dict(c.genes) for c in state.agents.creatures
            }
            world.tick(BASE + 100.0)
            target = BASE + 1.0 * DAY
            world.register_interest_rect(0, 0, 0, 0, now=target - 1.0)
            world.tick(target)
            for creature in state.agents.creatures:
                if creature.creature_id in before_genes:
                    self.assertEqual(
                        dict(creature.genes), before_genes[creature.creature_id]
                    )
            stats.append(
                (
                    state.agents.to_list(),
                    {key: value.to_payload() for key, value in state.forage.items()},
                )
            )
        self.assertEqual(stats[0], stats[1])
        world.save()
        loaded = World.load(
            world.save_path, ecology_clock=lambda: BASE
        )
        self.assertEqual(loaded.ecology.to_payload(), world.ecology.to_payload())

    def test_offline_catch_up_has_an_agent_budget(self) -> None:
        world = self._world(
            offline_agent_budget=4, offline_max_births_per_region=2
        )
        state = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        self.assertGreater(len(state.agents.creatures), 4)
        world.tick(BASE + 100.0)
        target = BASE + 1.0 * DAY
        world.register_interest_rect(0, 0, 0, 0, now=target - 1.0)
        result = world.tick(target)
        self.assertEqual(result["offlineRegionsAdvanced"], 1)
        self.assertLessEqual(len(state.agents.creatures), 4)


class P8MigrationTests(_P8TestCase):
    def test_fox_moves_to_real_rabbit_host_conserving_individual(self) -> None:
        world = self._world()
        macro, host = self._host_fox(world)
        self.assertEqual(host, RegionKey("local", 1, 0))
        host_state = world.ecology.region_state(host, now=BASE)
        fox = next(c for c in host_state.agents.creatures if c.kind == "fox")
        bird_ids = {
            c.creature_id for c in host_state.agents.creatures if c.kind == "bird"
        }
        for rabbit in [
            c for c in host_state.agents.creatures if c.kind == "rabbit"
        ]:
            host_state.agents.remove(rabbit.creature_id)
        world.ecology._sync_life_populations(host_state, host)
        self.assertNotIn(RegionKey("local", 0, 0), {s.key for s in world.ecology.local_states()})

        world.register_interest_rect(256, 0, 256, 0, now=BASE)
        result = world.tick(BASE + 1.0)
        self.assertEqual(result["predatorMigrations"], 1)
        target = macro.home_local["fox"]
        self.assertEqual(target, RegionKey("local", 0, 0))
        target_state = world.ecology.region_state(target)
        self.assertIsNotNone(target_state.food_web)
        self.assertEqual(
            sum(1 for s in world.ecology.local_states()
                for c in s.agents.creatures if c.kind == "fox"),
            1,
        )
        self.assertEqual(macro.populations["fox"], 1)
        self.assertEqual(
            sum(1 for c in target_state.agents.creatures if c.kind == "fox"), 1
        )
        self.assertEqual(
            sum(1 for c in host_state.agents.creatures if c.kind == "fox"), 0
        )
        moved = next(c for c in target_state.agents.creatures if c.kind == "fox")
        self.assertEqual(moved.creature_id, fox.creature_id)
        self.assertTrue(bird_ids.issubset({c.creature_id for c in host_state.agents.creatures}))
        self.assertGreater(macro.migration_cooldown["fox"], BASE + 1.0)

        # Cooldown prevents another teleport on the next tick.
        second = world.tick(BASE + 2.0)
        self.assertEqual(second["predatorMigrations"], 0)
        self.assertEqual(macro.home_local["fox"], target)

        world.save()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["ecology"]["version"], ECOLOGY_VERSION)
        macro_payload = next(
            entry for entry in saved["ecology"]["macro"]
            if entry.get("homeLocal", {}).get("fox") == "0,0"
        )
        self.assertIn("migrationCooldown", macro_payload)
        loaded = World.load(
            self.path,
            ecology_clock=lambda: BASE + 10.0,
        )
        loaded_macro = next(
            state for state in loaded.ecology.macro_states()
            if state.populations.get("fox", 0) > 0
        )
        self.assertEqual(loaded_macro.home_local["fox"], target)
        self.assertIn("fox", loaded_macro.migration_cooldown)

    def test_missing_macro_prey_link_does_not_migrate_or_eat_birds(self) -> None:
        world = self._world()
        macro, host = self._host_fox(world)
        host_state = world.ecology.region_state(host, now=BASE)
        bird_ids = {
            c.creature_id for c in host_state.agents.creatures if c.kind == "bird"
        }
        for rabbit in [
            c for c in host_state.agents.creatures if c.kind == "rabbit"
        ]:
            host_state.agents.remove(rabbit.creature_id)
        world.ecology._sync_life_populations(host_state, host)
        payload = macro.food_web.to_payload()
        payload["links"] = [
            link for link in payload["links"]
            if not (link["prey"] == "rabbit" and link["consumer"] == "fox")
        ]
        macro.food_web = FoodWeb.from_payload(payload)

        world.register_interest_rect(host.origin[0], host.origin[1],
                                       host.origin[0], host.origin[1], now=BASE)
        result = world.tick(BASE + 1.0)
        self.assertEqual(result["predatorMigrations"], 0)
        self.assertEqual(macro.home_local["fox"], host)
        self.assertTrue(
            any(c.kind == "fox" for c in host_state.agents.creatures)
        )
        self.assertTrue(bird_ids.issubset({c.creature_id for c in host_state.agents.creatures}))
        self.assertEqual(
            sum(1 for s in world.ecology.local_states()
                for c in s.agents.creatures if c.kind == "fox"),
            1,
        )

    def test_inactive_host_can_migrate_to_an_active_rabbit_host(self) -> None:
        world = self._world()
        macro, host = self._host_fox(world)
        host_state = world.ecology.region_state(host, now=BASE)
        for rabbit in [
            c for c in host_state.agents.creatures if c.kind == "rabbit"
        ]:
            host_state.agents.remove(rabbit.creature_id)
        world.ecology._sync_life_populations(host_state, host)
        # Host is never registered active; activate the other local instead.
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        result = world.tick(BASE + 1.0)
        self.assertEqual(result["predatorMigrations"], 1)
        self.assertEqual(macro.home_local["fox"], RegionKey("local", 0, 0))
        target_state = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(
            sum(1 for c in target_state.agents.creatures if c.kind == "fox"), 1
        )


class P8InterestPersistenceTests(_P8TestCase):
    def test_interest_payload_save_load_prunes_with_clock_and_restores_cap(self) -> None:
        world = self._world(ttl=60.0, max_active=2)
        for x, now in ((0, BASE), (256, BASE + 1), (512, BASE + 2)):
            world.register_interest_rect(x, 0, x, 0, now=now)
        self.assertEqual(
            [key.x for key in world.ecology.active_local_regions(now=BASE + 2)],
            [1, 2],
        )
        payload = world.ecology.to_payload()["interest"]
        self.assertEqual(payload["maxActiveLocalRegions"], 2)
        self.assertEqual(payload["sequence"], 3)
        self.assertEqual(payload["evictions"], 1)
        world.save()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("interest", raw["ecology"])

        loaded = World.load(
            self.path,
            ecology_clock=lambda: BASE + 10.0,
        )
        self.assertEqual(
            [key.x for key in loaded.ecology.active_local_regions(now=BASE + 10)],
            [1, 2],
        )
        self.assertEqual(loaded.ecology.max_active_local_regions, 2)
        self.assertEqual(loaded.ecology._interest.sequence, 3)
        self.assertEqual(loaded.ecology._interest.evictions, 1)

        expired = World.load(
            self.path,
            ecology_clock=lambda: BASE + 100.0,
        )
        self.assertEqual(expired.ecology.active_local_regions(now=BASE + 100), ())
        self.assertEqual(expired.ecology.to_payload()["interest"]["records"], [])

        self.assertEqual(loaded.ecology.clear_interest(now=BASE + 10), 2)
        self.assertEqual(loaded.ecology.active_local_regions(now=BASE + 10), ())
        self.assertEqual(loaded.ecology.to_payload()["interest"]["records"], [])

    def test_old_payload_without_interest_starts_empty(self) -> None:
        world = self._world()
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.save()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        raw["ecology"].pop("interest", None)
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        loaded = World.load(
            self.path,
            ecology_clock=lambda: BASE + 1.0,
        )
        self.assertEqual(loaded.ecology.active_local_regions(now=BASE + 1.0), ())


class P8VersionCompatibilityTests(_P8TestCase):
    def test_v4_payload_without_p8_fields_loads_and_does_not_retroactively_catch_up(self) -> None:
        world = self._world()
        state = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        before_ids = {c.creature_id for c in state.agents.creatures}
        world.save()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        raw["ecology"]["version"] = 4
        raw["ecology"].pop("interest", None)
        for entry in raw["ecology"]["local"] + raw["ecology"]["macro"]:
            entry.pop("updatedAt", None)
            entry.pop("migrationCooldown", None)
        self.path.write_text(json.dumps(raw), encoding="utf-8")

        loaded = World.load(
            self.path,
            ecology_clock=lambda: BASE + 30.0 * DAY,
        )
        loaded_state = loaded.ecology.region_state(
            RegionKey("local", 0, 0), now=BASE + 30.0 * DAY
        )
        self.assertEqual(
            {c.creature_id for c in loaded_state.agents.creatures}, before_ids
        )
        self.assertEqual(
            loaded.ecology.active_local_regions(now=BASE + 30.0 * DAY), ()
        )
        # Legacy payload gets the old freeze-reset, not a retroactive gap.
        loaded.register_interest_rect(
            0, 0, 0, 0, now=BASE + 30.0 * DAY
        )
        result = loaded.tick(BASE + 30.0 * DAY + 1.0)
        self.assertEqual(result["offlineRegionsAdvanced"], 0)

    def test_debug_summary_reports_active_inactive_and_counters(self) -> None:
        world = self._world(ttl=60.0, max_active=16)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        world.register_interest_rect(256, 0, 256, 0, now=BASE + 1.0)
        summary = world.ecology.debug_summary(now=BASE + 1.0)
        self.assertEqual(summary["version"], ECOLOGY_VERSION)
        self.assertGreaterEqual(summary["knownLocalRegions"], 2)
        self.assertEqual(summary["activeLocalRegions"], 2)
        self.assertGreaterEqual(summary["inactiveLocalRegions"], 0)
        self.assertEqual(summary["interestRecords"], 2)
        for field in (
            "offlinePendingRegions",
            "interestSequence",
            "interestEvictions",
            "offlineCatchups",
            "offlineAgentSteps",
            "offlineBirths",
            "offlineDeaths",
            "offlinePredationKills",
            "predatorMigrations",
            "migrationCooldowns",
        ):
            self.assertIn(field, summary)


if __name__ == "__main__":
    unittest.main()
