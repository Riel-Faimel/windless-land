"""Per-cell shared/exclusive terrain arbitration."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations

from ..modules.spec import TerrainModule
from ..root.derive import SeedTree, unit_from_seed
from .compatibility import CompatibilityMatrix, share_strength

# Compatibility flattens field bias toward a shared split.  It never removes
# the field/integrity preference entirely.
SHARE_FLATTEN = 0.70


def _pair_winner(
    first: TerrainModule,
    first_claim: float,
    second: TerrainModule,
    second_claim: float,
    compatibility: CompatibilityMatrix,
    seeds: SeedTree,
    x: int,
    y: int,
) -> TerrainModule:
    first_id = first.spec.id
    second_id = second.spec.id
    # Use the lower module id as the canonical first contestant so reversing
    # the candidate list cannot change which side receives a given draw.
    if second_id < first_id:
        first, second = second, first
        first_claim, second_claim = second_claim, first_claim
        first_id, second_id = second_id, first_id
    strength = share_strength(compatibility, first_id, second_id)

    if strength <= 0.0:
        # Exclusive pair: the field/integrity claim decides deterministically.
        if first_claim > second_claim:
            return first
        if second_claim > first_claim:
            return second
        return first if first_id < second_id else second

    total = first_claim + second_claim
    field_favored = 0.5 if total <= 0.0 else first_claim / total
    probability = 0.5 + (field_favored - 0.5) * (1.0 - SHARE_FLATTEN * strength)
    pair_low, pair_high = sorted((first_id, second_id))
    # The hash source is exactly the cell and the unordered module pair.
    key = seeds.derive("terrain-arbitration", pair_low, pair_high, x, y)
    draw = unit_from_seed(key)
    return first if draw < probability else second


def arbitrate(
    modules: Sequence[TerrainModule],
    claims: Sequence[float],
    compatibility: CompatibilityMatrix,
    seeds: SeedTree,
    x: int,
    y: int,
) -> TerrainModule:
    """Choose one winner from the candidates for one cell.

    Every candidate pair contributes one win to its pair winner; the candidate
    with the most wins wins, ties going to the higher claim and then the lower
    terrain id.  Pair outcomes depend on the cell, the unordered pair and the
    root, so the result is deterministic and independent of candidate order.
    """
    candidates = tuple(modules)
    if not candidates:
        raise ValueError("arbitration requires at least one candidate")
    if len(claims) != len(candidates):
        raise ValueError("arbitration requires one claim per candidate")
    if len(candidates) == 1:
        return candidates[0]

    wins = {candidate.spec.id: 0 for candidate in candidates}
    claim_by_id = {
        candidate.spec.id: float(claim)
        for candidate, claim in zip(candidates, claims)
    }
    for (first, first_claim), (second, second_claim) in combinations(
        zip(candidates, claims), 2
    ):
        winner = _pair_winner(
            first,
            float(first_claim),
            second,
            float(second_claim),
            compatibility,
            seeds,
            x,
            y,
        )
        wins[winner.spec.id] += 1
    return max(
        candidates,
        key=lambda candidate: (
            wins[candidate.spec.id],
            claim_by_id[candidate.spec.id],
            -candidate.spec.id,
        ),
    )


__all__ = ["SHARE_FLATTEN", "arbitrate"]
