"""Python data bridge for the native deterministic movement proxy."""

from __future__ import annotations

from typing import Any, Callable

from . import get_backend

_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1


def advance_pool(
    pool: Any,
    now: float,
    probe: Callable[[int, int], tuple[bool, bool]],
    skipped: set[str],
) -> tuple[int, int, int] | None:
    """Return ``(changed, moved, generated)`` or ``None`` for the Python path."""
    backend = get_backend()
    if backend is None:
        return None
    rows: list[tuple[Any, ...]] = []
    kinds: set[str] = set()
    for creature_id in pool._ordered_ids():
        if creature_id in skipped:
            continue
        creature = pool._creatures[creature_id]
        if not (
            _INT64_MIN <= creature.x <= _INT64_MAX
            and _INT64_MIN <= creature.y <= _INT64_MAX
        ):
            return None
        rows.append(
            (
                creature.creature_id,
                creature.creature_kind,
                creature.x,
                creature.y,
                creature.facing,
                creature.next_move_at,
                creature.sequence,
            )
        )
        kinds.add(creature.creature_kind)
    traits: dict[str, tuple[Any, ...]] = {}
    for kind in kinds:
        movement = pool._movement[kind]
        traits[kind] = (
            bool(movement.flies),
            float(movement.cadence_base),
            float(movement.cadence_span),
            float(movement.turn_chance),
            tuple(int(value) for value in movement.stride_options),
            tuple(float(value) for value in movement.stride_weights),
        )
    updates, changed, moved, generated = backend.advance_pool(
        pool._seed_tree.root, traits, rows, now, probe
    )
    for (
        creature_id,
        x,
        y,
        facing,
        next_move_at,
        sequence,
    ) in updates:
        creature = pool._creatures[creature_id]
        pool._creatures[creature_id] = creature._fast_replace(
            x=x,
            y=y,
            facing=facing,
            next_move_at=next_move_at,
            sequence=sequence,
        )
    return int(changed), int(moved), int(generated)


__all__ = ["advance_pool"]
