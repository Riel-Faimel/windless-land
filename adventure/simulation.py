"""The shared server-side simulation loop.

The real server process starts one :class:`WorldSimulation` thread.  It drives
``World.tick(now)`` for creature wandering and plant regrowth, and saves the
world at a bounded cadence instead of on every tick.

``World.tick`` itself never starts a thread, so unit tests and non-server
callers keep explicit control.  Extra periodic systems (for example flower
regrowth from another layer) attach to the same loop through
``World.add_tick_listener``; they must not start their own thread.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

DEFAULT_SIMULATION_INTERVAL_SECONDS = 0.25
DEFAULT_SIMULATION_SAVE_INTERVAL_SECONDS = 15.0


class WorldSimulation:
    """Background thread that calls ``world.tick`` and periodically saves."""

    def __init__(
        self,
        world: Any,
        *,
        interval: float = DEFAULT_SIMULATION_INTERVAL_SECONDS,
        save_interval: float = DEFAULT_SIMULATION_SAVE_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.time,
        name: str = "adventure-simulation",
    ) -> None:
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or interval <= 0
        ):
            raise ValueError("simulation interval must be a positive number")
        if (
            isinstance(save_interval, bool)
            or not isinstance(save_interval, (int, float))
            or save_interval <= 0
        ):
            raise ValueError("simulation save interval must be a positive number")
        if not callable(clock):
            raise TypeError("simulation clock must be callable")
        if not callable(getattr(world, "tick", None)):
            raise TypeError("simulation world must provide tick(now)")
        self.world = world
        self.interval = float(interval)
        self.save_interval = float(save_interval)
        self._clock = clock
        self._name = name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_saved = float(clock())

    # -------------------------------------------------------------- lifecycle

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._last_saved = float(self._clock())
        self._thread = threading.Thread(
            target=self._run,
            name=self._name,
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        if thread is not None and not thread.is_alive():
            self._thread = None

    def add_tick_listener(self, listener: Callable[[Any, float], Any]) -> Callable:
        """Register a periodic system on the same world tick (see World)."""
        return self.world.add_tick_listener(listener)

    # -------------------------------------------------------------- stepping

    def step(self, now: float | None = None) -> dict[str, Any]:
        """Run one tick and, when due, save the world."""
        current = float(self._clock() if now is None else now)
        result = self.world.tick(current)
        self._save_if_due()
        return result

    def _save_if_due(self) -> bool:
        if not self.world.has_unsaved_changes:
            return False
        current = float(self._clock())
        if current - self._last_saved < self.save_interval:
            return False
        self.world.save()
        self._last_saved = current
        return True

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.step()
            except Exception:  # noqa: BLE001 - keep the server simulation alive
                print("[adventure] simulation tick failed:", file=sys.stderr)
                traceback.print_exc()


__all__ = [
    "DEFAULT_SIMULATION_INTERVAL_SECONDS",
    "DEFAULT_SIMULATION_SAVE_INTERVAL_SECONDS",
    "WorldSimulation",
]
