"""Async client tests for generic commands and inventory reconciliation."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path

from adventure.api import API_VERSION, GameApiServer
from adventure.client import RemoteWorld, RemoteWorldError
from adventure.client_session import ClientSession
from adventure.remote_worker import (
    CommandEvent,
    MoveEvent,
    RemoteConnection,
    RemoteWorker,
    ViewEvent,
)
from adventure.world import World

WIDTH = 33
HEIGHT = 20
VIEW_X0 = -16
VIEW_Y0 = -10


def _empty_inventory() -> dict:
    return {"hotbar": [None] * 9, "backpack": [None] * 27}


def _inventory_with_hotbar(stack: dict, index: int = 0) -> dict:
    inventory = _empty_inventory()
    inventory["hotbar"][index] = dict(stack)
    return inventory


def _actor_payload(actor_id: str = "self", x: int = 0, y: int = 0, steps: int = 0, **extra) -> dict:
    payload = {
        "actorId": actor_id,
        "kind": "human",
        "name": "Human",
        "x": x,
        "y": y,
        "steps": steps,
    }
    payload.update(extra)
    return payload


def _view_state(
    *,
    revision: int = 1,
    x: int = 0,
    y: int = 0,
    steps: int = 0,
    tiles: list[list[int]] | None = None,
    inventory: dict | None = None,
) -> dict:
    if tiles is None:
        tiles = [[0] * WIDTH for _ in range(HEIGHT)]
    state = {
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
    if inventory is not None:
        state["inventory"] = inventory
    return state


def _move_payload(*, x: int = 1, steps: int = 1, revision: int = 2) -> dict:
    return {
        "ok": True,
        "actorId": "self",
        "action": "move",
        "result": {"moved": 1, "blockedBy": None, "generated": 0},
        "revision": revision,
        "actor": _actor_payload(x=x, steps=steps),
    }


class FakeWorker:
    def __init__(self, *, support_commands: bool = True) -> None:
        self.started = False
        self.stopped = False
        self.views: list[tuple[int, int]] = []
        self.moves: list[tuple[int, int, int, int]] = []
        self.commands: list[tuple[int, dict]] = []
        self._events: deque = deque()
        if support_commands:
            self.queue_command = self._queue_command

    def _queue_command(self, request_id: int, command: dict) -> None:
        self.commands.append((request_id, dict(command)))

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def queue_view(self, cols: int, rows: int) -> None:
        self.views.append((cols, rows))

    def queue_move(self, request_id: int, dx: int, dy: int, steps: int) -> None:
        self.moves.append((request_id, dx, dy, steps))

    def poll(self) -> list:
        events = list(self._events)
        self._events.clear()
        return events

    def emit(self, event) -> None:
        self._events.append(event)


class ClientSessionInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        session_path = Path(self.temp.name) / "session.json"
        session_path.write_text(
            json.dumps(
                {
                    "app": "yam-adventure",
                    "apiVersion": API_VERSION,
                    "capabilities": [],
                    "host": "127.0.0.1",
                    "port": 1,
                    "token": "host-token",
                    "pid": 1,
                    "startedAt": 0,
                    "savePath": str(Path(self.temp.name) / "world.json"),
                    "worldId": "world-1",
                    "worldName": "测试世界",
                    "generator": "terrain-v2",
                    "seed": "session-test",
                    "controllerTtlSeconds": 20,
                }
            ),
            encoding="utf-8",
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

    def test_queue_command_applies_inventory_revision_and_callback(self) -> None:
        results: list[tuple] = []
        self.session.on_command_result = lambda action, payload, error: results.append(
            (action, payload, error)
        )
        request_id = self.session.queue_command({"action": "interact"})
        self.assertEqual(self.session.pending_commands, 1)
        self.assertEqual(self.worker.commands, [(request_id, {"action": "interact"})])
        self.assertEqual(self.world.inventory, _empty_inventory())

        inventory = _inventory_with_hotbar({"item": "flower_cluster", "count": 2})
        payload = {
            "ok": True,
            "actorId": "self",
            "action": "interact",
            "result": {
                "collected": {
                    "item": "flower_cluster",
                    "count": 1,
                    "source": {"kind": "flower", "x": 0, "y": 0},
                }
            },
            "revision": 10,
            "inventory": inventory,
        }
        self.worker.emit(CommandEvent(request_id, payload, None))
        self.assertTrue(self.session.pump())
        self.assertEqual(self.session.pending_commands, 0)
        self.assertEqual(self.world.revision, 10)
        self.assertEqual(self.world.inventory, inventory)
        self.assertEqual(self.world.self_actor.inventory, inventory)
        self.assertEqual(results, [("interact", payload, None)])
        # A fresh view was requested promptly after the command result.
        self.assertTrue(self.session.view_in_flight)
        self.assertEqual(len(self.worker.views), 1)

        # A later authoritative view replaces the inventory...
        newer = _inventory_with_hotbar({"item": "flower_cluster", "count": 3})
        self.worker.emit(ViewEvent(WIDTH, HEIGHT, _view_state(revision=11, inventory=newer), None))
        self.assertTrue(self.session.pump())
        self.assertEqual(self.world.inventory, newer)
        # ...while a view without the optional key keeps the last known copy.
        self.worker.emit(ViewEvent(WIDTH, HEIGHT, _view_state(revision=12), None))
        self.session.pump()
        self.assertEqual(self.world.inventory, newer)

    def test_inventory_move_and_read_commands_round_trip(self) -> None:
        read_id = self.session.queue_command({"action": "inventory"})
        self.worker.emit(
            CommandEvent(
                read_id,
                {
                    "ok": True,
                    "actorId": "self",
                    "action": "inventory",
                    "inventory": _empty_inventory(),
                    "revision": 3,
                },
                None,
            )
        )
        self.assertTrue(self.session.pump())
        self.assertEqual(self.world.inventory, _empty_inventory())

        move_id = self.session.queue_command({
            "action": "inventory_move",
            "from": "hotbar",
            "fromIndex": 0,
            "to": "backpack",
            "toIndex": 0,
        })
        self.assertEqual(
            self.worker.commands[-1][1],
            {
                "action": "inventory_move",
                "from": "hotbar",
                "fromIndex": 0,
                "to": "backpack",
                "toIndex": 0,
            },
        )
        moved_inventory = _empty_inventory()
        moved_inventory["backpack"][0] = {"item": "flower_cluster", "count": 2}
        self.worker.emit(
            CommandEvent(
                move_id,
                {
                    "ok": True,
                    "actorId": "self",
                    "action": "inventory_move",
                    "result": {"moved": True},
                    "revision": 4,
                    "inventory": moved_inventory,
                },
                None,
            )
        )
        self.assertTrue(self.session.pump())
        self.assertEqual(self.world.inventory, moved_inventory)

    def test_command_errors_are_reported_and_do_not_break_the_session(self) -> None:
        results: list[tuple] = []
        self.session.on_command_result = lambda action, payload, error: results.append(
            (action, payload, error)
        )
        request_id = self.session.queue_command({"action": "interact"})
        self.worker.emit(CommandEvent(request_id, None, OSError("boom")))
        self.assertTrue(self.session.pump())
        self.assertEqual(self.session.pending_commands, 0)
        self.assertEqual(results[-1][0], "interact")
        self.assertIsInstance(results[-1][2], OSError)
        self.assertEqual(self.world.inventory, _empty_inventory())

        # A malformed inventory in a command response is reported, not raised.
        bad_id = self.session.queue_command({"action": "interact"})
        self.worker.emit(
            CommandEvent(
                bad_id,
                {"ok": True, "action": "interact", "inventory": "not-an-inventory"},
                None,
            )
        )
        self.assertTrue(self.session.pump())
        self.assertIsInstance(results[-1][2], RemoteWorldError)
        self.assertEqual(self.world.inventory, _empty_inventory())

        # The session keeps accepting new commands afterwards.
        next_id = self.session.queue_command({"action": "inventory"})
        self.worker.emit(
            CommandEvent(
                next_id,
                {"ok": True, "action": "inventory", "inventory": _empty_inventory()},
                None,
            )
        )
        self.session.pump()
        self.assertEqual(self.session.pending_commands, 0)

    def test_generic_commands_do_not_disturb_move_predictions(self) -> None:
        self.assertTrue(self.session.try_step(1, 0).accepted)
        self.assertTrue(self.session.try_step(1, 0).accepted)
        full = self.session.try_step(1, 0)
        self.assertFalse(full.accepted)
        self.assertEqual((self.world.x, self.world.y), (2, 0))

        command_id = self.session.queue_command({"action": "interact"})
        self.assertEqual(len(self.worker.moves), 2)
        self.assertEqual(worker_action(self.worker, command_id), "interact")

        first_move_id = self.worker.moves[0][0]
        self.worker.emit(MoveEvent(first_move_id, _move_payload(x=1, steps=1), None))
        self.session.pump()
        # Acknowledging a move leaves remaining predictions and pending commands.
        self.assertEqual(self.session.pending_count, 1)
        self.assertEqual(self.session.pending_commands, 1)
        self.assertEqual((self.world.x, self.world.y), (2, 0))

        inventory = _inventory_with_hotbar({"item": "flower_cluster", "count": 1})
        self.worker.emit(
            CommandEvent(
                command_id,
                {
                    "ok": True,
                    "action": "interact",
                    "result": {"collected": None},
                    "inventory": inventory,
                    "revision": 9,
                },
                None,
            )
        )
        self.session.pump()
        self.assertEqual(self.world.inventory, inventory)
        self.assertEqual(self.session.pending_count, 1)
        self.assertEqual((self.world.x, self.world.y), (2, 0))
        self.assertEqual(self.session.pending_commands, 0)

    def test_queue_command_validates_worker_support_and_action(self) -> None:
        with self.assertRaises(ValueError):
            self.session.queue_command({"action": ""})
        with self.assertRaises(ValueError):
            self.session.queue_command("interact")  # type: ignore[arg-type]

        worker = FakeWorker(support_commands=False)
        session = ClientSession(self.world, worker)
        with self.assertRaises(RuntimeError):
            session.queue_command({"action": "inventory"})

    def test_remote_world_merges_inventory_from_views(self) -> None:
        inventory = _inventory_with_hotbar({"item": "raspberry", "count": 4})
        self.world._apply_state(_view_state(inventory=inventory))
        self.assertEqual(self.world.inventory, inventory)
        self.assertEqual(self.world.self_actor.inventory, inventory)

        # Missing key keeps the last known inventory; malformed payload raises.
        self.world._apply_state(_view_state())
        self.assertEqual(self.world.inventory, inventory)
        with self.assertRaises(RemoteWorldError):
            self.world._apply_state(_view_state(inventory={"hotbar": [], "backpack": []}))
        with self.assertRaises(RemoteWorldError):
            self.world.apply_inventory("not-an-inventory")
        self.assertEqual(self.world.inventory, inventory)


def worker_action(worker: FakeWorker, request_id: int) -> str | None:
    for recorded_id, command in worker.commands:
        if recorded_id == request_id:
            return command.get("action")
    return None


class RealWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("performance", self.save_path)
        self.actor = self.world.actors[0]
        self.world.set_tile_code(self.actor.x, self.actor.y, 2)
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.connection = RemoteConnection(self.remote.connection_info())
        self.worker = RemoteWorker(self.connection)
        self.worker.start()
        self.addCleanup(self.worker.stop)

    def _wait_for_events(self, count: int, timeout: float = 8.0) -> list:
        events: list = []
        deadline = time.monotonic() + timeout
        while len(events) < count and time.monotonic() < deadline:
            events.extend(self.worker.poll())
            if len(events) < count:
                time.sleep(0.01)
        return events

    def test_worker_runs_generic_commands_in_order_with_views(self) -> None:
        self.worker.queue_command(11, {"action": "inventory"})
        self.worker.queue_command(12, {"action": "interact"})
        self.worker.queue_view(33, 20)
        events = self._wait_for_events(3)
        self.assertEqual(len(events), 3)
        self.assertIsInstance(events[0], CommandEvent)
        self.assertIsInstance(events[1], CommandEvent)
        self.assertIsInstance(events[2], ViewEvent)
        self.assertEqual([events[0].request_id, events[1].request_id], [11, 12])
        self.assertIsNone(events[0].error)
        self.assertEqual(events[0].payload["inventory"], _empty_inventory())
        self.assertIsNone(events[1].error)
        self.assertEqual(events[1].payload["action"], "interact")
        self.assertEqual(events[1].payload["result"]["collected"]["item"], "flower_cluster")
        self.assertEqual(
            events[1].payload["inventory"]["hotbar"][0],
            {"item": "flower_cluster", "count": 1},
        )
        # The view queued after the commands sees the harvest.
        self.assertEqual(
            events[2].state["inventory"]["hotbar"][0],
            {"item": "flower_cluster", "count": 1},
        )
        self.assertEqual(self.world.tile_code(self.actor.x, self.actor.y), 1)
        self.assertEqual(
            self.world.inventory_snapshot(self.actor.actor_id)["hotbar"][0],
            {"item": "flower_cluster", "count": 1},
        )
        view = events[2].state["view"]
        self.assertEqual(
            view["tiles"][self.actor.y - view["y0"]][self.actor.x - view["x0"]],
            1,
        )

    def test_recording_inventory_command_via_remote_world(self) -> None:
        response = self.remote.command({"action": "inventory"})
        self.assertEqual(response["inventory"], _empty_inventory())
        # RemoteWorld.command caches the inventory from the command response.
        self.assertEqual(self.remote.inventory, _empty_inventory())


class _GatedCommandConnection:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[dict] = []

    def view(self, cols: int, rows: int) -> dict:
        return _view_state()

    def move(self, request_id: int, dx: int, dy: int, steps: int) -> dict:
        return _move_payload()

    def command(self, command: dict) -> dict:
        self.calls.append(dict(command))
        self.started.set()
        if not self.release.wait(5.0):
            raise TimeoutError("test command gate timed out")
        return {
            "ok": True,
            "actorId": "self",
            "action": command.get("action"),
            "inventory": _empty_inventory(),
        }


class GatedWorkerTests(unittest.TestCase):
    def test_queueing_a_slow_command_does_not_block_the_caller(self) -> None:
        connection = _GatedCommandConnection()
        worker = RemoteWorker(connection)
        worker.start()
        try:
            started = time.monotonic()
            worker.queue_command(1, {"action": "interact"})
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.2)
            self.assertTrue(connection.started.wait(2.0))
            self.assertEqual(worker.poll(), [])
            connection.release.set()
            events: list = []
            deadline = time.monotonic() + 5.0
            while not events and time.monotonic() < deadline:
                events.extend(worker.poll())
                if not events:
                    time.sleep(0.005)
        finally:
            worker.stop()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], CommandEvent)
        self.assertEqual(events[0].request_id, 1)
        self.assertEqual(events[0].payload["action"], "interact")
        self.assertEqual(connection.calls, [{"action": "interact"}])


if __name__ == "__main__":
    unittest.main()
