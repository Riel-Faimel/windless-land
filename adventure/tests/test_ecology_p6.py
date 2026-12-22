"""P6 behavior genetics, selection evidence and default-dynamics calibration."""

from __future__ import annotations

import dataclasses
import random
import statistics
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from adventure.actors import Actor
from adventure.ecology import (
    DEFAULT_BEHAVIOR_MODULES,
    DEFAULT_ECOLOGY_REGISTRY,
    EcologyConfig,
    EcologyRegistry,
    LifeHistoryTraits,
)
from adventure.ecology.core.spec import (
    GENE_INHERITANCE_PICK,
    GeneSpec,
)
from adventure.ecology.defaults import (
    FOX_FEEDING_INTERVAL_DAYS,
    FOX_HUNGER_FRACTION,
    FOX_METABOLIC_SCALE,
    RABBIT_MIN_AGE_DAYS,
    RABBIT_REPRODUCTION_INTERVAL_DAYS,
)
from adventure.world import World

# Reuse the small synthetic-species builders from the P5 test module.
from adventure.tests.test_ecology_p5 import (
    BASE,
    DAY,
    _agent,
    _grazer,
    _local_state,
    _payload,
    _producer,
    _web,
)


def _selection_registry(
    *,
    floor: float = 0.5,
    span: float = 1.0,
    threshold: float = 5.0,
    interval: float = 3.0,
    litter: int = 3,
) -> EcologyRegistry:
    base = _grazer()
    genes = (
        GeneSpec(
            key="foraging",
            initial=0.5,
            minimum=0.0,
            maximum=1.0,
            mutation_rate=0.02,
            mutation_sigma=0.04,
            inheritance=GENE_INHERITANCE_PICK,
        ),
        GeneSpec(
            key="neutral",
            initial=0.5,
            minimum=0.0,
            maximum=1.0,
            mutation_rate=0.02,
            mutation_sigma=0.04,
            inheritance=GENE_INHERITANCE_PICK,
        ),
    )
    spec = dataclasses.replace(
        base.spec,
        genes=genes,
        reproduction=dataclasses.replace(
            base.spec.reproduction,
            min_age=2.0,
            interval=interval,
            energy_threshold=threshold,
            litter_size=litter,
        ),
    )
    life = dataclasses.replace(
        base.life_history,
        assimilation_efficiency=0.5,
        gene_effect_floor=floor,
        gene_effect_span=span,
    )
    module = SimpleNamespace(
        spec=spec,
        forage=base.forage,
        population=base.population,
        movement=base.movement,
        life_history=life,
    )
    return EcologyRegistry(
        (_producer(), module), DEFAULT_BEHAVIOR_MODULES
    )


def _selection_world(
    *,
    seed: str,
    floor: float = 0.5,
    span: float = 1.0,
    population: int = 60,
    g_max: float = 8000.0,
    days: int = 30,
) -> World:
    values = [
        (0.15, 0.85) if index < population // 2 else (0.85, 0.15)
        for index in range(population)
    ]
    # Deterministic non-assortative ID assignment (the second locus is neutral).
    random.Random(12345).shuffle(values)
    agents: list[dict] = []
    for index, (foraging, neutral) in enumerate(values):
        agents.append(
            _agent(
                "grazerx",
                "rabbit",
                f"gx:{index}",
                5 + index % 10,
                5 + index // 10,
                energy=18.0,
                age=2.5,
                genes={"foraging": foraging, "neutral": neutral},
            )
        )
    local = _local_state(
        agents=agents,
        forage={
            "grassx": {
                "gMax": g_max,
                "biomass": g_max / 2.0,
                "regenerationRate": 0.05,
            }
        },
        populations={"grazerx": population},
        food_web=_web(("grassx", "grazerx"), (("grassx", "grazerx"),)),
    )
    world = World(
        seed=seed,
        save_path=Path(tempfile.mkdtemp()) / "world.json",
        actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
        ecology=_payload([local]),
        ecology_registry=_selection_registry(
            floor=floor, span=span
        ),
        ecology_config=EcologyConfig(
            interest_ttl_seconds=1e12, max_active_local_regions=16
        ),
        ecology_clock=lambda: BASE,
    )
    world.register_interest_rect(0, 0, 0, 0, now=BASE)
    for day in range(1, days + 1):
        world.tick(BASE + day * DAY)
    return world


