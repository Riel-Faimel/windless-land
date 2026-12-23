"""Default placeholder species, behaviours and P2 traits.

P2 keeps the approved local/macro targets (4-10 rabbits, 1-3 bird pairs per
local region, 0-1 fox per macro region) while P4/P5 are still in progress.
The data below is intentionally declarative: the regional manager reads
``ForageTraits``/``PopulationTraits``/``MovementTraits`` by species key and
contains no per-species branches, so later stages can add species by adding
modules to the registry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..creatures import (
    BIRD_KIND,
    FOX_KIND,
    RABBIT_KIND,
    MovementTraits,
)
from .core.registry import EcologyRegistry
from .core.region import SCALE_LOCAL, SCALE_MACRO
from .core.spec import (
    GENE_INHERITANCE_BLEND,
    GENE_INHERITANCE_PICK,
    REPRESENTATION_AGENT,
    REPRESENTATION_ENTITY,
    REPRESENTATION_FIELD,
    ROLE_CONSUMER,
    ROLE_PRODUCER,
    ROLE_STRUCTURE,
    BehaviorSpec,
    EnergySpec,
    GeneSpec,
    HabitatRule,
    ReproductionSpec,
    SpeciesSpec,
)
from .traits import FlockTraits, ForageTraits, LifeHistoryTraits, PopulationTraits

#: Reference conversion used by the P0 carrying-capacity example.
GEU_KJ = 100.0
RABBIT_DAILY_DEMAND_GEU = 7.56  # 756 kJ/day at 1 GEU = 100 kJ
FOX_DAILY_DEMAND_GEU = 23.0  # 2.3 MJ/day at 1 GEU = 100 kJ
FOX_DAILY_DEMAND_RABBIT_EQUIVALENTS = 2300.0 / 756.0  # ~3.04 rabbits/day
#: Calibrated so a land fraction of 0.5-1.0 supports about 4.9-9.8 rabbits at
#: the default P0 grass regeneration/efficiency/demand values.
GRASS_LAND_COVER = 0.45
GRASS_REGEN_RATE = 0.05
RABBIT_EFFICIENCY = 0.05
#: Game calibration (not the P0 2%/day example): together with the grass
#: estimator below it places a typical macro region at 0-1 fox capacity.
RABBIT_TURNOVER_RATE = 0.35
FOX_EFFICIENCY = 0.05
BIRD_FORAGE_LAND_COVER = 0.5
BIRD_FORAGE_REGEN_RATE = 0.08
BIRD_EFFICIENCY = 0.05
#: One pair's daily seed/insect forage demand; calibrated to 1-3 pairs in
#: typical local regions (land fraction 0.5-1.0).
BIRD_PAIR_DAILY_DEMAND = 44.0
OCCUPANCY_MIN = 0.85
OCCUPANCY_MAX = 1.0
#: P5 individual feeding/reproduction calibration.  Assimilation here is the
#: individual gut/hunt conversion, not the P2 regional carrying-capacity η.
RABBIT_INDIVIDUAL_ASSIMILATION = 0.05
FOX_INDIVIDUAL_ASSIMILATION = 0.8
RABBIT_REPRODUCTION_COST = 5.0
#: P6 game calibration: faster rabbit generations and a lower, predator-safe
#: individual fox metabolic rate keep representative host regions alive across
#: multiple generations without target refill.  These are not natural
#: constants; EnergySpec/PopulationTraits capacity declarations stay intact.
RABBIT_MIN_AGE_DAYS = 8.0
RABBIT_REPRODUCTION_INTERVAL_DAYS = 10.0
FOX_REPRODUCTION_COST = 20.0
FOX_FEEDING_INTERVAL_DAYS = 0.75
FOX_HUNGER_FRACTION = 0.3
FOX_METABOLIC_SCALE = 2.5 / 23.0
#: P7 bird individual calibration.  Birds use their independent seeds/insects
#: guild only; EnergySpec/ReproductionSpec remain the P1 declarations.
BIRD_INDIVIDUAL_ASSIMILATION = 0.05
BIRD_REPRODUCTION_COST = 10.0
BIRD_MIN_AGE_DAYS = 5.0
BIRD_REPRODUCTION_INTERVAL_DAYS = 10.0


@dataclass(frozen=True, slots=True)
class _SpeciesModule:
    spec: SpeciesSpec
    forage: ForageTraits | None = None
    population: PopulationTraits | None = None
    movement: MovementTraits | None = None
    life_history: LifeHistoryTraits | None = None
    flock: FlockTraits | None = None


@dataclass(frozen=True, slots=True)
class _BehaviorModule:
    spec: BehaviorSpec


def _behavior(key: str, name: str, roles: tuple[str, ...], representations: tuple[str, ...]) -> _BehaviorModule:
    return _BehaviorModule(BehaviorSpec(key, name, roles, representations))


DEFAULT_BEHAVIOR_MODULES = (
    _behavior("field_producer", "Field producer", (ROLE_PRODUCER,), (REPRESENTATION_FIELD,)),
    _behavior("sessile_producer", "Sessile producer", (ROLE_PRODUCER,), (REPRESENTATION_ENTITY,)),
    _behavior("structure", "Structure", (ROLE_STRUCTURE,), (REPRESENTATION_ENTITY,)),
    _behavior("grazer", "Grazer", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
    _behavior("predator", "Predator", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
    _behavior("flock", "Flock", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
)

GRASS_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="grass",
        name="Grass",
        role=ROLE_PRODUCER,
        representation=REPRESENTATION_FIELD,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=0.01,
        behavior="field_producer",
        render_key="grass",
        food_tags=("grass",),
    ),
    forage=ForageTraits(
        terrain_keys=("grass", "wetland"),
        land_cover=GRASS_LAND_COVER,
        max_biomass_per_cell=1.0,
        regeneration_rate=GRASS_REGEN_RATE,
        initial_fraction=0.5,
    ),
)

SEED_INSECT_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="seeds_insects",
        name="Seeds and insects",
        role=ROLE_PRODUCER,
        representation=REPRESENTATION_FIELD,
        habitat=HabitatRule(terrains=("grass", "wetland", "stream")),
        mass=0.001,
        behavior="field_producer",
        render_key="seeds_insects",
        food_tags=("seeds_insects",),
    ),
    forage=ForageTraits(
        terrain_keys=("grass", "wetland", "stream"),
        land_cover=BIRD_FORAGE_LAND_COVER,
        max_biomass_per_cell=1.0,
        regeneration_rate=BIRD_FORAGE_REGEN_RATE,
        initial_fraction=0.5,
    ),
)

RABBIT_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key=RABBIT_KIND,
        name="Rabbit",
        role=ROLE_CONSUMER,
        representation=REPRESENTATION_AGENT,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=2.0,
        behavior="grazer",
        render_key=RABBIT_KIND,
        food_tags=("rabbit",),
        diet_tags=("grass",),
        energy=EnergySpec(maintenance=RABBIT_DAILY_DEMAND_GEU, activity=1.0, max_reserve=30.0),
        reproduction=ReproductionSpec(
            min_age=RABBIT_MIN_AGE_DAYS,
            energy_threshold=15.0,
            litter_size=3,
            interval=RABBIT_REPRODUCTION_INTERVAL_DAYS,
        ),
        genes=(
            GeneSpec(
                key="activity",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_BLEND,
            ),
            GeneSpec(
                key="foraging",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_PICK,
            ),
        ),
    ),
    life_history=LifeHistoryTraits(
        initial_energy_fraction=0.65,
        initial_age_fraction_min=0.5,
        initial_age_fraction_max=0.9,
        assimilation_efficiency=RABBIT_INDIVIDUAL_ASSIMILATION,
        max_intake_multiplier=1.25,
        rest_activity_fraction=0.25,
        reproduction_cost=RABBIT_REPRODUCTION_COST,
        newborn_energy_fraction=0.4,
        feeding_interval_days=0.0,
        activity_gene="activity",
        foraging_gene="foraging",
    ),
    population=PopulationTraits(
        region_scale=SCALE_LOCAL,
        forage_species="grass",
        efficiency=RABBIT_EFFICIENCY,
        daily_demand=RABBIT_DAILY_DEMAND_GEU,
        occupancy_min=OCCUPANCY_MIN,
        occupancy_max=OCCUPANCY_MAX,
        units_per_individual=1,
        turnover_rate=RABBIT_TURNOVER_RATE,
        flies=False,
    ),
    movement=MovementTraits(
        flies=False,
        cadence_base=0.75,
        cadence_span=0.55,
        turn_chance=0.50,
        stride_options=(1, 2),
        stride_weights=(0.65, 0.35),
    ),
)

BIRD_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key=BIRD_KIND,
        name="Bird",
        role=ROLE_CONSUMER,
        representation=REPRESENTATION_AGENT,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=0.03,
        behavior="flock",
        render_key=BIRD_KIND,
        food_tags=("bird",),
        diet_tags=("seeds_insects",),
        energy=EnergySpec(maintenance=20.0, activity=5.0, max_reserve=60.0),
        reproduction=ReproductionSpec(
            min_age=BIRD_MIN_AGE_DAYS,
            energy_threshold=30.0,
            litter_size=2,
            interval=BIRD_REPRODUCTION_INTERVAL_DAYS,
        ),
        genes=(
            GeneSpec(
                key="activity",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_BLEND,
            ),
            GeneSpec(
                key="foraging",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_PICK,
            ),
        ),
    ),
    life_history=LifeHistoryTraits(
        initial_energy_fraction=0.6,
        initial_age_fraction_min=0.5,
        initial_age_fraction_max=0.9,
        assimilation_efficiency=BIRD_INDIVIDUAL_ASSIMILATION,
        max_intake_multiplier=1.25,
        rest_activity_fraction=0.25,
        reproduction_cost=BIRD_REPRODUCTION_COST,
        newborn_energy_fraction=0.35,
        feeding_interval_days=0.0,
        activity_gene="activity",
        foraging_gene="foraging",
    ),
    flock=FlockTraits(),
    population=PopulationTraits(
        region_scale=SCALE_LOCAL,
        forage_species="seeds_insects",
        efficiency=BIRD_EFFICIENCY,
        daily_demand=BIRD_PAIR_DAILY_DEMAND,
        occupancy_min=OCCUPANCY_MIN,
        occupancy_max=OCCUPANCY_MAX,
        # One population unit is a bird pair; two individuals are projected.
        units_per_individual=2,
        flies=True,
    ),
    movement=MovementTraits(
        flies=True,
        cadence_base=0.55,
        cadence_span=0.50,
        turn_chance=0.40,
        stride_options=(1, 2, 3),
        stride_weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
    ),
)

FOX_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key=FOX_KIND,
        name="Fox",
        role=ROLE_CONSUMER,
        representation=REPRESENTATION_AGENT,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=6.0,
        behavior="predator",
        render_key=FOX_KIND,
        food_tags=("fox",),
        diet_tags=("rabbit",),
        energy=EnergySpec(maintenance=FOX_DAILY_DEMAND_GEU, activity=5.0, max_reserve=100.0),
        reproduction=ReproductionSpec(
            min_age=30.0, energy_threshold=60.0, litter_size=2, interval=60.0
        ),
        genes=(
            GeneSpec(
                key="activity",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_BLEND,
            ),
            GeneSpec(
                key="hunting",
                initial=0.5,
                minimum=0.0,
                maximum=1.0,
                mutation_rate=0.02,
                mutation_sigma=0.04,
                inheritance=GENE_INHERITANCE_PICK,
            ),
        ),
    ),
    life_history=LifeHistoryTraits(
        initial_energy_fraction=0.65,
        initial_age_fraction_min=0.5,
        initial_age_fraction_max=0.9,
        assimilation_efficiency=FOX_INDIVIDUAL_ASSIMILATION,
        max_intake_multiplier=1.25,
        rest_activity_fraction=0.25,
        reproduction_cost=FOX_REPRODUCTION_COST,
        newborn_energy_fraction=0.4,
        feeding_interval_days=FOX_FEEDING_INTERVAL_DAYS,
        hunger_fraction=FOX_HUNGER_FRACTION,
        carcass_energy_fraction=0.75,
        metabolic_scale=FOX_METABOLIC_SCALE,
        activity_gene="activity",
        foraging_gene="hunting",
    ),
    population=PopulationTraits(
        region_scale=SCALE_MACRO,
        prey_species=RABBIT_KIND,
        efficiency=FOX_EFFICIENCY,
        daily_demand=FOX_DAILY_DEMAND_RABBIT_EQUIVALENTS,
        occupancy_min=OCCUPANCY_MIN,
        occupancy_max=OCCUPANCY_MAX,
        units_per_individual=1,
        flies=False,
    ),
    movement=MovementTraits(
        flies=False,
        cadence_base=1.00,
        cadence_span=0.70,
        turn_chance=0.30,
        stride_options=(1, 2),
        stride_weights=(0.55, 0.45),
    ),
)

# P3 static entity species.  These are declarations only: they have no
# ForageTraits/PopulationTraits and are not consumers, so the P4b default
# scale pools and animal food webs remain unchanged.
TREE_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="tree",
        name="Tree",
        role=ROLE_PRODUCER,
        representation=REPRESENTATION_ENTITY,
        habitat=HabitatRule(terrains=("grass", "tundra")),
        mass=500.0,
        behavior="sessile_producer",
        render_key="tree",
    )
)

RASPBERRY_BUSH_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="raspberry_bush",
        name="Raspberry bush",
        role=ROLE_PRODUCER,
        representation=REPRESENTATION_ENTITY,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=1.0,
        behavior="sessile_producer",
        render_key="raspberry_bush",
    )
)

ROCK_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="rock",
        name="Rock",
        role=ROLE_STRUCTURE,
        representation=REPRESENTATION_ENTITY,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=1000.0,
        behavior="structure",
        render_key="rock",
    )
)

STUMP_SPECIES = _SpeciesModule(
    SpeciesSpec(
        key="stump",
        name="Stump",
        role=ROLE_STRUCTURE,
        representation=REPRESENTATION_ENTITY,
        habitat=HabitatRule(terrains=("grass", "wetland")),
        mass=50.0,
        behavior="structure",
        render_key="stump",
    )
)

DEFAULT_SPECIES_MODULES = (
    GRASS_SPECIES,
    SEED_INSECT_SPECIES,
    RABBIT_SPECIES,
    BIRD_SPECIES,
    FOX_SPECIES,
    TREE_SPECIES,
    RASPBERRY_BUSH_SPECIES,
    ROCK_SPECIES,
    STUMP_SPECIES,
)

DEFAULT_ECOLOGY_REGISTRY = EcologyRegistry(
    DEFAULT_SPECIES_MODULES, DEFAULT_BEHAVIOR_MODULES
)


def default_ecology_registry() -> EcologyRegistry:
    """Return the shared default placeholder species/behaviour registry."""
    return DEFAULT_ECOLOGY_REGISTRY


def species_traits(module: Any) -> tuple[ForageTraits | None, PopulationTraits | None, MovementTraits | None]:
    """Read the optional P2 traits of one species module."""
    return (
        getattr(module, "forage", None),
        getattr(module, "population", None),
        getattr(module, "movement", None),
    )


def life_history_traits(module: Any) -> LifeHistoryTraits | None:
    """Read the optional P5 life-history trait of a consumer module."""
    return getattr(module, "life_history", None)


def flock_traits(module: Any) -> FlockTraits | None:
    """Read the optional P7 flock/boids trait of a consumer module."""
    return getattr(module, "flock", None)


__all__ = [
    "BIRD_FORAGE_LAND_COVER",
    "BIRD_FORAGE_REGEN_RATE",
    "BIRD_INDIVIDUAL_ASSIMILATION",
    "BIRD_MIN_AGE_DAYS",
    "BIRD_PAIR_DAILY_DEMAND",
    "BIRD_REPRODUCTION_COST",
    "BIRD_REPRODUCTION_INTERVAL_DAYS",
    "DEFAULT_BEHAVIOR_MODULES",
    "DEFAULT_ECOLOGY_REGISTRY",
    "DEFAULT_SPECIES_MODULES",
    "FOX_DAILY_DEMAND_GEU",
    "FOX_DAILY_DEMAND_RABBIT_EQUIVALENTS",
    "FOX_EFFICIENCY",
    "FOX_FEEDING_INTERVAL_DAYS",
    "FOX_HUNGER_FRACTION",
    "FOX_INDIVIDUAL_ASSIMILATION",
    "FOX_METABOLIC_SCALE",
    "FOX_REPRODUCTION_COST",
    "GEU_KJ",
    "GRASS_LAND_COVER",
    "GRASS_REGEN_RATE",
    "OCCUPANCY_MAX",
    "OCCUPANCY_MIN",
    "RABBIT_DAILY_DEMAND_GEU",
    "RABBIT_EFFICIENCY",
    "RABBIT_INDIVIDUAL_ASSIMILATION",
    "RABBIT_MIN_AGE_DAYS",
    "RABBIT_REPRODUCTION_COST",
    "RABBIT_REPRODUCTION_INTERVAL_DAYS",
    "RABBIT_TURNOVER_RATE",
    "RASPBERRY_BUSH_SPECIES",
    "ROCK_SPECIES",
    "STUMP_SPECIES",
    "TREE_SPECIES",
    "default_ecology_registry",
    "flock_traits",
    "life_history_traits",
    "species_traits",
]
