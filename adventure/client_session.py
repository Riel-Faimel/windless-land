"""UI-thread state, prediction and reconciliation for the remote client.

The session is deliberately Qt-free.  The desktop window drives it from a
timer: :meth:`ClientSession.pump` applies completed worker events and
:meth:`ClientSession.request_view` asks for an occasional authoritative view.
Movement is predicted locally, bounded by a small pending window, and rolled
back or corrected from command acknowledgements and views.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .client import RemoteWorld
from .remote_worker import CommandEvent, MoveEvent, ViewEvent

#: Maximum number of locally predicted steps not yet acknowledged by the server.
MAX_PREDICTED_STEPS = 3
#: Retry delay while the prediction window is full (local-only; no network use).
FULL_WINDOW_RETRY_SECONDS = 0.04
#: Retry delay after an actor or terrain block, so a held key does not hammer
#: the server while it is pinned against an obstacle.
ACTOR_BLOCK_RETRY_SECONDS = 0.16
TERRAIN_BLOCK_RETRY_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class StepDecision:
    """Answer to one local movement request."""

    accepted: bool
    retry_after_seconds: float | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _PendingStep:
    request_id: int
    dx: int
    dy: int


@dataclass(frozen=True, slots=True)
class _Block:
    dx: int
    dy: int
    kind: str
    name: str
    until: float


class ClientSession:
    """Bridge an authoritative :class:`RemoteWorld` to an async worker."""

    def __init__(
        self,
        world: RemoteWorld,
        worker: Any,
        *,
        max_predicted_steps: int = MAX_PREDICTED_STEPS,
        view_interval: float = 0.5,
    ) -> None:
        if max_predicted_steps < 1:
            raise ValueError("max_predicted_steps must be positive")
        if view_interval <= 0.0:
            raise ValueError("view_interval must be positive")
        self.world = world
        self.worker = worker
        self.max_predicted_steps = int(max_predicted_steps)
        self.view_interval = float(view_interval)
        self.on_blocked: Callable[[str], None] | None = None

        self._pending: deque[_PendingStep] = deque()
        self._next_request_id = 1
        # Generic commands (interact, inventory_move, inventory…) are not
        # predicted; their authoritative results are applied as they arrive.
        self._pending_commands: dict[int, str] = {}
        self._next_command_id = 1
        #: Called on the UI thread when a generic command completes:
        #: ``(action, payload, error)``.
        self.on_command_result: Callable[
            [str, dict[str, Any] | None, BaseException | None], None
        ] | None = None
        self._server_x = int(world.x)
        self._server_y = int(world.y)
        self._server_steps = int(world.steps)
        self._blocked: _Block | None = None
        self._view_size = (33, 20)
        self._view_in_flight = False
        self._last_view_requested = 0.0
        self._resync_pending = False
        self._status: str | None = None
        self._started = False

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._started:
            return
        self.worker.start()
        self._started = True

    def stop(self) -> None:
        self._started = False
        self.worker.stop()

    @property
    def status(self) -> str | None:
        return self._status

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def view_in_flight(self) -> bool:
        return self._view_in_flight

    @property
    def pending_commands(self) -> int:
        """Number of generic commands queued but not yet acknowledged."""
        return len(self._pending_commands)

    @property
    def authoritative_self(self) -> tuple[int, int, int]:
        return self._server_x, self._server_y, self._server_steps

    @property
    def predicted_self(self) -> tuple[int, int, int]:
        x, y, steps = self._server_x, self._server_y, self._server_steps
        for step in self._pending:
            x += step.dx
            y += step.dy
            steps += 1
        return x, y, steps

    # -------------------------------------------------------------- views

    def set_view_size(self, cols: int, rows: int) -> None:
        if cols < 1 or rows < 1:
            raise ValueError("view dimensions must be positive")
        self._view_size = (int(cols), int(rows))

    def request_view(self, *, force: bool = False) -> bool:
        """Queue one view if none is in flight and the cadence allows it."""
        now = time.monotonic()
        if self._view_in_flight:
            return False
        if not force and now - self._last_view_requested < self.view_interval:
            return False
        self._view_in_flight = True
        self._last_view_requested = now
        self.worker.queue_view(*self._view_size)
        return True

    # -------------------------------------------------------------- generic commands

    def queue_command(self, command: dict[str, Any]) -> int:
        """Queue a non-movement actor command without blocking the UI thread.

        Commands run on the worker thread in the same ordered queue as views
        and predicted moves, so an ``interact`` queued after a move observes
        the server state after that move. Returns the local request id; the
        matching :class:`CommandEvent` is applied by :meth:`pump`.
        """
        queue_command = getattr(self.worker, "queue_command", None)
        if not callable(queue_command):
            raise RuntimeError("this transport does not support generic commands")
        if not isinstance(command, dict) or not isinstance(command.get("action"), str) or command.get("action") == "":
            raise ValueError("command must be an object with a non-empty action")
        request_id = self._next_command_id
        self._next_command_id += 1
        action = str(command["action"])
        # Queue first: if the transport rejects the command, no pending entry
        # is left behind waiting for an event that will never arrive.
        queue_command(request_id, dict(command))
        self._pending_commands[request_id] = action
        return request_id

    # -------------------------------------------------------------- movement

    def try_step(self, dx: int, dy: int) -> StepDecision:
        """Predict one step and queue its matching server command.

        The caller (the canvas) owns the visual cadence.  This method only
        accepts the prediction if the bounded window has room and the current
        direction is not in an obstacle cooldown.
        """
        if (dx, dy) == (0, 0):
            return StepDecision(False, None, "zero")
        if self._resync_pending:
            return StepDecision(False, FULL_WINDOW_RETRY_SECONDS, "resync")
        now = time.monotonic()
        if self._blocked is not None:
            if (dx, dy) == (self._blocked.dx, self._blocked.dy):
                if now < self._blocked.until:
                    return StepDecision(
                        False,
                        max(0.01, self._blocked.until - now),
                        f"blocked-{self._blocked.kind}",
                    )
            self._blocked = None
        if len(self._pending) >= self.max_predicted_steps:
            return StepDecision(False, FULL_WINDOW_RETRY_SECONDS, "full")

        request_id = self._next_request_id
        self._next_request_id += 1
        self._pending.append(_PendingStep(request_id, dx, dy))
        self._publish_prediction()
        self.worker.queue_move(request_id, dx, dy, 1)
        # A test/fake transport may complete synchronously; a real worker will
        # normally deliver this in a later pump().
        self.pump()
        return StepDecision(True)

    def pump(self) -> bool:
        """Apply all completed worker events; return whether UI state changed."""
        changed = False
        for event in self.worker.poll():
            if isinstance(event, ViewEvent):
                changed = self._apply_view(event) or changed
            elif isinstance(event, MoveEvent):
                changed = self._apply_move(event) or changed
            elif isinstance(event, CommandEvent):
                changed = self._apply_command(event) or changed
        return changed

    # -------------------------------------------------------------- event handlers

    def _apply_view(self, event: ViewEvent) -> bool:
        self._view_in_flight = False
        if event.error is not None:
            self._status = "连接较慢，正在重试…"
            return False
        state = event.state
        if state is None:
            return False
        try:
            self.world._apply_state(state)
            actor = state.get("self")
            if not isinstance(actor, dict):
                raise ValueError("view state has no self actor")
            self._server_x = int(actor["x"])
            self._server_y = int(actor["y"])
            self._server_steps = int(actor.get("steps", 0))
        except Exception:  # noqa: BLE001 - protocol failures must not kill the UI
            self._status = "服务端返回了无效的世界状态，正在重试…"
            return False

        self._resync_pending = False
        self._publish_prediction()
        if self._status is not None:
            self._status = None
        return True

    def _apply_move(self, event: MoveEvent) -> bool:
        pending_index = None
        for index, step in enumerate(self._pending):
            if step.request_id == event.request_id:
                pending_index = index
                break
        if pending_index is None:
            # A command acknowledged after a resync cleared its prediction.
            return False
        pending_step = self._pending[pending_index]
        del self._pending[pending_index]

        if event.error is not None:
            self._handle_command_error(str(event.error))
            return True
        payload = event.payload or {}
        result = payload.get("result") or {}
        actor = payload.get("actor")
        if isinstance(actor, dict):
            self._server_x = int(actor["x"])
            self._server_y = int(actor["y"])
            self._server_steps = int(actor.get("steps", 0))
            revision = payload.get("revision")
            if isinstance(revision, int) and not isinstance(revision, bool):
                self.world.revision = revision
        moved = int(result.get("moved", 0))
        if moved > 0:
            self._blocked = None
        else:
            blocked = result.get("blockedBy") or {}
            kind = blocked.get("kind") or "terrain"
            name = str(blocked.get("name") or "其他角色")
            delay = (
                ACTOR_BLOCK_RETRY_SECONDS
                if kind == "actor"
                else TERRAIN_BLOCK_RETRY_SECONDS
            )
            self._blocked = _Block(
                pending_step.dx,
                pending_step.dy,
                kind,
                name,
                time.monotonic() + delay,
            )
            if self.on_blocked is not None:
                message = (
                    f"{name} 挡住了去路"
                    if kind == "actor"
                    else "地形挡住了去路"
                )
                self.on_blocked(message)
        self._publish_prediction()
        return True

    def _apply_command(self, event: CommandEvent) -> bool:
        """Apply one finished generic command (interact/inventory/…)."""
        action = self._pending_commands.pop(event.request_id, None)
        if event.error is not None:
            self._notify_command(action or "command", None, event.error)
            return True
        payload = event.payload if isinstance(event.payload, dict) else {}
        if isinstance(payload.get("action"), str) and payload["action"] != "":
            action = payload["action"]
        action = action or "command"
        try:
            revision = payload.get("revision")
            if isinstance(revision, int) and not isinstance(revision, bool):
                self.world.revision = revision
            inventory = payload.get("inventory")
            if inventory is not None:
                self.world.apply_inventory(inventory)
        except Exception as error:  # noqa: BLE001 - protocol failures must not kill the UI
            self._notify_command(action, None, error)
            return True
        self._notify_command(action, payload, None)
        # Let the next view pick up tile/actor changes (for example a picked
        # flower) promptly instead of waiting for the periodic view poll.
        self.request_view(force=True)
        return True

    def _notify_command(
        self,
        action: str,
        payload: dict[str, Any] | None,
        error: BaseException | None,
    ) -> None:
        callback = self.on_command_result
        if callback is not None:
            callback(action, payload, error)

    def _handle_command_error(self, message: str) -> None:
        # The command may or may not have reached the server.  Do not retry it
        # blindly; clear predictions and rebuild from a fresh view instead.
        self._pending.clear()
        self._blocked = None
        self._resync_pending = True
        self._status = "与服务器同步中…"
        self._publish_prediction()
        if not self._view_in_flight:
            self._view_in_flight = True
            self._last_view_requested = time.monotonic()
            self.worker.queue_view(*self._view_size)

    # -------------------------------------------------------------- state projection

    def _publish_prediction(self) -> None:
        x, y, steps = self.predicted_self
        self.world.x = x
        self.world.y = y
        self.world.steps = steps
        self_actor = self.world.self_actor
        if self_actor is not None:
            self_actor.x = x
            self_actor.y = y
            self_actor.steps = steps
        actors = getattr(self.world, "actors", ())
        for actor in actors:
            if actor.actor_id == self.world.actor_id:
                actor.x = x
                actor.y = y
                actor.steps = steps
                break


__all__ = [
    "ACTOR_BLOCK_RETRY_SECONDS",
    "ClientSession",
    "FULL_WINDOW_RETRY_SECONDS",
    "MAX_PREDICTED_STEPS",
    "TERRAIN_BLOCK_RETRY_SECONDS",
    "StepDecision",
]
