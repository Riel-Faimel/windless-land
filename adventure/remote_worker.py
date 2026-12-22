"""Background HTTP transport used by the desktop client.

The UI thread only talks to :class:`ClientSession`; this module owns the one
worker that performs view and command requests.  Keeping the network work on a
separate, single-threaded queue means a slow terrain generation request never
freezes rendering or input, and commands/views cannot pile up concurrently.
"""

from __future__ import annotations

import queue
import threading
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from .client import ConnectionInfo, RemoteWorldError, _request_wire

#: Extra cells requested around the visible viewport by background syncs.
#: The extra buffer hides a few predicted steps and the lag between view polls.
SYNC_VIEW_MARGIN = 8


@dataclass(frozen=True, slots=True)
class ViewEvent:
    """Result of one background view request."""

    cols: int
    rows: int
    state: dict[str, Any] | None
    error: BaseException | None


@dataclass(frozen=True, slots=True)
class MoveEvent:
    """Result of one background actor command."""

    request_id: int
    payload: dict[str, Any] | None
    error: BaseException | None


@dataclass(frozen=True, slots=True)
class CommandEvent:
    """Result of one generic (non-movement) background actor command."""

    request_id: int
    payload: dict[str, Any] | None
    error: BaseException | None


@dataclass(frozen=True, slots=True)
class EcologyEvent:
    """Result of one read-only ecology debug summary request."""

    ecology: dict[str, Any] | None
    error: BaseException | None


@dataclass(frozen=True, slots=True)
class _ViewJob:
    cols: int
    rows: int


@dataclass(frozen=True, slots=True)
class _EcologyJob:
    pass


@dataclass(frozen=True, slots=True)
class _MoveJob:
    request_id: int
    dx: int
    dy: int
    steps: int


@dataclass(frozen=True, slots=True)
class _CommandJob:
    request_id: int
    command: dict[str, Any]


_STOP = object()


