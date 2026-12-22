"""Tests for the background transport, prediction, and reconciliation."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from adventure.client import RemoteWorld
from adventure.client_session import ClientSession
from adventure.remote_worker import (
    EcologyEvent,
    MoveEvent,
    RemoteWorker,
    ViewEvent,
)
from adventure.tests._wire_http import write_session_file

WIDTH = 33
HEIGHT = 20
VIEW_X0 = -16
VIEW_Y0 = -10


def _actor_payload(
    actor_id: str = "self",
    x: int = 0,
    y: int = 0,
    steps: int = 0,
    *,
    kind: str = "human",
    name: str = "Human",
) -> dict:
    return {
        "actorId": actor_id,
        "kind": kind,
        "name": name,
        "x": x,
        "y": y,
        "steps": steps,
    }


def _view_state(
    *,
    revision: int = 1,
    x: int = 0,
    y: int = 0,
    steps: int = 0,
    tiles: list[list[int]] | None = None,
    tile_value: int = 0,
) -> dict:
    if tiles is None:
        tiles = [[tile_value] * WIDTH for _ in range(HEIGHT)]
    return {
        "worldId": "world-1",
        "worldName": "测试世界",
        "generator": "terrain-v2",
        "seed": "session-test",
        "revision": revision,
        "generatedChunks": 2,
        "lastViewGenerated": 1,
        "selfActorId": "self",
        "self": _actor_payload(x=x, y=y, steps=steps),
        "actors": [_actor_payload(x=x, y=y, steps=steps)],
        "view": {
            "x0": VIEW_X0,
            "y0": VIEW_Y0,
            "width": WIDTH,
            "height": HEIGHT,
            "tiles": tiles,
        },
        "savePath": "session-test-world.json",
        "updatedAt": "2026-12-21T00:00:00+00:00",
    }


def _command_payload(
    *,
    moved: int = 1,
    x: int = 1,
    y: int = 0,
    steps: int = 1,
    revision: int = 2,
    blocked: dict | None = None,
) -> dict:
    return {
        "ok": True,
        "actorId": "self",
        "action": "move",
        "result": {
            "moved": moved,
            "blockedBy": blocked,
            "generated": 0,
        },
        "revision": revision,
        "actor": _actor_payload(x=x, y=y, steps=steps),
    }


class FakeWorker:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.views: list[tuple[int, int]] = []
        self.moves: list[tuple[int, int, int, int]] = []
        self._events: deque[ViewEvent | MoveEvent] = deque()

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def queue_view(self, cols: int, rows: int) -> None:
        self.views.append((cols, rows))

    def queue_move(self, request_id: int, dx: int, dy: int, steps: int) -> None:
        self.moves.append((request_id, dx, dy, steps))

    def poll(self) -> list[ViewEvent | MoveEvent]:
        events = list(self._events)
        self._events.clear()
        return events

    def emit(self, event: ViewEvent | MoveEvent) -> None:
        self._events.append(event)


class SessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        session_path = write_session_file(
            Path(self.temp.name) / "session.json",
            save_path=str(Path(self.temp.name) / "world.msgpack"),
            world_id="world-1",
            world_name="测试世界",
            seed="session-test",
        )
        self.world = RemoteWorld(session_path)
        self.world._apply_state(_view_state())
        self.worker = FakeWorker()
        self.session = ClientSession(
            self.world,
            self.worker,
            max_predicted_steps=2,
            view_interval=0.4,
        )
        self.session.start()

    def test_predictions_are_bounded_and_corrected(self) -> None:
        blocked_messages: list[str] = []
        self.session.on_blocked = blocked_messages.append

        first = self.session.try_step(1, 0)
        second = self.session.try_step(1, 0)
        full = self.session.try_step(1, 0)
        self.assertTrue(first.accepted)
        self.assertTrue(second.accepted)
        self.assertFalse(full.accepted)
        self.assertEqual(full.reason, "full")
        self.assertEqual(self.session.pending_count, 2)
        self.assertEqual(len(self.worker.moves), 2)
        self.assertEqual((self.world.x, self.world.y, self.world.steps), (2, 0, 2))
        self.assertEqual(self.world.actors[0].x, 2)

        first_id = self.worker.moves[0][0]
        second_id = self.worker.moves[1][0]
        self.worker.emit(MoveEvent(first_id, _command_payload(), None))
        self.assertTrue(self.session.pump())
        self.assertEqual(self.session.pending_count, 1)
        self.assertEqual((self.world.x, self.world.y), (2, 0))

        self.worker.emit(
            MoveEvent(
                second_id,
                _command_payload(
                    moved=0,
                    x=1,
                    steps=1,
                    blocked={"kind": "actor", "actorId": "other", "name": "Alice"},
                ),
                None,
            )
        )
        self.assertTrue(self.session.pump())
        self.assertEqual(self.session.pending_count, 0)
        self.assertEqual((self.world.x, self.world.y, self.world.steps), (1, 0, 1))
        self.assertEqual(blocked_messages, ["Alice 挡住了去路"])

        # The same blocked direction is rejected locally during the cooldown;
        # a different direction clears the block and can be predicted again.
        rejected = self.session.try_step(1, 0)
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.reason, "blocked-actor")
        turned = self.session.try_step(0, 1)
        self.assertTrue(turned.accepted)
        self.assertEqual((self.world.x, self.world.y), (1, 1))
        self.assertEqual(len(self.worker.moves), 3)

    def test_view_updates_tiles_and_preserves_predictions(self) -> None:
        self.session.try_step(1, 0)
        self.session.try_step(1, 0)
        self.assertTrue(self.session.request_view(force=True))
        self.assertTrue(self.session.view_in_flight)
        tiles = [[0] * WIDTH for _ in range(HEIGHT)]
        tiles[0][0] = 32  # wetland / variant 0
        self.worker.emit(
            ViewEvent(
                WIDTH,
                HEIGHT,
                _view_state(revision=7, x=0, y=0, tiles=tiles),
                None,
            )
        )
        self.assertTrue(self.session.pump())
        self.assertFalse(self.session.view_in_flight)
        self.assertEqual(self.world.revision, 7)
        self.assertEqual(self.world.tile_code(VIEW_X0, VIEW_Y0), 32)
        self.assertEqual(self.session.authoritative_self, (0, 0, 0))
        self.assertEqual((self.world.x, self.world.y, self.world.steps), (2, 0, 2))

    def test_command_error_clears_predictions_and_resyncs(self) -> None:
        self.assertTrue(self.session.try_step(1, 0).accepted)
        request_id = self.worker.moves[0][0]
        views_before = len(self.worker.views)
        self.worker.emit(MoveEvent(request_id, None, TimeoutError("slow")))
        self.session.pump()
        self.assertEqual(self.session.pending_count, 0)
        self.assertEqual((self.world.x, self.world.y), (0, 0))
        self.assertEqual(len(self.worker.views), views_before + 1)
        self.assertIsNotNone(self.session.status)
        self.assertFalse(self.session.try_step(1, 0).accepted)

        # The command may have reached the server before the timeout; the
        # corrective view supplies the authoritative truth.
        self.worker.emit(
            ViewEvent(
                WIDTH,
                HEIGHT,
                _view_state(revision=8, x=1, y=0, steps=1),
                None,
            )
        )
        self.session.pump()
        self.assertIsNone(self.session.status)
        self.assertEqual((self.world.x, self.world.y, self.world.steps), (1, 0, 1))
        self.assertTrue(self.session.try_step(1, 0).accepted)

    def test_view_error_is_retryable_and_not_fatal(self) -> None:
        self.assertTrue(self.session.request_view(force=True))
        self.worker.emit(
            ViewEvent(WIDTH, HEIGHT, None, OSError("connection reset"))
        )
        self.assertFalse(self.session.pump())
        self.assertFalse(self.session.view_in_flight)
        self.assertIsNotNone(self.session.status)
        self.assertTrue(self.session.request_view(force=True))
        self.worker.emit(ViewEvent(WIDTH, HEIGHT, _view_state(), None))
        self.session.pump()
        self.assertIsNone(self.session.status)
        self.assertEqual(self.session.predicted_self, self.session.authoritative_self)

    def test_view_requests_are_throttled_and_coalesced(self) -> None:
        with patch("adventure.client_session.time.monotonic", return_value=100.0):
            self.assertTrue(self.session.request_view())
            self.assertFalse(self.session.request_view())
        self.worker.emit(ViewEvent(WIDTH, HEIGHT, _view_state(), None))
        with patch("adventure.client_session.time.monotonic", return_value=100.1):
            self.session.pump()
            self.assertFalse(self.session.request_view())
            self.assertTrue(self.session.request_view(force=True))
            self.assertFalse(self.session.request_view())


class _FakeConnection:
    def __init__(self) -> None:
        self.view_calls = 0
        self.move_calls: list[tuple[int, int, int]] = []
        self.ecology_calls = 0
        self.release_event = threading.Event()
        self.block_moves = False

    def view(self, cols: int, rows: int) -> dict:
        self.view_calls += 1
        return _view_state(revision=self.view_calls)

    def move(self, request_id: int, dx: int, dy: int, steps: int) -> dict:
        self.move_calls.append((dx, dy, steps))
        if self.block_moves:
            self.release_event.wait(2.0)
        return _command_payload(x=dx * len(self.move_calls), steps=len(self.move_calls))

    def ecology_debug(self) -> dict:
        self.ecology_calls += 1
        return {"version": 5, "knownLocalRegions": 2, "activeLocalRegions": 1}


class WorkerTests(unittest.TestCase):
    def _wait_for_events(
        self,
        worker: RemoteWorker,
        count: int,
        timeout: float = 2.0,
    ) -> list[ViewEvent | MoveEvent]:
        events: list[ViewEvent | MoveEvent] = []
        deadline = time.monotonic() + timeout
        while len(events) < count and time.monotonic() < deadline:
            events.extend(worker.poll())
            if len(events) < count:
                time.sleep(0.005)
        return events

    def test_queues_commands_and_views_in_order(self) -> None:
        connection = _FakeConnection()
        worker = RemoteWorker(connection)
        worker.start()
        try:
            worker.queue_move(1, 1, 0, 1)
            worker.queue_view(33, 20)
            worker.queue_move(2, 0, 1, 1)
            events = self._wait_for_events(worker, 3)
        finally:
            worker.stop()
        self.assertEqual(len(events), 3)
        self.assertIsInstance(events[0], MoveEvent)
        self.assertEqual(events[0].request_id, 1)
        self.assertIsInstance(events[1], ViewEvent)
        self.assertEqual(events[1].cols, 33)
        self.assertIsInstance(events[2], MoveEvent)
        self.assertEqual(events[2].request_id, 2)
        self.assertEqual(connection.move_calls, [(1, 0, 1), (0, 1, 1)])

    def test_queue_ecology_debug_returns_an_async_ecology_event(self) -> None:
        connection = _FakeConnection()
        worker = RemoteWorker(connection)
        worker.start()
        try:
            worker.queue_ecology_debug()
            events = self._wait_for_events(worker, 1)
        finally:
            worker.stop()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], EcologyEvent)
        self.assertIsNone(events[0].error)
        self.assertEqual(events[0].ecology["version"], 5)
        self.assertEqual(connection.ecology_calls, 1)

    def test_submitting_a_slow_command_does_not_block_the_caller(self) -> None:
        connection = _FakeConnection()
        connection.block_moves = True
        worker = RemoteWorker(connection)
        worker.start()
        try:
            started = time.monotonic()
            worker.queue_move(1, 1, 0, 1)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.2)
            self.assertEqual(worker.poll(), [])
            connection.release_event.set()
            events = self._wait_for_events(worker, 1)
        finally:
            worker.stop()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], MoveEvent)

    def test_view_errors_are_delivered(self) -> None:
        class _BrokenConnection(_FakeConnection):
            def view(self, cols: int, rows: int) -> dict:
                raise OSError("connection reset")

        worker = RemoteWorker(_BrokenConnection())
        worker.start()
        try:
            worker.queue_view(33, 20)
            events = self._wait_for_events(worker, 1)
        finally:
            worker.stop()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], ViewEvent)
        self.assertIsNone(events[0].state)
        self.assertIsInstance(events[0].error, OSError)


if __name__ == "__main__":
    unittest.main()