def _gene_stats(world: World) -> dict[str, float | int]:
    creatures = [
        creature
        for creature in world.creatures
        if creature.species_key == "grazerx"
    ]
    if not creatures:
        return {
            "population": 0,
            "foraging_mean": 0.0,
            "foraging_high": 0.0,
            "neutral_mean": 0.0,
            "neutral_high": 0.0,
        }
    foraging = [creature.genes["foraging"] for creature in creatures]
    neutral = [creature.genes["neutral"] for creature in creatures]
    return {
        "population": len(creatures),
        "foraging_mean": statistics.mean(foraging),
        "foraging_high": sum(value > 0.5 for value in foraging) / len(foraging),
        "neutral_mean": statistics.mean(neutral),
        "neutral_high": sum(value > 0.5 for value in neutral) / len(neutral),
    }


class P6SelectionTests(unittest.TestCase):
    def test_foraging_allele_rises_in_selection_but_not_no_selection_control(self) -> None:
        # The neutral locus and the control (gene_effect_span=0) use the same
        # inheritance/mutation machinery as the selected foraging locus.
        for seed in ("sel-seed", "sel-seed-2", "sel-seed-3"):
            with self.subTest(seed=seed):
                selected = _gene_stats(
                    _selection_world(seed=seed, floor=0.5, span=1.0)
                )
                control = _gene_stats(
                    _selection_world(seed=seed, floor=1.0, span=0.0)
                )
                self.assertGreater(selected["population"], 0)
                self.assertGreater(control["population"], 0)
                self.assertGreater(
                    selected["foraging_mean"],
                    control["foraging_mean"] + 0.01,
                )
                self.assertGreater(selected["foraging_high"], 0.5)
                self.assertGreater(
                    selected["foraging_high"],
                    control["foraging_high"] + 0.02,
                )
                # The functional locus moved more than the linked neutral
                # locus in the same selected population.
                self.assertGreater(
                    selected["foraging_mean"],
                    selected["neutral_mean"],
                )
                self.assertLess(control["foraging_high"], 0.6)

    def test_small_population_outcomes_are_drift_dominated(self) -> None:
        results = [
            _gene_stats(
                _selection_world(
                    seed=seed,
                    floor=0.5,
                    span=1.0,
                    population=6,
                    g_max=800.0,
                    days=20,
                )
            )
            for seed in ("small-a", "small-b", "small-c")
        ]
        for result in results:
            self.assertGreater(result["population"], 0)
            # With a handful of individuals the founder/drift outcome can move
            # the selected locus downward; no convergence is fabricated.
            self.assertLess(result["foraging_mean"], 0.5)
        self.assertGreater(
            len({round(float(result["foraging_mean"]), 3) for result in results}),
            1,
        )
        self.assertGreater(
            len({round(float(result["neutral_mean"]), 3) for result in results}),
            1,
        )