class RemoteConnection:
    """Thread-confined HTTP operations for one joined client controller."""

    def __init__(
        self,
        info: ConnectionInfo,
        *,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self.info = info
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({})
        )

    def view(
        self,
        cols: int,
        rows: int,
        *,
        margin: int = SYNC_VIEW_MARGIN,
    ) -> dict[str, Any]:
        info = self.info
        width = int(cols) + 2 * margin
        height = int(rows) + 2 * margin
        query = urlencode(
            {"center": info.actor_id, "width": width, "height": height}
        )
        payload = _request_wire(
            info.base_url,
            self._opener,
            "GET",
            f"/api/world/view?{query}",
            token=info.controller_token,
            world_id=info.world_id,
            timeout=info.timeout,
        )
        state = payload.get("state")
        if not isinstance(state, dict):
            raise RemoteWorldError("服务端返回了无效的世界状态。")
        return state

    def move(
        self,
        request_id: int,
        dx: int,
        dy: int,
        steps: int = 1,
    ) -> dict[str, Any]:
        # request_id is deliberately not sent: the server command is already
        # idempotent per move direction/count, and the worker returns the id in
        # its local event so the UI can reconcile its prediction.
        del request_id
        return self.command({"action": "move", "dx": dx, "dy": dy, "steps": steps})

    def command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send any generic actor command (interact, inventory, inventory_move…)."""
        info = self.info
        return _request_wire(
            info.base_url,
            self._opener,
            "POST",
            f"/api/actors/{quote(info.actor_id, safe='')}/commands",
            token=info.controller_token,
            world_id=info.world_id,
            body=dict(command),
            timeout=info.timeout,
        )

    def ecology_debug(self) -> dict[str, Any]:
        """Read the small binary ecology diagnostics summary (no view/interest changes)."""
        info = self.info
        payload = _request_wire(
            info.base_url,
            self._opener,
            "GET",
            "/api/world/ecology",
            token=info.controller_token,
            world_id=info.world_id,
            timeout=info.timeout,
        )
        ecology = payload.get("ecology")
        if not isinstance(ecology, dict):
            raise RemoteWorldError("服务端返回了无效的生态调试摘要。")
        return ecology


class RemoteWorker:
    """Single background thread executing queued view, move and generic command jobs in order."""

    def __init__(
        self,
        connection: Any,
        *,
        name: str = "adventure-remote",
    ) -> None:
        if not callable(getattr(connection, "view", None)):
            raise TypeError("connection must provide view(cols, rows)")
        if not callable(getattr(connection, "move", None)):
            raise TypeError("connection must provide move(id, dx, dy, steps)")
        self.connection = connection
        self._name = name
        self._jobs: queue.Queue[Any] = queue.Queue()
        self._events: queue.Queue[
            ViewEvent | MoveEvent | CommandEvent | EcologyEvent
        ] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopped.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=self._name,
            daemon=True,
        )
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def queue_view(self, cols: int, rows: int) -> None:
        if cols < 1 or rows < 1:
            raise ValueError("view dimensions must be positive")
        self._jobs.put(_ViewJob(int(cols), int(rows)))

    def queue_move(
        self,
        request_id: int,
        dx: int,
        dy: int,
        steps: int = 1,
    ) -> None:
        self._jobs.put(_MoveJob(int(request_id), int(dx), int(dy), int(steps)))

    def queue_command(self, request_id: int, command: dict[str, Any]) -> None:
        """Queue any generic actor command; it stays ordered with views/moves."""
        if not callable(getattr(self.connection, "command", None)):
            raise TypeError("connection must provide command(command) for generic commands")
        if not isinstance(command, dict):
            raise TypeError("command must be a dict")
        self._jobs.put(_CommandJob(int(request_id), dict(command)))

    def queue_ecology_debug(self) -> None:
        """Queue one read-only ecology diagnostics request."""
        if not callable(getattr(self.connection, "ecology_debug", None)):
            raise TypeError(
                "connection must provide ecology_debug() for ecology diagnostics"
            )
        self._jobs.put(_EcologyJob())

    def poll(self) -> list[ViewEvent | MoveEvent | CommandEvent | EcologyEvent]:
        """Return all completed events without blocking the caller."""
        events: list[ViewEvent | MoveEvent | CommandEvent] = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                return events

    def stop(self, *, wait: bool = True, timeout: float = 2.0) -> None:
        self._stopped.set()
        self._jobs.put(_STOP)
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is _STOP or self._stopped.is_set():
                return
            if isinstance(job, _MoveJob):
                try:
                    payload = self.connection.move(
                        job.request_id,
                        job.dx,
                        job.dy,
                        job.steps,
                    )
                except BaseException as error:  # noqa: BLE001 - delivered to the UI
                    self._events.put(MoveEvent(job.request_id, None, error))
                else:
                    self._events.put(MoveEvent(job.request_id, payload, None))
            elif isinstance(job, _ViewJob):
                try:
                    state = self.connection.view(job.cols, job.rows)
                except BaseException as error:  # noqa: BLE001 - delivered to the UI
                    self._events.put(ViewEvent(job.cols, job.rows, None, error))
                else:
                    self._events.put(ViewEvent(job.cols, job.rows, state, None))
            elif isinstance(job, _CommandJob):
                try:
                    payload = self.connection.command(job.command)
                except BaseException as error:  # noqa: BLE001 - delivered to the UI
                    self._events.put(CommandEvent(job.request_id, None, error))
                else:
                    self._events.put(CommandEvent(job.request_id, payload, None))
            elif isinstance(job, _EcologyJob):
                try:
                    ecology = self.connection.ecology_debug()
                except BaseException as error:  # noqa: BLE001 - delivered to the UI
                    self._events.put(EcologyEvent(None, error))
                else:
                    self._events.put(EcologyEvent(ecology, None))


__all__ = [
    "CommandEvent",
    "EcologyEvent",
    "MoveEvent",
    "RemoteConnection",
    "RemoteWorker",
    "SYNC_VIEW_MARGIN",
    "ViewEvent",
]
