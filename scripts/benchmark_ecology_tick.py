#!/usr/bin/env python3
"""Independent P9 benchmark for the 16-active-local ecology tick budget.

The scenario builds a deterministic local-region pool from a world seed,
selects 16 agent-rich active local regions plus 48 inactive regions, and times
real ``World.tick(now)`` calls.  State creation is setup, not a tick, and the
first timed tick is reported separately as the cold tick.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adventure.actors import Actor  # noqa: E402
from adventure.ecology import EcologyConfig, RegionKey  # noqa: E402
from adventure.ecology.core.region import LOCAL_REGION_SIZE  # noqa: E402
from adventure.world import World  # noqa: E402

DEFAULT_SEED = "performance"
DEFAULT_BASE_TIME = 1000.0
DEFAULT_TICKS = 60
DEFAULT_DT = 0.25
DEFAULT_ACTIVE = 16
DEFAULT_INACTIVE = 48
DEFAULT_GRID = 10
DEFAULT_BUDGET_MS = 50.0
DEFAULT_ACTIVE_MODE = "block"
DEFAULT_TARGET_AGENTS = 360


def _agent_count(state) -> int:
    return len(state.agents.creatures) if state.agents is not None else 0


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def _stats(times: list[float]) -> dict[str, float]:
    if not times:
        return {"avg": 0.0, "median": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "avg": statistics.fmean(times),
        "median": statistics.median(times),
        "p95": _percentile(times, 0.95),
        "max": max(times),
    }


def run(
    *,
    seed: str = DEFAULT_SEED,
    base_time: float = DEFAULT_BASE_TIME,
    ticks: int = DEFAULT_TICKS,
    dt: float = DEFAULT_DT,
    active: int = DEFAULT_ACTIVE,
    inactive: int = DEFAULT_INACTIVE,
    grid: int = DEFAULT_GRID,
    budget_ms: float = DEFAULT_BUDGET_MS,
    active_mode: str = DEFAULT_ACTIVE_MODE,
    target_agents: int = DEFAULT_TARGET_AGENTS,
) -> dict[str, object]:
    if grid * grid < active + inactive:
        raise ValueError("grid must contain active + inactive local regions")
    if active < 1 or inactive < 0 or ticks < 1 or dt <= 0.0:
        raise ValueError("invalid benchmark shape")

    with tempfile.TemporaryDirectory() as temp:
        save_path = Path(temp) / "benchmark-world.json"
        ttl = max(60.0, ticks * dt + 60.0)
        world = World(
            seed=seed,
            save_path=save_path,
            actors=[Actor("benchmark-actor", "human", "Benchmark", 0, 0, 0)],
            ecology_config=EcologyConfig(
                interest_ttl_seconds=ttl,
                max_active_local_regions=active,
            ),
            ecology_clock=lambda: base_time,
        )
        setup_started = time.perf_counter()
        cells: list[tuple[int, int, int, RegionKey]] = []
        for gy in range(grid):
            for gx in range(grid):
                region = RegionKey.local(
                    gx * LOCAL_REGION_SIZE, gy * LOCAL_REGION_SIZE
                )
                state = world.ecology.region_state(region, now=base_time)
                cells.append((gx, gy, _agent_count(state), region))

        if active_mode == "block":
            side = math.isqrt(active)
            if side * side != active or side > grid:
                raise ValueError(
                    "block active mode needs a square active count within grid"
                )
            active_cells = [
                item for item in cells if item[0] < side and item[1] < side
            ]
        elif active_mode == "densest":
            active_cells = sorted(
                cells, key=lambda item: (-item[2], item[1], item[0])
            )[:active]
        else:
            raise ValueError("active_mode must be 'block' or 'densest'")
        active_keys = {item[3] for item in active_cells}
        remaining = sorted(
            (item for item in cells if item[3] not in active_keys),
            key=lambda item: (item[2], item[1], item[0]),
        )
        if inactive > len(remaining):
            raise ValueError("not enough regions for the requested inactive count")
        active_agent_sum = sum(item[2] for item in active_cells)
        best_start = 0
        best_delta: int | None = None
        for start in range(len(remaining) - inactive + 1):
            total = active_agent_sum + sum(
                item[2] for item in remaining[start : start + inactive]
            )
            delta = abs(total - target_agents)
            if best_delta is None or delta < best_delta:
                best_start = start
                best_delta = delta
        inactive_cells = remaining[best_start : best_start + inactive]
        if len(inactive_cells) != inactive:
            raise ValueError("not enough regions for the requested inactive count")

        for _gx, _gy, _count, region in active_cells:
            origin_x, origin_y = region.origin
            world.register_interest_rect(
                origin_x,
                origin_y,
                origin_x + region.size - 1,
                origin_y + region.size - 1,
                now=base_time,
            )
        setup_seconds = time.perf_counter() - setup_started

        tick_times: list[float] = []
        for index in range(ticks):
            now = base_time + dt * (index + 1)
            started = time.perf_counter()
            world.tick(now)
            tick_times.append((time.perf_counter() - started) * 1000.0)
        active_now = len(world.ecology.active_local_regions(now=base_time + dt * ticks))

    all_stats = _stats(tick_times)
    warm_stats = _stats(tick_times[1:])
    return {
        "seed": seed,
        "grid": grid,
        "active_mode": active_mode,
        "target_agents": target_agents,
        "active_regions": active,
        "inactive_regions": inactive,
        "active_agents": sum(item[2] for item in active_cells),
        "inactive_agents": sum(item[2] for item in inactive_cells),
        "stored_agents": sum(item[2] for item in active_cells)
        + sum(item[2] for item in inactive_cells),
        "grid_agents": sum(item[2] for item in cells),
        "setup_seconds": setup_seconds,
        "ticks": ticks,
        "dt": dt,
        "active_at_end": active_now,
        "cold_first_tick_ms": tick_times[0],
        "warm": warm_stats,
        "all": all_stats,
        "tick_times_ms": tick_times,
        "budget_ms": budget_ms,
        "within_budget": max(tick_times) <= budget_ms,
        "warm_within_budget": warm_stats["max"] <= budget_ms,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", default=DEFAULT_SEED)
    parser.add_argument("--ticks", type=int, default=DEFAULT_TICKS)
    parser.add_argument("--dt", type=float, default=DEFAULT_DT)
    parser.add_argument("--active", type=int, default=DEFAULT_ACTIVE)
    parser.add_argument("--inactive", type=int, default=DEFAULT_INACTIVE)
    parser.add_argument("--grid", type=int, default=DEFAULT_GRID)
    parser.add_argument("--budget-ms", type=float, default=DEFAULT_BUDGET_MS)
    parser.add_argument(
        "--active-mode",
        choices=("block", "densest"),
        default=DEFAULT_ACTIVE_MODE,
    )
    parser.add_argument("--target-agents", type=int, default=DEFAULT_TARGET_AGENTS)
    args = parser.parse_args()
    result = run(
        seed=args.seed,
        ticks=args.ticks,
        dt=args.dt,
        active=args.active,
        inactive=args.inactive,
        grid=args.grid,
        budget_ms=args.budget_ms,
        active_mode=args.active_mode,
        target_agents=args.target_agents,
    )
    print(
        f"scenario: seed={result['seed']} grid={result['grid']}x{result['grid']} "
        f"active_mode={result['active_mode']} target_agents={result['target_agents']} "
        f"active_regions={result['active_regions']} inactive_regions={result['inactive_regions']} "
        f"stored_agents={result['stored_agents']} "
        f"(active={result['active_agents']}, inactive={result['inactive_agents']}, "
        f"grid_total={result['grid_agents']})"
    )
    print(
        f"setup: {result['setup_seconds']:.3f}s, ticks={result['ticks']} "
        f"dt={result['dt']}s active_at_end={result['active_at_end']}"
    )
    print(f"cold first tick: {result['cold_first_tick_ms']:.3f} ms")
    for label in ("warm", "all"):
        stats = result[label]
        print(
            f"{label}: avg={stats['avg']:.3f} ms median={stats['median']:.3f} ms "
            f"p95={stats['p95']:.3f} ms max={stats['max']:.3f} ms"
        )
    print(
        f"budget: {result['budget_ms']:.1f} ms/tick; "
        f"all_ticks_within_budget={result['within_budget']} "
        f"warm_ticks_within_budget={result['warm_within_budget']}"
    )
    return 0 if result["within_budget"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