class P6DefaultDynamicsTests(unittest.TestCase):
    def _world(self, seed: str) -> tuple[World, tempfile.TemporaryDirectory]:
        temp = tempfile.TemporaryDirectory()
        world = World(
            seed=seed,
            save_path=Path(temp.name) / "world.json",
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
            ecology_clock=lambda: BASE,
        )
        world.register_interest_rect(-512, -512, 511, 511, now=BASE)
        return world, temp

    def test_calibrated_parameters_are_the_documented_game_values(self) -> None:
        rabbit = DEFAULT_ECOLOGY_REGISTRY.get_species("rabbit").spec
        fox = DEFAULT_ECOLOGY_REGISTRY.get_species("fox")
        self.assertEqual(rabbit.reproduction.min_age, RABBIT_MIN_AGE_DAYS)
        self.assertEqual(
            rabbit.reproduction.interval, RABBIT_REPRODUCTION_INTERVAL_DAYS
        )
        self.assertEqual(rabbit.reproduction.litter_size, 3)
        self.assertEqual(fox.life_history.metabolic_scale, FOX_METABOLIC_SCALE)
        self.assertEqual(fox.life_history.hunger_fraction, FOX_HUNGER_FRACTION)
        self.assertEqual(
            fox.life_history.feeding_interval_days, FOX_FEEDING_INTERVAL_DAYS
        )
        # P1/P2 declarations used for capacity remain untouched.
        self.assertEqual(fox.spec.energy.maintenance, 23.0)
        self.assertAlmostEqual(fox.population.daily_demand, 2300.0 / 756.0)

    def test_representative_seeds_keep_foxes_past_the_p5_collapse_window(self) -> None:
        for seed in ("performance", "api-test", "first"):
            with self.subTest(seed=seed):
                world, temp = self._world(seed)
                self.addCleanup(temp.cleanup)
                initial_foxes = sum(
                    1 for c in world.creatures if c.species_key == "fox"
                )
                checkpoints: dict[int, tuple[int, int]] = {}
                for day in range(1, 61):
                    world.tick(BASE + day * DAY)
                    if day in (10, 30, 60):
                        creatures = world.creatures
                        checkpoints[day] = (
                            sum(
                                1
                                for c in creatures
                                if c.species_key == "rabbit"
                            ),
                            sum(
                                1
                                for c in creatures
                                if c.species_key == "fox"
                            ),
                        )
                if seed != "first":
                    self.assertGreater(initial_foxes, 0)
                else:
                    self.assertEqual(initial_foxes, 0)
                if initial_foxes > 0:
                    self.assertGreater(checkpoints[10][1], 0)
                    self.assertGreater(checkpoints[30][1], 0)
                else:
                    # first has no macro target initially and must not be
                    # refilled later by the old P2 target.
                    self.assertEqual(checkpoints[60][1], 0)
                self.assertGreater(checkpoints[60][0], 0)
                # Populations fluctuate/sparsely change rather than being the
                # fixed initial constant.
                self.assertGreater(
                    len({value[0] for value in checkpoints.values()}), 1
                )
                self.assertEqual(
                    sum(
                        state.populations.get("rabbit", 0)
                        for state in world.ecology.local_states()
                    ),
                    checkpoints[60][0],
                )


class P6PersistenceTests(unittest.TestCase):
    def test_p6_selection_world_round_trips_on_current_schema(self) -> None:
        world = _selection_world(seed="round-trip-seed", days=3)
        world.save()
        saved = world.save_path.read_text(encoding="utf-8")
        import json

        payload = json.loads(saved)
        self.assertEqual(payload["ecology"]["version"], 4)
        self.assertEqual(payload["format"], 5)
        loaded = World.load(
            world.save_path,
            ecology_registry=_selection_registry(),
            ecology_config=EcologyConfig(
                interest_ttl_seconds=1e12, max_active_local_regions=16
            ),
        )
        self.assertEqual(loaded.ecology.to_payload(), world.ecology.to_payload())

    def test_life_history_p6_fields_validate(self) -> None:
        with self.assertRaises(ValueError):
            LifeHistoryTraits(gene_effect_floor=-0.1)
        with self.assertRaises(ValueError):
            LifeHistoryTraits(gene_effect_span=-1.0)
        with self.assertRaises(ValueError):
            LifeHistoryTraits(gene_effect_floor=0.0, gene_effect_span=0.0)
        with self.assertRaises(ValueError):
            LifeHistoryTraits(metabolic_scale=0.0)
        traits = LifeHistoryTraits(
            gene_effect_floor=0.25,
            gene_effect_span=1.5,
            metabolic_scale=0.5,
        )
        self.assertEqual(traits.gene_effect_floor, 0.25)
        self.assertEqual(traits.gene_effect_span, 1.5)
        self.assertEqual(traits.metabolic_scale, 0.5)


if __name__ == "__main__":
    unittest.main()
