"""Pure-Python synthetic benchmark for the ecology tick budget.

The default shape mirrors the approved scale ceiling: four observers, nine
visible chunks and about ten objects per chunk give 360 active animals spread
over 16 active local regions.  This is an interface/performance baseline only;
it is not connected to the game world.
"""

from __future__ import annotations

import argparse
import heapq
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass

from ..seeds import seed_value
from ..terrain.root.derive import SeedTree
from .core.region import SCALE_LOCAL, RegionKey, RegionRandom

DEFAULT_AGENT_COUNT = 360
DEFAULT_REGION_COUNT = 16
DEFAULT_TICK_COUNT = 60
TICK_BUDGET_MS = 50.0
DEFAULT_SEED = "ecology-benchmark"


def _require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _require_budget(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("tick_budget_ms must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError("tick_budget_ms must be finite and positive")
    return number


class BenchmarkAgent:
    """Slotted synthetic animal used by the benchmark loop."""

    __slots__ = (
        "agent_id",
        "region_index",
        "energy",
        "max_reserve",
        "maintenance",
        "activity",
        "age",
        "event_interval",
        "next_event_tick",
    )

    def __init__(
        self,
        agent_id: int,
        region_index: int,
        energy: float,
        max_reserve: float,
        maintenance: float,
        activity: float,
        event_interval: int,
    ) -> None:
        self.agent_id = agent_id
        self.region_index = region_index
        self.energy = energy
        self.max_reserve = max_reserve
        self.maintenance = maintenance
        self.activity = activity
        self.age = 0
        self.event_interval = event_interval
        self.next_event_tick = 0


@dataclass(frozen=True, slots=True)
class BenchmarkResult:
    """Timing summary for one synthetic benchmark run."""

    agents: int
    regions: int
    ticks: int
    total_seconds: float
    average_tick_ms: float
    max_tick_ms: float
    tick_times_ms: tuple[float, ...]
    events_processed: int
    tick_budget_ms: float

    @property
    def within_budget(self) -> bool:
        return (
            self.average_tick_ms <= self.tick_budget_ms
            and self.max_tick_ms <= self.tick_budget_ms
        )


def run_benchmark(
    agents: int = DEFAULT_AGENT_COUNT,
    regions: int = DEFAULT_REGION_COUNT,
    ticks: int = DEFAULT_TICK_COUNT,
    *,
    seed: str = DEFAULT_SEED,
    tick_budget_ms: float = TICK_BUDGET_MS,
) -> BenchmarkResult:
    """Run the synthetic agents/energy/event loop and return timings."""
    agents_count = _require_positive_int(agents, "agents")
    region_count = _require_positive_int(regions, "regions")
    tick_count = _require_positive_int(ticks, "ticks")
    budget_ms = _require_budget(tick_budget_ms)
    if not isinstance(seed, str) or seed.strip() == "":
        raise ValueError("seed must be a non-empty string")

    run_started = time.perf_counter()
    tree = SeedTree(seed_value(seed), DEFAULT_SEED)
    columns = max(1, math.ceil(math.sqrt(region_count)))
    region_keys = tuple(
        RegionKey(SCALE_LOCAL, index % columns, index // columns)
        for index in range(region_count)
    )
    region_rngs = tuple(RegionRandom(tree, key) for key in region_keys)

    agents_list: list[BenchmarkAgent] = []
    for index in range(agents_count):
        region_index = index % region_count
        rng = region_rngs[region_index]
        max_reserve = 80.0 + 40.0 * rng.unit("reserve", index)
        energy = max_reserve * (0.35 + 0.40 * rng.unit("energy", index))
        maintenance = 0.12 + 0.13 * rng.unit("maintenance", index)
        activity = 0.03 + 0.05 * rng.unit("activity", index)
        interval = 4 + int(rng.unit("interval", index) * 5)
        agent = BenchmarkAgent(
            index,
            region_index,
            energy,
            max_reserve,
            maintenance,
            activity,
            interval,
        )
        agent.next_event_tick = int(rng.unit("first_event", index) * interval)
        agents_list.append(agent)

    event_queue: list[tuple[int, int, int]] = []
    sequence = 0
    for index, agent in enumerate(agents_list):
        heapq.heappush(event_queue, (agent.next_event_tick, sequence, index))
        sequence += 1

    tick_times: list[float] = []
    events_processed = 0
    for tick in range(tick_count):
        tick_started = time.perf_counter()
        for agent in agents_list:
            agent.age += 1
            agent.energy -= agent.maintenance + agent.activity
            if agent.energy < 0.0:
                agent.energy = 0.0
        while event_queue and event_queue[0][0] <= tick:
            event_tick, _sequence, agent_index = heapq.heappop(event_queue)
            agent = agents_list[agent_index]
            if agent.energy <= agent.max_reserve * 0.85:
                rng = region_rngs[agent.region_index]
                gain = agent.max_reserve * (
                    0.15 + 0.35 * rng.unit("forage", agent.agent_id, tick)
                )
                agent.energy = min(agent.max_reserve, agent.energy + gain)
            events_processed += 1
            next_tick = event_tick + agent.event_interval
            agent.next_event_tick = next_tick
            if next_tick < tick_count:
                heapq.heappush(event_queue, (next_tick, sequence, agent_index))
                sequence += 1
        tick_times.append((time.perf_counter() - tick_started) * 1000.0)

    total_seconds = time.perf_counter() - run_started
    average_tick_ms = sum(tick_times) / len(tick_times)
    return BenchmarkResult(
        agents=agents_count,
        regions=region_count,
        ticks=tick_count,
        total_seconds=total_seconds,
        average_tick_ms=average_tick_ms,
        max_tick_ms=max(tick_times),
        tick_times_ms=tuple(tick_times),
        events_processed=events_processed,
        tick_budget_ms=budget_ms,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point; reports timing and warns over budget."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agents", type=int, default=DEFAULT_AGENT_COUNT)
    parser.add_argument("--regions", type=int, default=DEFAULT_REGION_COUNT)
    parser.add_argument("--ticks", type=int, default=DEFAULT_TICK_COUNT)
    parser.add_argument("--budget-ms", type=float, default=TICK_BUDGET_MS)
    parser.add_argument("--seed", default=DEFAULT_SEED)
    args = parser.parse_args(argv)

    result = run_benchmark(
        agents=args.agents,
        regions=args.regions,
        ticks=args.ticks,
        seed=args.seed,
        tick_budget_ms=args.budget_ms,
    )
    print(
        f"ecology benchmark: {result.agents} agents / {result.regions} regions / "
        f"{result.ticks} ticks; total {result.total_seconds * 1000.0:.2f} ms; "
        f"tick avg {result.average_tick_ms:.3f} ms, max {result.max_tick_ms:.3f} ms "
        f"(budget {result.tick_budget_ms:.1f} ms/tick); "
        f"{result.events_processed} events"
    )
    if result.within_budget:
        print("within tick budget")
    else:
        print(
            "warning: tick budget exceeded "
            f"({result.average_tick_ms:.3f} ms avg / "
            f"{result.max_tick_ms:.3f} ms max)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "BenchmarkAgent",
    "BenchmarkResult",
    "DEFAULT_AGENT_COUNT",
    "DEFAULT_REGION_COUNT",
    "DEFAULT_SEED",
    "DEFAULT_TICK_COUNT",
    "TICK_BUDGET_MS",
    "main",
    "run_benchmark",
]
