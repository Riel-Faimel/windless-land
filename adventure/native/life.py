"""Python data bridge for the native ecology life pass-one kernel."""

from __future__ import annotations

from typing import Any

from . import get_backend


def run_pass1(
    manager: Any,
    state: Any,
    live_species: list[str],
    *,
    now: float,
    dt_days: float,
    moved_ids: set[str],
) -> tuple[int, int, int] | None:
    """Run metabolism/foraging/predation/ageing/starvation natively.

    Returns ``(changed, died, predation_kills)`` after applying the returned
    mutations to the same ``RegionState``/``CreatureAgentPool`` objects, or
    ``None`` when the compiled backend is absent (caller keeps the Python pass).
    """
    backend = get_backend()
    if backend is None:
        return None

    species_rows: list[tuple[Any, ...]] = []
    for species_key in live_species:
        population = manager._consumers[species_key]
        life = manager._life[species_key]
        spec = manager._species_specs[species_key]
        energy_spec = spec.energy
        reproduction = spec.reproduction
        if energy_spec is None or reproduction is None:
            continue
        flock = manager._flock.get(species_key)
        forage_species = population.forage_species
        prey_species = population.prey_species
        forage_field = (
            state.forage.get(forage_species)
            if forage_species is not None
            else None
        )
        forage_link_ok = (
            forage_species is not None
            and forage_field is not None
            and manager._life_link_ok(
                state, state.key, species_key, forage_species
            )
        )
        prey_link_ok = prey_species is not None and manager._life_link_ok(
            state, state.key, species_key, prey_species
        )
        metabolic = life.metabolic_scale
        species_rows.append(
            (
                species_key,
                flock is not None,
                flock.perch_activity_fraction if flock is not None else 0.0,
                flock.foraging_activity_fraction if flock is not None else 0.0,
                flock.flight_activity_fraction if flock is not None else 0.0,
                life.rest_activity_fraction,
                forage_species,
                prey_species,
                forage_link_ok,
                prey_link_ok,
                energy_spec.maintenance * metabolic,
                energy_spec.activity * metabolic,
                energy_spec.max_reserve,
                life.hunger_fraction,
                life.max_intake_multiplier,
                life.feeding_interval_days,
                life.carcass_energy_fraction,
            )
        )

    agent_rows: list[tuple[Any, ...]] = []
    for creature in state.agents.creatures:
        species_key = creature.species_key or creature.kind
        life = manager._life.get(species_key)
        if life is not None:
            activity_factor, assimilation = manager._behavior_factors(
                creature, life
            )
        else:
            activity_factor = 0.0
            assimilation = 0.0
        if species_key in manager._flock:
            bird_state = creature.behavior_state or "perched"
            if bird_state == "foraging":
                state_code = 1
            elif bird_state == "perched":
                state_code = 0
            else:
                state_code = 2
        else:
            state_code = 0
        raw_spec = manager._species_specs.get(creature.species_key or "")
        body_reserve = (
            raw_spec.energy.max_reserve
            if raw_spec is not None and raw_spec.energy is not None
            else 0.0
        )
        agent_rows.append(
            (
                creature.creature_id,
                species_key,
                creature.x,
                creature.y,
                creature.energy,
                creature.age,
                creature.next_feed_at,
                activity_factor,
                assimilation,
                state_code,
                creature.creature_id in moved_ids,
                body_reserve,
            )
        )

    forage_rows = {
        key: (value.g_max, value.biomass)
        for key, value in state.forage.items()
    }
    (
        updates,
        removals,
        biomass_updates,
        changed,
        died,
        kills,
    ) = backend.life_pass(
        species_rows,
        agent_rows,
        forage_rows,
        now,
        dt_days,
        manager._config.seconds_per_day,
    )
    for creature_id in removals:
        state.agents.remove(creature_id)
    for creature_id, energy, age, next_feed_at in updates:
        creature = state.agents.get(creature_id)
        if creature is None:
            raise RuntimeError(
                "native life kernel returned an update for a missing creature: "
                f"{creature_id!r}"
            )
        state.agents.update(
            creature._fast_replace(
                energy=energy,
                age=age,
                next_feed_at=next_feed_at,
                last_update_at=now,
            )
        )
    for forage_key, biomass in biomass_updates:
        field = state.forage.get(forage_key)
        if field is None:
            raise RuntimeError(
                "native life kernel returned an update for a missing forage "
                f"field: {forage_key!r}"
            )
        field.biomass = biomass
    return int(changed), int(died), int(kills)


__all__ = ["run_pass1"]
