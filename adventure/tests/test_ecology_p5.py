"""P5 individual energy, feeding, reproduction and inheritance tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from adventure.actors import Actor
from adventure.creatures import MovementTraits
from adventure.ecology import (
    DEFAULT_BEHAVIOR_MODULES,
    DEFAULT_ECOLOGY_REGISTRY,
    EcologyConfig,
    EcologyRegistry,
    ForageTraits,
    LifeHistoryTraits,
    PopulationTraits,
    RegionKey,
)
from adventure.ecology.core.spec import (
    GENE_INHERITANCE_BLEND,
    GENE_INHERITANCE_PICK,
    REPRESENTATION_AGENT,
    REPRESENTATION_FIELD,
    ROLE_CONSUMER,
    ROLE_PRODUCER,
    EnergySpec,
    GeneSpec,
    HabitatRule,
    ReproductionSpec,
    SpeciesSpec,
)
from adventure.ecology.lifecycle import (
    default_gene_combination,
    inherit_genes,
    initial_gene_values,
    validate_gene_values,
)
from adventure.errors import SaveError
from adventure.seeds import seed_value
from adventure.terrain.root.derive import SeedTree
from adventure.world import World

DAY = 86400.0
BASE = 1000.0


def _module(spec, *, forage=None, population=None, movement=None, life_history=None):
    return SimpleNamespace(
        spec=spec,
        forage=forage,
        population=population,
        movement=movement,
        life_history=life_history,
    )


def _genes(mutation_rate: float = 0.0):
    return (
        GeneSpec(
            key="activity",
            initial=0.5,
            minimum=0.0,
            maximum=1.0,
            mutation_rate=mutation_rate,
            mutation_sigma=0.2,
            inheritance=GENE_INHERITANCE_BLEND,
        ),
        GeneSpec(
            key="foraging",
            initial=0.5,
            minimum=0.0,
            maximum=1.0,
            mutation_rate=mutation_rate,
            mutation_sigma=0.2,
            inheritance=GENE_INHERITANCE_PICK,
        ),
    )


def _producer():
    return _module(
        SpeciesSpec(
            key="grassx",
            name="Grass X",
            role=ROLE_PRODUCER,
            representation=REPRESENTATION_FIELD,
            habitat=HabitatRule(terrains=("grass", "wetland")),
            mass=0.01,
            behavior="field_producer",
            render_key="grassx",
            food_tags=("grassx",),
        ),
        forage=ForageTraits(
            terrain_keys=("grass", "wetland"),
            land_cover=0.5,
            max_biomass_per_cell=1.0,
            regeneration_rate=0.05,
            initial_fraction=0.5,
        ),
    )


def _movement():
    return MovementTraits(
        flies=True,
        cadence_base=10000.0,
        cadence_span=0.0,
        turn_chance=0.0,
        stride_options=(1,),
        stride_weights=(1.0,),
    )


def _grazer(mutation_rate: float = 0.0):
    return _module(
        SpeciesSpec(
            key="grazerx",
            name="Grazer X",
            role=ROLE_CONSUMER,
            representation=REPRESENTATION_AGENT,
            habitat=HabitatRule(terrains=("grass", "wetland")),
            mass=2.0,
            behavior="grazer",
            render_key="rabbit",
            food_tags=("grazerx",),
            diet_tags=("grassx",),
            energy=EnergySpec(maintenance=2.0, activity=1.0, max_reserve=20.0),
            reproduction=ReproductionSpec(
                min_age=2.0, energy_threshold=10.0, litter_size=2, interval=10.0
            ),
            genes=_genes(mutation_rate),
        ),
        population=PopulationTraits(
            region_scale="local",
            forage_species="grassx",
            efficiency=0.1,
            daily_demand=5.0,
            occupancy_min=0.5,
            occupancy_max=1.0,
            units_per_individual=1,
            turnover_rate=0.1,
        ),
        movement=_movement(),
        life_history=LifeHistoryTraits(
            initial_energy_fraction=0.65,
            initial_age_fraction_min=0.5,
            initial_age_fraction_max=0.9,
            assimilation_efficiency=0.5,
            max_intake_multiplier=1.0,
            rest_activity_fraction=0.25,
            reproduction_cost=3.0,
            newborn_energy_fraction=0.25,
            feeding_interval_days=0.0,
            activity_gene="activity",
            foraging_gene="foraging",
        ),
    )


def _predator(mutation_rate: float = 0.0):
    return _module(
        SpeciesSpec(
            key="predatorx",
            name="Predator X",
            role=ROLE_CONSUMER,
            representation=REPRESENTATION_AGENT,
            habitat=HabitatRule(terrains=("grass", "wetland")),
            mass=6.0,
            behavior="predator",
            render_key="fox",
            food_tags=("predatorx",),
            diet_tags=("grazerx",),
            energy=EnergySpec(maintenance=5.0, activity=1.0, max_reserve=50.0),
            reproduction=ReproductionSpec(
                min_age=100.0, energy_threshold=40.0, litter_size=1, interval=100.0
            ),
            genes=(
                GeneSpec(
                    key="activity",
                    initial=0.5,
                    minimum=0.0,
                    maximum=1.0,
                    mutation_rate=mutation_rate,
                    mutation_sigma=0.2,
                    inheritance=GENE_INHERITANCE_BLEND,
                ),
                GeneSpec(
                    key="hunting",
                    initial=0.5,
                    minimum=0.0,
                    maximum=1.0,
                    mutation_rate=mutation_rate,
                    mutation_sigma=0.2,
                    inheritance=GENE_INHERITANCE_PICK,
                ),
            ),
        ),
        population=PopulationTraits(
            region_scale="macro",
            prey_species="grazerx",
            efficiency=0.5,
            daily_demand=1.0,
            occupancy_min=0.5,
            occupancy_max=1.0,
            units_per_individual=1,
            turnover_rate=0.0,
        ),
        movement=_movement(),
        life_history=LifeHistoryTraits(
            initial_energy_fraction=0.65,
            initial_age_fraction_min=0.5,
            initial_age_fraction_max=0.9,
            assimilation_efficiency=0.5,
            max_intake_multiplier=1.0,
            rest_activity_fraction=0.25,
            reproduction_cost=5.0,
            newborn_energy_fraction=0.25,
            feeding_interval_days=0.25,
            hunger_fraction=0.9,
            carcass_energy_fraction=0.75,
            activity_gene="activity",
            foraging_gene="hunting",
        ),
    )


def _registry(mutation_rate: float = 0.0) -> EcologyRegistry:
    return EcologyRegistry(
        (_producer(), _grazer(mutation_rate), _predator(mutation_rate)),
        DEFAULT_BEHAVIOR_MODULES,
    )


def _web(species: tuple[str, ...], links: tuple[tuple[str, str], ...]) -> dict:
    return {
        "version": 1,
        "species": list(species),
        "links": [{"prey": prey, "consumer": consumer} for prey, consumer in links],
        "guilds": {},
    }


def _grazer_genes(activity: float = 0.5, foraging: float = 0.5) -> dict:
    return {"activity": activity, "foraging": foraging}


def _predator_genes(activity: float = 0.5, hunting: float = 0.5) -> dict:
    return {"activity": activity, "hunting": hunting}


def _agent(
    species_key: str,
    kind: str,
    entity_id: str,
    x: int,
    y: int,
    *,
    energy: float | None,
    age: float = 0.2,
    genes: dict | None = None,
    next_move_at: float = 10**12,
    next_reproduce_at: float = 0.0,
    next_feed_at: float = 0.0,
    last_update_at: float = 0.0,
) -> dict:
    payload = {
        "id": entity_id,
        "kind": kind,
        "x": x,
        "y": y,
        "variant": 0,
        "facing": "east",
        "nextMoveAt": next_move_at,
        "sequence": 0,
        "species": species_key,
        "age": age,
        "genes": dict(genes or {}),
        "nextReproduceAt": next_reproduce_at,
        "nextFeedAt": next_feed_at,
        "lastUpdateAt": last_update_at,
    }
    if energy is not None:
        payload["energy"] = energy
    return payload


def _local_state(
    *,
    agents: list[dict] | None = None,
    forage: dict | None = None,
    populations: dict | None = None,
    food_web: dict | None = None,
) -> dict:
    payload = {
        "x": 0,
        "y": 0,
        "forage": dict(forage or {}),
        "populations": dict(populations or {}),
        "agents": list(agents or []),
    }
    if food_web is not None:
        payload["foodWeb"] = food_web
    return payload


def _forge(value: float = 0.0, g_max: float = 100.0) -> dict:
    return {"gMax": g_max, "biomass": value, "regenerationRate": 0.0}


def _macro_state(*, populations=None, food_web=None, home_local=None) -> dict:
    payload = {
        "x": 0,
        "y": 0,
        "forage": {},
        "populations": dict(populations or {}),
    }
    if food_web is not None:
        payload["foodWeb"] = food_web
    if home_local is not None:
        payload["homeLocal"] = dict(home_local)
    return payload


def _payload(
    local: list[dict] | None = None,
    macro: list[dict] | None = None,
    version: int = 3,
) -> dict:
    return {
        "version": version,
        "local": list(local or []),
        "macro": list(macro or []),
    }


class _P5TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.clock = [BASE]

    def _world(
        self,
        payload: dict,
        *,
        registry: EcologyRegistry | None = None,
        clock: list[float] | None = None,
    ) -> World:
        return World(
            seed="p5-test",
            save_path=self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology=payload,
            ecology_registry=registry or _registry(),
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: (clock or self.clock)[0],
        )

    def _activate_and_tick(self, world: World, days: float, *, start: float = BASE) -> dict:
        world.register_interest_rect(0, 0, 0, 0, now=start)
        return world.tick(start + days * DAY)

    def _reproduction_payload(self, agents: list[dict]) -> dict:
        local = _local_state(
            agents=agents,
            populations={"grazerx": len(agents)},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        return _payload([local])


class P5EnergyFeedingTests(_P5TestCase):
    def test_metabolism_real_forage_consumption_and_age(self) -> None:
        grazer = _agent(
            "grazerx",
            "rabbit",
            "grazerx:0:0:0:0",
            5,
            5,
            energy=10.0,
            age=0.2,
            genes=_grazer_genes(),
        )
        local = _local_state(
            agents=[grazer],
            forage={"grassx": _forge(500.0, 1000.0)},
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        world = self._world(_payload([local]))
        result = self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        creature = state.agents.get("grazerx:0:0:0:0")
        self.assertIsNotNone(creature)
        self.assertAlmostEqual(creature.energy, 10.75, places=6)
        self.assertAlmostEqual(creature.age, 1.2, places=6)
        # Resting metabolism is 2 + 1*0.25 = 2.25 GEU/day. Gross intake cap
        # is 6 GEU/day and assimilation 0.5 gives +3 GEU, so energy ends at
        # 10.75 while 6 biomass is actually removed from the finite field.
        self.assertAlmostEqual(state.forage["grassx"].biomass, 494.0, places=6)
        self.assertEqual(result["creaturesBorn"], 0)
        self.assertEqual(result["creaturesDied"], 0)
        self.assertAlmostEqual(creature.last_update_at, BASE + DAY)

    def test_web_link_is_required_for_forage(self) -> None:
        grazer = _agent(
            "grazerx",
            "rabbit",
            "grazerx:0:0:0:0",
            5,
            5,
            energy=10.0,
            age=0.2,
            genes=_grazer_genes(),
        )
        local = _local_state(
            agents=[grazer],
            forage={"grassx": _forge(500.0, 1000.0)},
            populations={"grazerx": 1},
            # the species exists, but no stored grassx -> grazerx link
            food_web=_web(("grassx", "grazerx"), ()),
        )
        world = self._world(_payload([local]))
        self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        creature = state.agents.get("grazerx:0:0:0:0")
        self.assertAlmostEqual(creature.energy, 7.75, places=6)
        self.assertAlmostEqual(state.forage["grassx"].biomass, 500.0, places=6)

    def test_movement_activity_costs_more_than_rest(self) -> None:
        moved = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:0", 5, 5,
            energy=20.0, age=0.2, genes=_grazer_genes(), next_move_at=BASE,
        )
        resting = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:1", 6, 5,
            energy=20.0, age=0.2, genes=_grazer_genes(),
        )
        local = _local_state(
            agents=[moved, resting],
            forage={"grassx": _forge(0.0, 0.0)},
            populations={"grazerx": 2},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        world = self._world(_payload([local]))
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        result = world.tick(BASE + 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        moved_after = state.agents.get("grazerx:0:0:0:0")
        resting_after = state.agents.get("grazerx:0:0:0:1")
        self.assertGreaterEqual(result["creaturesMoved"], 1)
        self.assertNotEqual((moved_after.x, moved_after.y), (5, 5))
        self.assertEqual((resting_after.x, resting_after.y), (6, 5))
        dt_days = 1.0 / DAY
        expected_difference = 1.0 * (1.0 - 0.25) * dt_days
        self.assertAlmostEqual(
            resting_after.energy - moved_after.energy,
            expected_difference,
            places=9,
        )

    def test_inactive_region_life_state_stays_frozen(self) -> None:
        active_agent = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:0", 5, 5,
            energy=20.0, age=0.2, genes=_grazer_genes(),
        )
        frozen_agent = _agent(
            "grazerx", "rabbit", "grazerx:1:0:0:0", 261, 5,
            energy=20.0, age=0.2, genes=_grazer_genes(),
        )
        active_local = _local_state(
            agents=[active_agent],
            forage={"grassx": _forge(500.0, 1000.0)},
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        frozen_local = _local_state(
            agents=[frozen_agent],
            forage={"grassx": _forge(500.0, 1000.0)},
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        frozen_local["x"] = 1
        world = self._world(_payload([active_local, frozen_local]))
        frozen_key = RegionKey("local", 1, 0)
        frozen_before = world.ecology.region_state(frozen_key).to_payload()
        self._activate_and_tick(world, 5.0)
        frozen_after = world.ecology.region_state(frozen_key).to_payload()
        self.assertEqual(frozen_after, frozen_before)
        active = world.ecology.region_state(RegionKey("local", 0, 0))
        active_after = active.agents.get("grazerx:0:0:0:0")
        self.assertGreater(active_after.age, 5.0)
        self.assertEqual(active_after.last_update_at, BASE + 5.0 * DAY)

    def test_starvation_death_and_no_target_refill(self) -> None:
        agents = [
            _agent(
                "grazerx",
                "rabbit",
                f"grazerx:0:0:0:{index}",
                5 + index,
                5,
                energy=1.0,
                age=0.2,
                genes=_grazer_genes(),
            )
            for index in range(3)
        ]
        local = _local_state(
            agents=agents,
            forage={"grassx": _forge(0.0, 0.0)},
            populations={"grazerx": 3},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        world = self._world(_payload([local]))
        first = self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(first["creaturesDied"], 3)
        self.assertEqual(state.populations.get("grazerx"), 0)
        self.assertEqual(state.agents.creatures, ())
        second = world.tick(BASE + 5.0 * DAY)
        self.assertEqual(second["creaturesBorn"], 0)
        self.assertEqual(state.agents.creatures, ())
        self.assertEqual(state.populations.get("grazerx"), 0)


class P5PredationTests(_P5TestCase):
    def test_predator_eats_actual_prey_and_macro_population_tracks_death(self) -> None:
        grazer = _agent(
            "grazerx",
            "rabbit",
            "grazerx:0:0:0:0",
            8,
            8,
            energy=8.0,
            age=0.2,
            genes=_grazer_genes(),
        )
        predator = _agent(
            "predatorx",
            "fox",
            "predatorx:macro:0:0:0:0",
            9,
            8,
            energy=20.0,
            age=10.0,
            genes=_predator_genes(),
        )
        local = _local_state(
            agents=[grazer, predator],
            forage={},
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        macro = _macro_state(
            populations={"predatorx": 1},
            food_web=_web(
                ("grassx", "grazerx", "predatorx"),
                (("grassx", "grazerx"), ("grazerx", "predatorx")),
            ),
            home_local={"predatorx": "0,0"},
        )
        world = self._world(_payload([local], [macro]))
        result = self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(result["predationKills"], 1)
        self.assertEqual(result["creaturesDied"], 1)
        self.assertIsNone(state.agents.get("grazerx:0:0:0:0"))
        predator_after = state.agents.get("predatorx:macro:0:0:0:0")
        self.assertIsNotNone(predator_after)
        # Grazer rests: pays 2.25 GEU (8 -> 5.75), then the predator gets
        # that actual 5.75 GEU * 0.5 assimilation after its own resting cost
        # 5.25 GEU: 20 - 5.25 + 2.875 = 17.625.
        self.assertAlmostEqual(predator_after.energy, 17.625, places=6)
        macro_state = world.ecology.region_state(RegionKey("macro", 0, 0))
        self.assertEqual(macro_state.populations.get("predatorx"), 1)
        self.assertEqual(state.populations.get("grazerx"), 0)

    def test_missing_predator_link_blocks_hunting(self) -> None:
        grazer = _agent(
            "grazerx",
            "rabbit",
            "grazerx:0:0:0:0",
            8,
            8,
            energy=8.0,
            age=0.2,
            genes=_grazer_genes(),
        )
        predator = _agent(
            "predatorx",
            "fox",
            "predatorx:macro:0:0:0:0",
            9,
            8,
            energy=20.0,
            age=10.0,
            genes=_predator_genes(),
        )
        local = _local_state(
            agents=[grazer, predator],
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        macro = _macro_state(
            populations={"predatorx": 1},
            food_web=_web(
                ("grassx", "grazerx", "predatorx"),
                (("grassx", "grazerx"),),
            ),
            home_local={"predatorx": "0,0"},
        )
        world = self._world(_payload([local], [macro]))
        result = self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(result["predationKills"], 0)
        self.assertIsNotNone(state.agents.get("grazerx:0:0:0:0"))
        self.assertAlmostEqual(
            state.agents.get("predatorx:macro:0:0:0:0").energy, 14.75, places=6
        )

    def test_macro_fox_death_updates_macro_population_without_refill(self) -> None:
        predator = _agent(
            "predatorx",
            "fox",
            "predatorx:macro:0:0:0:0",
            9,
            8,
            energy=1.0,
            age=10.0,
            genes=_predator_genes(),
        )
        local = _local_state(agents=[predator], populations={})
        macro = _macro_state(
            populations={"predatorx": 1},
            home_local={"predatorx": "0,0"},
            food_web=_web(
                ("grassx", "grazerx", "predatorx"),
                (("grassx", "grazerx"), ("grazerx", "predatorx")),
            ),
        )
        # P8 has migration; pin this P5 death/no-refill scenario so it does not
        # move to a generated host with prey.
        macro["migrationCooldown"] = {"predatorx": 10**12}
        world = self._world(_payload([local], [macro]))
        result = self._activate_and_tick(world, 1.0)
        macro_state = world.ecology.region_state(RegionKey("macro", 0, 0))
        self.assertEqual(result["creaturesDied"], 1)
        self.assertEqual(macro_state.populations.get("predatorx"), 0)
        self.assertEqual(
            world.ecology.region_state(RegionKey("local", 0, 0)).agents.creatures,
            (),
        )
        second = world.tick(BASE + 3.0 * DAY)
        self.assertEqual(second["creaturesBorn"], 0)
        self.assertEqual(macro_state.populations.get("predatorx"), 0)


class P5ReproductionGeneticsTests(_P5TestCase):
    def _reproduction_payload(self, agents: list[dict]) -> dict:
        local = _local_state(
            agents=agents,
            populations={"grazerx": len(agents)},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        return _payload([local])

    def test_two_mature_qualified_parents_are_required(self) -> None:
        scenarios = {
            "single eligible adult": [
                _agent("grazerx", "rabbit", "a", 5, 5, energy=20, age=2.0, genes=_grazer_genes())
            ],
            "one juvenile": [
                _agent("grazerx", "rabbit", "a", 5, 5, energy=20, age=2.0, genes=_grazer_genes()),
                _agent("grazerx", "rabbit", "b", 6, 5, energy=20, age=0.5, genes=_grazer_genes()),
            ],
            "one under energy threshold": [
                _agent("grazerx", "rabbit", "a", 5, 5, energy=20, age=2.0, genes=_grazer_genes()),
                _agent("grazerx", "rabbit", "b", 6, 5, energy=9, age=2.0, genes=_grazer_genes()),
            ],
            "one in reproduction interval": [
                _agent("grazerx", "rabbit", "a", 5, 5, energy=20, age=2.0, genes=_grazer_genes()),
                _agent(
                    "grazerx", "rabbit", "b", 6, 5, energy=20, age=2.0,
                    genes=_grazer_genes(), next_reproduce_at=BASE + 5.0 * DAY,
                ),
            ],
        }
        for index, (label, agents) in enumerate(scenarios.items()):
            with self.subTest(label=label):
                path = Path(self.temp.name) / f"scenario-{index}.json"
                world = World(
                    seed="p5-test",
                    save_path=path,
                    actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
                    ecology=self._reproduction_payload(agents),
                    ecology_registry=_registry(),
                    ecology_config=EcologyConfig(
                        interest_ttl_seconds=1e12, max_active_local_regions=16
                    ),
                    ecology_clock=lambda: BASE,
                )
                result = self._activate_and_tick(world, 1.0)
                self.assertEqual(result["creaturesBorn"], 0)
                state = world.ecology.region_state(RegionKey("local", 0, 0))
                self.assertEqual(state.populations.get("grazerx"), len(agents))

    def test_birth_costs_energy_places_nearby_and_inherits_genes(self) -> None:
        parent_a = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:0", 5, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.2, 0.8),
        )
        parent_b = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:1", 6, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.8, 0.2),
        )
        world = self._world(self._reproduction_payload([parent_a, parent_b]))
        result = self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(result["creaturesBorn"], 2)
        self.assertEqual(state.populations.get("grazerx"), 4)
        live = state.agents.creatures
        self.assertEqual(len(live), 4)
        parent_activity = {
            "grazerx:0:0:0:0": 0.2,
            "grazerx:0:0:0:1": 0.8,
        }
        for parent_id, activity_gene in parent_activity.items():
            parent = state.agents.get(parent_id)
            self.assertIsNotNone(parent)
            # maintenance 2 + resting activity 0.25*(0.5+gene) + birth cost 3.
            self.assertAlmostEqual(
                parent.energy,
                20.0 - (2.0 + 0.25 * (0.5 + activity_gene)) - 3.0,
                places=6,
            )
            self.assertAlmostEqual(parent.next_reproduce_at, BASE + 11.0 * DAY)
        offspring = [c for c in live if c.age == 0.0]
        self.assertEqual(len(offspring), 2)
        for baby in offspring:
            self.assertEqual(baby.kind, "rabbit")
            self.assertEqual(baby.species_key, "grazerx")
            self.assertEqual(baby.energy, 5.0)
            self.assertTrue(abs(baby.x - 5) <= 1 and abs(baby.y - 5) <= 1)
            self.assertGreaterEqual(baby.genes["activity"], 0.2)
            self.assertLessEqual(baby.genes["activity"], 0.8)
            self.assertIn(baby.genes["foraging"], (0.2, 0.8))
            self.assertTrue(set(baby.genes) == {"activity", "foraging"})
        # A second tick before the 10-day interval must not produce more young.
        second = world.tick(BASE + 2.0 * DAY)
        self.assertEqual(second["creaturesBorn"], 0)
        self.assertEqual(len(state.agents.creatures), 4)

    def test_mutation_is_birth_only_and_stays_in_gene_bounds(self) -> None:
        registry = _registry(mutation_rate=1.0)
        parent_a = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:0", 5, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.5, 0.5),
        )
        parent_b = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:1", 6, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.5, 0.5),
        )
        world = self._world(self._reproduction_payload([parent_a, parent_b]), registry=registry)
        self._activate_and_tick(world, 1.0)
        state = world.ecology.region_state(RegionKey("local", 0, 0))
        offspring = [c for c in state.agents.creatures if c.age == 0.0]
        self.assertEqual(len(offspring), 2)
        for baby in offspring:
            for gene in ("activity", "foraging"):
                self.assertGreaterEqual(baby.genes[gene], 0.0)
                self.assertLessEqual(baby.genes[gene], 1.0)
        # The parents are not mutated during the tick.
        for parent_id in ("grazerx:0:0:0:0", "grazerx:0:0:0:1"):
            self.assertEqual(state.agents.get(parent_id).genes["activity"], 0.5)
            self.assertEqual(state.agents.get(parent_id).genes["foraging"], 0.5)
        # No further gene changes without a birth.
        before = {c.creature_id: dict(c.genes) for c in state.agents.creatures}
        world.tick(BASE + 2.0 * DAY)
        after = {c.creature_id: dict(c.genes) for c in state.agents.creatures}
        self.assertEqual(before, after)

    def test_gene_helpers_and_custom_combine(self) -> None:
        rabbit = DEFAULT_ECOLOGY_REGISTRY.get_species("rabbit").spec
        seed_tree = SeedTree(seed_value("p5-test"), "terrain-v2")
        values = initial_gene_values(seed_tree, rabbit, "rabbit:gene")
        self.assertEqual(set(values), {"activity", "foraging"})
        self.assertEqual(
            validate_gene_values(rabbit, values), values
        )
        with self.assertRaises(ValueError):
            validate_gene_values(rabbit, {"activity": 1.5, "foraging": 0.5})

        gene = rabbit.genes[0]
        self.assertAlmostEqual(default_gene_combination(gene, 0.2, 0.8, 1.0), 0.8)
        self.assertIn(default_gene_combination(gene, 0.2, 0.8, 0.0), (0.2, 0.8))
        seen = {}

        def combine(g, a, b, roll):
            seen["roll"] = roll
            return 0.4

        combined = inherit_genes(
            seed_tree, rabbit, {"activity": 0.2, "foraging": 0.2},
            {"activity": 0.8, "foraging": 0.8}, "custom-baby",
            combine=combine,
        )
        self.assertIn("roll", seen)
        self.assertTrue(0.0 <= combined["activity"] <= 1.0)
        self.assertTrue(0.0 <= combined["foraging"] <= 1.0)


class P5MigrationPersistenceTests(_P5TestCase):
    def test_save_round_trip_keeps_life_history_and_populations(self) -> None:
        parent_a = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:0", 5, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.3, 0.7),
        )
        parent_b = _agent(
            "grazerx", "rabbit", "grazerx:0:0:0:1", 6, 5,
            energy=20.0, age=2.0, genes=_grazer_genes(0.7, 0.3),
        )
        world = self._world(self._reproduction_payload([parent_a, parent_b]))
        self._activate_and_tick(world, 1.0)
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], 5)
        self.assertEqual(payload["ecology"]["version"], 5)
        self.assertNotIn("creatures", payload)
        agents = payload["ecology"]["local"][0]["agents"]
        self.assertTrue(all("energy" in a and "age" in a and "genes" in a for a in agents))
        loaded = World.load(
            self.save_path,
            ecology_registry=_registry(),
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
        )
        self.assertEqual(
            loaded.ecology.to_payload(), world.ecology.to_payload()
        )
        self.assertEqual(
            loaded.ecology.region_state(RegionKey("local", 0, 0)).populations,
            world.ecology.region_state(RegionKey("local", 0, 0)).populations,
        )
        loaded.register_interest_rect(0, 0, 0, 0, now=BASE + DAY)
        loaded_changed = loaded.tick(BASE + 2.0 * DAY)
        world_changed = world.tick(BASE + 2.0 * DAY)
        for key in (
            "activeRegions", "ecologyRegionsAdvanced", "creaturesChanged",
            "creaturesBorn", "creaturesDied", "predationKills",
        ):
            self.assertEqual(loaded_changed[key], world_changed[key], key)

    def test_v1_v2_legacy_agents_migrate_without_losing_world_state(self) -> None:
        # Build a real v3 save, then strip new life fields and the web to
        # emulate the two previous on-disk formats.
        legacy_source = {
            "id": "grazerx:0:0:0:0",
            "kind": "rabbit",
            "x": 5,
            "y": 5,
            "variant": 1,
            "facing": "west",
            "nextMoveAt": 1000.0,
            "sequence": 4,
        }
        local = _local_state(
            agents=[legacy_source],
            forage={"grassx": _forge(500.0, 1000.0)},
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        original = self._world(_payload([local]))
        original.save()
        saved = json.loads(self.save_path.read_text(encoding="utf-8"))
        for entry in saved["ecology"]["local"]:
            for agent in entry["agents"]:
                for key in (
                    "species", "energy", "age", "genes",
                    "nextReproduceAt", "nextFeedAt", "lastUpdateAt",
                ):
                    agent.pop(key, None)
        for version in (1, 2):
            legacy = json.loads(json.dumps(saved))
            legacy["ecology"]["version"] = version
            for entry in legacy["ecology"]["local"]:
                entry.pop("foodWeb", None)
            self.save_path.write_text(json.dumps(legacy), encoding="utf-8")
            loaded = World.load(
                self.save_path,
                ecology_registry=_registry(),
                ecology_config=EcologyConfig(
                    interest_ttl_seconds=1e12, max_active_local_regions=16
                ),
            )
            self.assertEqual(loaded.ecology.to_payload()["version"], 5)
            state = loaded.ecology.region_state(RegionKey("local", 0, 0))
            migrated = state.agents.get("grazerx:0:0:0:0")
            self.assertIsNotNone(migrated)
            self.assertEqual(migrated.species_key, "grazerx")
            self.assertEqual((migrated.x, migrated.y), (5, 5))
            self.assertEqual(migrated.facing, "west")
            self.assertEqual(migrated.sequence, 4)
            self.assertIsNotNone(migrated.energy)
            self.assertGreater(migrated.energy, 0.0)
            self.assertGreater(migrated.age, 0.0)
            self.assertEqual(set(migrated.genes), {"activity", "foraging"})
            self.assertEqual(state.populations.get("grazerx"), 1)
            # The legacy region has no web; P5 falls back to the declared
            # PopulationTraits link and can still tick.
            loaded.register_interest_rect(0, 0, 0, 0, now=BASE)
            result = loaded.tick(BASE + DAY)
            self.assertIn("creaturesChanged", result)

    def test_default_legacy_rabbit_and_fox_agents_migrate(self) -> None:
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )
        macro_key = None
        host_key = None
        for rx in range(-5, 6):
            for ry in range(-5, 6):
                candidate = RegionKey("macro", rx, ry)
                macro = world.ecology.region_state(candidate, now=BASE)
                if "fox" in macro.home_local:
                    macro_key = candidate
                    host_key = macro.home_local["fox"]
                    break
            if macro_key is not None:
                break
        self.assertIsNotNone(macro_key)
        self.assertIsNotNone(host_key)
        world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        world.ecology.region_state(host_key, now=BASE)
        world.save()
        saved = json.loads(self.save_path.read_text(encoding="utf-8"))
        saved["ecology"]["version"] = 2
        for entry in saved["ecology"]["local"]:
            for agent in entry.get("agents", []):
                for key in (
                    "species", "energy", "age", "genes",
                    "nextReproduceAt", "nextFeedAt", "lastUpdateAt",
                ):
                    agent.pop(key, None)
        self.save_path.write_text(json.dumps(saved), encoding="utf-8")

        loaded = World.load(
            self.save_path,
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
        )
        host = loaded.ecology.region_state(host_key)
        foxes = [c for c in host.agents.creatures if c.species_key == "fox"]
        rabbits = [c for c in host.agents.creatures if c.species_key == "rabbit"]
        self.assertTrue(foxes)
        self.assertTrue(rabbits)
        for creature in (*foxes, *rabbits):
            self.assertIsNotNone(creature.energy)
            self.assertGreater(creature.age, 0.0)
            self.assertTrue(creature.genes)
        macro = loaded.ecology.region_state(macro_key)
        self.assertEqual(
            macro.populations.get("fox", 0),
            sum(
                1
                for c in host.agents.creatures
                if c.species_key == "fox"
            ),
        )
        loaded.register_interest_rect(
            host_key.origin[0], host_key.origin[1],
            host_key.origin[0], host_key.origin[1], now=BASE,
        )
        result = loaded.tick(BASE + DAY)
        self.assertEqual(result["activeRegions"], 1)

    def test_invalid_life_payload_is_rejected(self) -> None:
        local = _local_state(
            agents=[_agent(
                "grazerx", "rabbit", "bad", 5, 5, energy=5.0, age=1.0,
                genes={"activity": 2.0, "foraging": 0.5},
            )],
            populations={"grazerx": 1},
            food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
        )
        with self.assertRaises(ValueError):
            self._world(_payload([local]))

        valid_local = _local_state(
            agents=[_agent(
                "grazerx", "rabbit", "ok", 5, 5, energy=5.0, age=1.0,
                genes=_grazer_genes(),
            )],
            populations={"grazerx": 1},
        )
        world = self._world(_payload([valid_local]))
        world.save()
        saved = json.loads(self.save_path.read_text(encoding="utf-8"))
        saved["ecology"] = {
            "version": 3,
            "local": [{
                "x": 0, "y": 0, "forage": {}, "populations": {"grazerx": 1},
                "agents": [_agent(
                    "grazerx", "rabbit", "bad", 5, 5, energy=5.0, age=1.0,
                    genes={"activity": 2.0, "foraging": 0.5},
                )],
            }],
            "macro": [],
        }
        self.save_path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path, ecology_registry=_registry())


class P5DefaultIntegrationTests(_P5TestCase):
    def test_default_rabbit_life_cycle_and_default_initial_targets(self) -> None:
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )
        initial = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        initial_count = initial.populations.get("rabbit", 0)
        self.assertGreaterEqual(initial_count, 0)
        self.assertEqual(
            initial_count,
            sum(
                1 for c in initial.agents.creatures
                if c.species_key == "rabbit"
            ),
        )
        rabbit = next(c for c in initial.agents.creatures if c.kind == "rabbit")
        self.assertEqual(rabbit.species_key, "rabbit")
        self.assertIsNotNone(rabbit.energy)
        self.assertEqual(set(rabbit.genes), {"activity", "foraging"})
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        result = world.tick(BASE + 8.0 * DAY)
        final = world.ecology.region_state(RegionKey("local", 0, 0))
        self.assertEqual(
            final.populations.get("rabbit", 0),
            sum(1 for c in final.agents.creatures if c.species_key == "rabbit"),
        )
        self.assertGreater(result["creaturesBorn"], 0)
        self.assertGreater(final.populations.get("rabbit", 0), initial_count)

    def test_default_bird_is_p7_life_individual(self) -> None:
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )
        state = world.ecology.region_state(RegionKey("local", 0, 0), now=BASE)
        birds = [c for c in state.agents.creatures if c.kind == "bird"]
        self.assertTrue(birds)
        self.assertEqual(state.populations["bird"], len(birds))
        for bird in birds:
            self.assertIsNotNone(bird.energy)
            self.assertEqual(bird.species_key, "bird")
            self.assertIn("energy", bird.to_dict())
            self.assertIn("state", bird.to_dict())
            self.assertIsNotNone(bird.home_x)
            self.assertIsNotNone(bird.perch_x)
        world.register_interest_rect(0, 0, 0, 0, now=BASE)
        world.tick(BASE + 20.0 * DAY)
        live = [c for c in state.agents.creatures if c.kind == "bird"]
        self.assertEqual(state.populations.get("bird"), len(live))

    def test_life_history_trait_validation(self) -> None:
        with self.assertRaises(ValueError):
            LifeHistoryTraits(initial_energy_fraction=2.0)
        with self.assertRaises(ValueError):
            LifeHistoryTraits(assimilation_efficiency=0.0)
        with self.assertRaises(ValueError):
            LifeHistoryTraits(
                initial_age_fraction_min=0.8, initial_age_fraction_max=0.2
            )
        with self.assertRaises(ValueError):
            LifeHistoryTraits(activity_gene="")
        with self.assertRaises(TypeError):
            LifeHistoryTraits(gene_combine=42)


if __name__ == "__main__":
    unittest.main()
