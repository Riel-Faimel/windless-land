"""P7 individual birds: independent forage guild, flock boids, and lifecycle."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from adventure.actors import Actor
from adventure.ecology import (
    DEFAULT_BEHAVIOR_MODULES,
    DEFAULT_ECOLOGY_REGISTRY,
    EcologyConfig,
    EcologyRegistry,
    FlockTraits,
    RegionKey,
)
from adventure.ecology.defaults import BIRD_SPECIES, SEED_INSECT_SPECIES
from adventure.world import World
from adventure.tests.test_ecology_p5 import (
    BASE,
    DAY,
    _agent,
    _forge,
    _local_state,
    _payload,
    _web,
)


def _bird_registry(
    flock: FlockTraits | None = None, *, mutation_rate: float | None = None
) -> EcologyRegistry:
    module = BIRD_SPECIES
    if mutation_rate is not None:
        spec = dataclasses.replace(
            module.spec,
            genes=tuple(
                dataclasses.replace(gene, mutation_rate=mutation_rate)
                for gene in module.spec.genes
            ),
        )
        module = dataclasses.replace(module, spec=spec)
    if flock is not None:
        module = dataclasses.replace(module, flock=flock)
    return EcologyRegistry(
        (SEED_INSECT_SPECIES, module), DEFAULT_BEHAVIOR_MODULES
    )


def _bird_payload(
    entity_id: str,
    x: int,
    y: int,
    *,
    energy: float = 40.0,
    age: float = 10.0,
    genes: dict | None = None,
    state: str = "perched",
    state_until: float = BASE + 100.0 * DAY,
    next_move_at: float = 10**12,
    next_reproduce_at: float = 10**12,
    facing: str = "east",
    home: tuple[int, int] = (10, 10),
    perch: tuple[int, int] = (10, 10),
    flock_id: str = "bird:0:0",
) -> dict:
    payload = _agent(
        "bird",
        "bird",
        entity_id,
        x,
        y,
        energy=energy,
        age=age,
        genes=genes or {"activity": 0.5, "foraging": 0.5},
        next_move_at=next_move_at,
        next_reproduce_at=next_reproduce_at,
    )
    payload.update(
        {
            "facing": facing,
            "state": state,
            "stateUntil": state_until,
            "flockId": flock_id,
            "homeX": home[0],
            "homeY": home[1],
            "perchX": perch[0],
            "perchY": perch[1],
        }
    )
    return payload


def _bird_local(
    agents: list[dict],
    *,
    seeds: float = 1000.0,
    g_max: float = 2000.0,
    regen: float = 0.0,
    grass: float | None = None,
    web: bool = True,
    populations: dict | None = None,
) -> dict:
    forage = {
        "seeds_insects": {
            "gMax": g_max,
            "biomass": seeds,
            "regenerationRate": regen,
        }
    }
    if grass is not None:
        forage["grass"] = _forge(grass, 2000.0)
    return _local_state(
        agents=agents,
        forage=forage,
        populations=populations or {"bird": len(agents)},
        food_web=(
            _web(("seeds_insects", "bird"), (("seeds_insects", "bird"),))
            if web
            else None
        ),
    )


class _P7TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"

    def _world(
        self,
        payload: dict | None = None,
        *,
        registry: EcologyRegistry | None = None,
        seed: str = "p7-test",
        path: Path | None = None,
    ) -> World:
        world = World(
            seed=seed,
            save_path=path or self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology=payload,
            ecology_registry=registry or _bird_registry(),
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )
        return world

    def _activate_tick(self, world: World, seconds: float) -> dict:
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        return world.tick(BASE + seconds)

    def _state(self, world: World):
        return world.ecology.region_state(RegionKey("local", 0, 0))

    def _birds(self, world: World):
        return [
            creature
            for creature in self._state(world).agents.creatures
            if creature.creature_kind == "bird"
        ]


class P7BirdFeedingTests(_P7TestCase):
    def test_bird_consumes_only_seeds_insects_and_gains_energy(self) -> None:
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=20.0, state="foraging"
        )
        local = _bird_local([bird], seeds=1000.0, grass=500.0)
        world = self._world(_payload([local]), registry=DEFAULT_ECOLOGY_REGISTRY)
        self._activate_tick(world, DAY)
        state = self._state(world)
        after = state.agents.get("bird:0:0:0:0")
        self.assertGreater(after.energy, 20.0)
        self.assertLess(state.forage["seeds_insects"].biomass, 1000.0)
        self.assertEqual(state.forage["grass"].biomass, 500.0)
        self.assertEqual(state.populations["bird"], 1)

    def test_missing_web_link_blocks_seed_feeding(self) -> None:
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=20.0, state="foraging"
        )
        local = _bird_local([bird], seeds=1000.0)
        # The web still has both species, but no seeds_insects -> bird link.
        local["foodWeb"] = _web(("seeds_insects", "bird"), ())
        world = self._world(_payload([local]))
        self._activate_tick(world, DAY * 0.25)
        state = self._state(world)
        after = state.agents.get("bird:0:0:0:0")
        self.assertIsNotNone(after)
        self.assertLess(after.energy, 20.0)
        self.assertEqual(state.forage["seeds_insects"].biomass, 1000.0)

    def test_flight_costs_more_than_foraging_and_perching(self) -> None:
        flying = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=40.0, state="flying"
        )
        perched = _bird_payload(
            "bird:0:0:0:1", 20, 10, energy=40.0, state="perched"
        )
        foraging = _bird_payload(
            "bird:0:0:0:2", 30, 10, energy=40.0, state="foraging"
        )
        local = _bird_local(
            [flying, perched, foraging], seeds=0.0, g_max=2000.0
        )
        world = self._world(_payload([local]))
        self._activate_tick(world, 100.0)
        state = self._state(world)
        f = state.agents.get("bird:0:0:0:0")
        p = state.agents.get("bird:0:0:0:1")
        g = state.agents.get("bird:0:0:0:2")
        self.assertLess(f.energy, g.energy)
        self.assertLess(g.energy, p.energy)

    def test_default_guild_is_independent_and_bird_is_not_fox_prey(self) -> None:
        bird = DEFAULT_ECOLOGY_REGISTRY.get_species("bird")
        fox = DEFAULT_ECOLOGY_REGISTRY.get_species("fox")
        self.assertEqual(bird.population.forage_species, "seeds_insects")
        self.assertIsNone(bird.population.prey_species)
        self.assertEqual(fox.population.prey_species, "rabbit")
        self.assertIsNotNone(bird.spec.energy)

    def test_starvation_removes_bird_without_target_refill(self) -> None:
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=0.1, state="perched"
        )
        local = _bird_local([bird], seeds=0.0, g_max=2000.0)
        world = self._world(_payload([local]))
        result = self._activate_tick(world, DAY)
        state = self._state(world)
        self.assertEqual(result["creaturesDied"], 1)
        self.assertEqual(state.populations["bird"], 0)
        self.assertEqual(self._birds(world), [])
        result = world.tick(BASE + 2.0 * DAY)
        self.assertEqual(result["creaturesBorn"], 0)
        self.assertEqual(state.populations["bird"], 0)


class P7FlockBoidTests(_P7TestCase):
    def _two_birds(self, registry: EcologyRegistry, *, second_facing: str = "east"):
        first = _bird_payload(
            "bird:0:0:0:0", 10, 10, facing="east", state="flying",
            next_move_at=BASE,
        )
        second = _bird_payload(
            "bird:0:0:0:1", 11, 10, facing=second_facing, state="flying",
            next_move_at=BASE,
        )
        local = _bird_local([first, second], seeds=1000.0)
        return self._world(_payload([local]), registry=registry)

    def test_separation_moves_close_birds_apart(self) -> None:
        flock = FlockTraits(
            separation_weight=1.0,
            alignment_weight=0.0,
            cohesion_weight=0.0,
            wander_weight=0.0,
            home_weight=0.0,
            separation_radius=3.0,
            neighborhood_radius=8.0,
            max_group_size=6,
        )
        world = self._two_birds(_bird_registry(flock))
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        state = self._state(world)
        a = state.agents.get("bird:0:0:0:0")
        b = state.agents.get("bird:0:0:0:1")
        self.assertGreater(b.x - a.x, 1)

    def test_alignment_turns_a_bird_toward_neighbor_heading(self) -> None:
        flock = FlockTraits(
            separation_weight=0.0,
            alignment_weight=1.0,
            cohesion_weight=0.0,
            wander_weight=0.0,
            home_weight=0.0,
            separation_radius=0.5,
            neighborhood_radius=8.0,
            max_group_size=6,
        )
        world = self._two_birds(_bird_registry(flock), second_facing="north")
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        state = self._state(world)
        first = state.agents.get("bird:0:0:0:0")
        second = state.agents.get("bird:0:0:0:1")
        # Each bird aligns to its neighbour's heading, not to its own.
        self.assertEqual(first.facing, "north")
        self.assertEqual(second.facing, "east")
        self.assertGreater(second.x, 11)

    def test_cohesion_reduces_distance_between_separated_birds(self) -> None:
        flock = FlockTraits(
            separation_weight=0.0,
            alignment_weight=0.0,
            cohesion_weight=1.0,
            wander_weight=0.0,
            home_weight=0.0,
            separation_radius=0.5,
            neighborhood_radius=10.0,
            max_group_size=6,
        )
        first = _bird_payload(
            "bird:0:0:0:0", 10, 10, facing="east", state="flying",
            next_move_at=BASE,
        )
        second = _bird_payload(
            "bird:0:0:0:1", 14, 10, facing="east", state="flying",
            next_move_at=BASE,
        )
        local = _bird_local([first, second], seeds=1000.0)
        world = self._world(
            _payload([local]), registry=_bird_registry(flock)
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        state = self._state(world)
        a = state.agents.get("bird:0:0:0:0")
        b = state.agents.get("bird:0:0:0:1")
        self.assertLess(b.x - a.x, 4)

    def test_home_attraction_steers_an_outside_bird_home(self) -> None:
        flock = FlockTraits(
            separation_weight=0.0,
            alignment_weight=0.0,
            cohesion_weight=0.0,
            wander_weight=0.0,
            home_weight=1.0,
            home_radius=2.0,
            max_group_size=6,
        )
        bird = _bird_payload(
            "bird:0:0:0:0", 20, 20, state="flying",
            next_move_at=BASE, home=(10, 10)
        )
        local = _bird_local([bird], seeds=1000.0)
        world = self._world(
            _payload([local]), registry=_bird_registry(flock)
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        after = self._state(world).agents.get("bird:0:0:0:0")
        self.assertLess(
            abs(after.x - 10) + abs(after.y - 10), 20
        )

    def test_state_machine_flies_perches_and_forages(self) -> None:
        flock = FlockTraits(
            perch_duration_min_seconds=1.0,
            perch_duration_max_seconds=1.0,
            flight_duration_min_seconds=1.0,
            flight_duration_max_seconds=1.0,
        )
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=40.0,
            state="perched", state_until=BASE,
        )
        local = _bird_local([bird], seeds=1000.0)
        world = self._world(
            _payload([local]), registry=_bird_registry(flock)
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 0.1)
        state = self._state(world)
        self.assertEqual(state.agents.get("bird:0:0:0:0").behavior_state, "flying")
        world.tick(BASE + 2.0)
        self.assertEqual(self._state(world).agents.get("bird:0:0:0:0").behavior_state, "perched")

        hungry = _bird_payload(
            "bird:0:0:0:1", 20, 20, energy=20.0,
            state="perched", state_until=BASE, next_reproduce_at=10**12,
        )
        local = _bird_local([hungry], seeds=1000.0)
        world = self._world(
            _payload([local]), registry=_bird_registry(flock)
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 0.1)
        self.assertEqual(self._state(world).agents.get("bird:0:0:0:1").behavior_state, "foraging")

        satiated = _bird_payload(
            "bird:0:0:0:2", 30, 30, energy=49.0,
            state="foraging", state_until=BASE + DAY,
        )
        local = _bird_local([satiated], seeds=1000.0)
        world = self._world(
            _payload([local]), registry=_bird_registry(flock)
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        self.assertEqual(self._state(world).agents.get("bird:0:0:0:2").behavior_state, "perched")


class P7BirdLifecycleTests(_P7TestCase):
    def test_two_mature_parents_birth_two_children_and_inherit(self) -> None:
        first = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=40.0, age=10.0,
            genes={"activity": 0.1, "foraging": 0.2}, next_reproduce_at=0.0,
            next_move_at=10**12,
        )
        second = _bird_payload(
            "bird:0:0:0:1", 11, 10, energy=40.0, age=10.0,
            genes={"activity": 0.9, "foraging": 0.8}, next_reproduce_at=0.0,
            next_move_at=10**12,
        )
        local = _bird_local([first, second], seeds=2000.0)
        world = self._world(
            _payload([local]),
            registry=_bird_registry(mutation_rate=0.0),
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        result = world.tick(BASE + 1.0)
        state = self._state(world)
        birds = state.agents.creatures
        self.assertEqual(result["creaturesBorn"], 2)
        self.assertEqual(len(birds), 4)
        self.assertEqual(state.populations["bird"], 4)
        for bird in birds:
            if bird.creature_id not in ("bird:0:0:0:0", "bird:0:0:0:1"):
                self.assertEqual(bird.age, 0.0)
                self.assertAlmostEqual(bird.energy, 60.0 * 0.35)
                self.assertIsNotNone(bird.behavior_state)
                self.assertIsNotNone(bird.home_x)
                self.assertIsNotNone(bird.perch_x)
                self.assertEqual(set(bird.genes), {"activity", "foraging"})
                self.assertGreaterEqual(bird.genes["activity"], 0.1)
                self.assertLessEqual(bird.genes["activity"], 0.9)
                self.assertGreaterEqual(bird.genes["foraging"], 0.2)
                self.assertLessEqual(bird.genes["foraging"], 0.8)

    def test_group_cap_limits_bird_births_without_refill(self) -> None:
        birds = [
            _bird_payload(
                f"bird:0:0:0:{index}",
                10 + index,
                10 + index,
                energy=40.0,
                age=10.0,
                next_reproduce_at=0.0,
            )
            for index in range(5)
        ]
        local = _bird_local(birds, seeds=1000.0)
        world = self._world(_payload([local]))
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        result = world.tick(BASE + 1.0)
        state = self._state(world)
        self.assertEqual(result["creaturesBorn"], 1)
        self.assertEqual(len(self._birds(world)), 6)
        self.assertEqual(state.populations["bird"], 6)


class P7PersistenceMigrationTests(_P7TestCase):
    def test_p7_fields_save_and_roundtrip(self) -> None:
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=35.0, age=7.0,
            state="foraging", state_until=BASE + 42.0,
        )
        local = _bird_local([bird], seeds=500.0)
        world = self._world(_payload([local]))
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 1.0)
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["ecology"]["version"], 4)
        payload_bird = payload["ecology"]["local"][0]["agents"][0]
        for field in (
            "energy", "age", "genes", "state", "stateUntil",
            "flockId", "homeX", "homeY", "perchX", "perchY",
        ):
            self.assertIn(field, payload_bird)
        loaded = World.load(
            self.save_path,
            ecology_registry=_bird_registry(),
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
        )
        before = self._state(world).agents.get("bird:0:0:0:0")
        after = self._state(loaded).agents.get("bird:0:0:0:0")
        self.assertEqual(before.to_dict(), after.to_dict())
        self.assertEqual(loaded.ecology.to_payload(), world.ecology.to_payload())

    def test_v1_v2_v3_legacy_bird_agents_migrate_deterministically(self) -> None:
        for version in (1, 2, 3):
            with self.subTest(version=version):
                local = _local_state(
                    agents=[
                        _agent(
                            "bird", "bird", f"bird:0:0:0:{index}",
                            10 + index, 10,
                            energy=None,
                        )
                        for index in range(2)
                    ],
                    forage={"seeds_insects": _forge(500.0, 1000.0)},
                    populations={"bird": 1},
                    food_web=(
                        _web(("seeds_insects", "bird"), (("seeds_insects", "bird"),))
                        if version == 3
                        else None
                    ),
                )
                # Legacy P5 bird payloads do not carry a species/energy field.
                for item in local["agents"]:
                    for key in ("species", "age", "genes"):
                        item.pop(key, None)
                path = Path(self.temp.name) / f"legacy-{version}.json"
                world = self._world(
                    _payload([local], version=version), path=path
                )
                state = self._state(world)
                birds = self._birds(world)
                self.assertEqual(len(birds), 2)
                self.assertEqual(state.populations["bird"], 2)
                self.assertEqual(
                    (state.food_web is None), version in (1, 2)
                )
                self.assertEqual(
                    state.forage["seeds_insects"].biomass, 500.0
                )
                for bird in birds:
                    self.assertEqual(bird.species_key, "bird")
                    self.assertIsNotNone(bird.energy)
                    self.assertIsNotNone(bird.behavior_state)
                    self.assertEqual(set(bird.genes), {"activity", "foraging"})
                    self.assertIsNotNone(bird.home_x)
                    self.assertIsNotNone(bird.perch_x)
                # A second identical load is byte-for-byte deterministic.
                world2 = self._world(
                    _payload([local], version=version),
                    path=Path(self.temp.name) / f"legacy-{version}-b.json",
                )
                self.assertEqual(
                    [b.to_dict() for b in self._birds(world)],
                    [b.to_dict() for b in self._birds(world2)],
                )
                world.save()
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["ecology"]["version"], 4)


class P7DefaultDynamicsTests(_P7TestCase):
    def _default_world(self, seed: str, path: Path) -> World:
        return World(
            seed=seed,
            save_path=path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )

    def test_default_birds_are_two_to_six_and_stay_small_groups(self) -> None:
        for seed in ("performance", "api-test", "first"):
            with self.subTest(seed=seed):
                world = self._default_world(
                    seed, Path(self.temp.name) / f"{seed}-p7.json"
                )
                initial_state = world.ecology.region_state(
                    RegionKey("local", 0, 0), now=BASE
                )
                initial_birds = [
                    c for c in initial_state.agents.creatures if c.kind == "bird"
                ]
                self.assertGreaterEqual(len(initial_birds), 2)
                self.assertLessEqual(len(initial_birds), 6)
                self.assertEqual(
                    initial_state.populations["bird"], len(initial_birds)
                )
                self.assertTrue(
                    any(
                        (link.prey, link.consumer) == ("seeds_insects", "bird")
                        for link in initial_state.food_web.links
                    )
                )
                world.register_interest_rect(0, 0, 0, 0, now=BASE)
                states = set()
                for day in range(1, 11):
                    world.tick(BASE + day * DAY)
                    state = world.ecology.region_state(RegionKey("local", 0, 0))
                    live = [c for c in state.agents.creatures if c.kind == "bird"]
                    self.assertEqual(state.populations["bird"], len(live))
                    self.assertLessEqual(len(live), 6)
                    self.assertGreaterEqual(len(live), 0)
                    states.update(c.behavior_state for c in live)
                self.assertIn("flying", states)
                self.assertIn("foraging", states)
                self.assertIn("perched", states)
                for bird in self._birds(world):
                    self.assertIsNotNone(bird.energy)
                    self.assertIsNotNone(bird.home_x)
                    self.assertIsNotNone(bird.perch_x)
                    self.assertTrue(
                        world.ecology._estimator.is_land(
                            bird.home_x, bird.home_y
                        )
                    )
                    self.assertTrue(
                        world.ecology._estimator.is_land(
                            bird.perch_x, bird.perch_y
                        )
                    )

    def test_default_birds_are_deterministic(self) -> None:
        birds = []
        for index in range(2):
            world = self._default_world(
                "performance",
                Path(self.temp.name) / f"determinism-{index}.json",
            )
            world.register_interest_rect(0, 0, 0, 0, now=BASE)
            for day in range(1, 4):
                world.tick(BASE + day * DAY)
            birds.append(
                [
                    c.to_dict()
                    for c in world.creatures
                    if c.creature_kind == "bird"
                ]
            )
        self.assertEqual(birds[0], birds[1])

    def test_inactive_bird_region_stays_frozen(self) -> None:
        bird = _bird_payload(
            "bird:0:0:0:0", 10, 10, energy=40.0, state="flying",
            next_move_at=BASE,
        )
        local = _bird_local([bird], seeds=1000.0)
        world = self._world(_payload([local]))
        before = self._state(world).agents.get("bird:0:0:0:0").to_dict()
        world.tick(BASE + DAY)
        self.assertEqual(
            self._state(world).agents.get("bird:0:0:0:0").to_dict(), before
        )
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + DAY)
        after = self._state(world).agents.get("bird:0:0:0:0")
        self.assertNotEqual(after.to_dict(), before)
        self.assertLess(after.energy, 40.0)


if __name__ == "__main__":
    unittest.main()
