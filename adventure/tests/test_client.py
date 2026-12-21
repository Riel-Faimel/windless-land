import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adventure.api import API_VERSION, GameApiServer
from adventure.client import (
    MAP_VIEW_MAX_HEIGHT,
    MAP_VIEW_MAX_WIDTH,
    RemoteWorld,
    RemoteWorldError,
    read_session,
    request_server_shutdown,
)
from adventure.processes import GameSessionError, LocalGameSession
from adventure.world import World


class RemoteWorldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("performance", self.save_path, name="客户端测试世界")
        self.ai = self.world.add_actor("ai", "RemoteAI").actor
        self.world.apply_command(self.ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        self.world.apply_command(self.ai.actor_id, {"action": "say", "text": "我在这里。", "duration": 5})
        self.shutdown_calls: list[str] = []
        self.server = GameApiServer(
            self.world,
            self.session_file,
            shutdown_callback=lambda: self.shutdown_calls.append("shutdown"),
        )
        self.server.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def test_client_claims_an_actor_and_reads_all_actors(self) -> None:
        session = read_session(self.session_file)
        self.assertEqual(session.world_name, "客户端测试世界")
        self.assertEqual(session.seed, "performance")
        self.assertEqual(session.world_id, self.world.world_id)
        self.assertEqual(session.generator, self.world.generator_id)
        self.assertEqual(session.port, self.server.port)

        remote = RemoteWorld(self.session_file)
        self.assertEqual(remote.name, "客户端测试世界")
        self.assertEqual(remote.generator, self.world.generator_id)
        with self.assertRaises(RemoteWorldError):
            remote.refresh_view(20, 10)
        claim = remote.join_as_human()
        self.assertFalse(claim["created"])
        initial = self.world.actors[0].actor_id
        self.assertEqual(remote.actor_id, initial)
        remote.refresh_view(20, 10)
        self.assertEqual(remote.world_id, self.world.world_id)
        self.assertEqual((remote.x, remote.y), (0, 0))
        self.assertEqual(remote.actor_count, 2)
        ai_state = next(actor for actor in remote.actors if actor.actor_id == self.ai.actor_id)
        self.assertEqual((ai_state.name, ai_state.kind), ("RemoteAI", "ai"))
        self.assertEqual((ai_state.x, ai_state.y), (1, 1))
        self.assertEqual(remote.speech_for(self.ai.actor_id), "我在这里。")
        self.assertEqual(remote.tile_code(0, 0), self.world.tile_code(0, 0))
        # RemoteWorld only exposes terrain already in its last view; outside it
        # keeps the historical grass fallback used by the renderer.
        self.assertEqual(remote.tile_code(1000, 1000), 0)

        response = remote.command({"action": "move", "dx": 0, "dy": 1})
        remote.refresh_view(20, 10)
        self.assertEqual(response["result"]["moved"], 1)
        self.assertIsNone(response["result"]["blockedBy"])
        self.assertEqual((self.world.require_actor(initial).x, self.world.require_actor(initial).y), (0, 1))
        self.assertEqual((remote.x, remote.y), (0, 1))

        self.world.apply_command(self.ai.actor_id, {"action": "move", "dx": 1, "dy": 0})
        self.world.apply_command(self.ai.actor_id, {"action": "say", "text": "更新了。", "duration": 5})
        remote.refresh_view(20, 10)
        self.assertEqual(next(a for a in remote.actors if a.actor_id == self.ai.actor_id).x, 2)
        self.assertEqual(remote.speech_for(self.ai.actor_id), "更新了。")
        self.assertGreater(remote.revision, 0)

    def test_fetch_map_is_fresh_at_server_maximum_and_read_only(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(21, 11)
        before = {
            "view": copy.deepcopy(remote._view),
            "state": (
                remote.x,
                remote.y,
                remote.steps,
                remote.revision,
                remote.actor_count,
                remote.entity_count,
                remote.creature_count,
                remote.chunk_count,
            ),
            "actors": [
                (a.actor_id, a.kind, a.name, a.x, a.y, a.steps)
                for a in remote.actors
            ],
            "entities": [
                (e.entity_id, e.kind, e.x, e.y, e.variant, e.mature)
                for e in remote.entities
            ],
            "creatures": [
                (c.creature_id, c.kind, c.x, c.y, c.variant, c.facing)
                for c in remote.creatures
            ],
            "inventory": copy.deepcopy(remote.inventory),
        }
        state = remote.fetch_map()
        view = state["view"]
        self.assertEqual(
            (view["width"], view["height"]),
            (MAP_VIEW_MAX_WIDTH, MAP_VIEW_MAX_HEIGHT),
        )
        self.assertEqual((view["width"], view["height"]), (161, 101))
        self.assertEqual(len(view["tiles"]), 101)
        self.assertTrue(all(len(row) == 161 for row in view["tiles"]))
        self.assertEqual(view["x0"], remote.x - 161 // 2)
        self.assertEqual(view["y0"], remote.y - 101 // 2)
        self.assertGreater(view["width"] * view["height"], 21 * 11)

        # The read-only fetch must not replace the normal 25x15 cached view,
        # actor/entity/creature snapshots, inventory, revision or predictions.
        self.assertEqual(remote._view, before["view"])
        self.assertEqual(
            (
                remote.x,
                remote.y,
                remote.steps,
                remote.revision,
                remote.actor_count,
                remote.entity_count,
                remote.creature_count,
                remote.chunk_count,
            ),
            before["state"],
        )
        self.assertEqual(
            [
                (a.actor_id, a.kind, a.name, a.x, a.y, a.steps)
                for a in remote.actors
            ],
            before["actors"],
        )
        self.assertEqual(
            [
                (e.entity_id, e.kind, e.x, e.y, e.variant, e.mature)
                for e in remote.entities
            ],
            before["entities"],
        )
        self.assertEqual(
            [
                (c.creature_id, c.kind, c.x, c.y, c.variant, c.facing)
                for c in remote.creatures
            ],
            before["creatures"],
        )
        self.assertEqual(remote.inventory, before["inventory"])

        # The map request is fresh: a server-side change made after the last
        # main view is visible in the next map snapshot while the main cache
        # stays exactly as before.
        self.world.apply_command(self.ai.actor_id, {"action": "move", "dx": 1, "dy": 0})
        fresh = remote.fetch_map()
        fresh_ai = next(a for a in fresh["actors"] if a["actorId"] == self.ai.actor_id)
        self.assertEqual((fresh_ai["x"], fresh_ai["y"]), (2, 1))
        cached_ai = next(a for a in remote.actors if a.actor_id == self.ai.actor_id)
        self.assertEqual((cached_ai.x, cached_ai.y), (1, 1))
        self.assertEqual(remote._view, before["view"])

        for width, height in ((0, 101), (162, 101), (161, 102), (161, 0)):
            with self.subTest(width=width, height=height):
                with self.assertRaises(ValueError):
                    remote.fetch_map(width, height)

    def test_multiple_clients_get_distinct_actors_and_reuse_unclaimed(self) -> None:
        first = RemoteWorld(self.session_file)
        first.join_as_human()
        first.refresh_view(20, 10)
        second = RemoteWorld(self.session_file)
        claim = second.join_as_human(name="Alice")
        self.assertTrue(claim["created"])
        self.assertNotEqual(second.actor_id, first.actor_id)
        first.refresh_view(20, 10)
        second.refresh_view(20, 10)
        self.assertEqual(first.actor_count, 3)
        self.assertEqual(second.actor_count, 3)
        names = {actor.actor_id: actor.name for actor in second.actors}
        self.assertEqual(names[second.actor_id], "Alice")

        second.release_controller()
        third = RemoteWorld(self.session_file)
        claim = third.join_as_human()
        self.assertFalse(claim["created"])
        self.assertEqual(third.actor_id, second.actor_id)

    def test_move_is_blocked_by_another_actor_and_reports_it(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(20, 10)
        # Another human spawns beside the initial actor and claims its own actor.
        other = RemoteWorld(self.session_file)
        other.join_as_human(name="Blocker")
        other.refresh_view(20, 10)
        remote.refresh_view(20, 10)
        target = other.self_actor
        self.assertEqual(abs(target.x - remote.x) + abs(target.y - remote.y), 1)
        response = remote.command({
            "action": "move",
            "dx": target.x - remote.x,
            "dy": target.y - remote.y,
        })
        result = response["result"]
        self.assertEqual(result["moved"], 0)
        self.assertEqual(result["blockedBy"]["kind"], "actor")
        self.assertEqual(result["blockedBy"]["actorId"], other.actor_id)
        self.assertEqual(result["blockedBy"]["name"], "Blocker")

    def test_shutdown_request_uses_the_session_token(self) -> None:
        self.assertTrue(request_server_shutdown(self.session_file))
        deadline = time.monotonic() + 2.0
        while not self.shutdown_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.shutdown_calls, ["shutdown"])
        self.assertFalse(request_server_shutdown(Path(self.temp.name) / "missing.json"))

    def test_missing_or_incompatible_session_files_are_reported(self) -> None:
        missing = Path(self.temp.name) / "missing.json"
        with self.assertRaises(RemoteWorldError):
            read_session(missing)
        with self.assertRaises(RemoteWorldError):
            RemoteWorld(missing)

        wrong_app = Path(self.temp.name) / "wrong-app.json"
        wrong_app.write_text(json.dumps({"app": "other", "apiVersion": API_VERSION}), encoding="utf-8")
        with self.assertRaises(RemoteWorldError):
            read_session(wrong_app)

        wrong_version = Path(self.temp.name) / "wrong-version.json"
        wrong_version.write_text(
            json.dumps({"app": "yam-adventure", "apiVersion": 99}),
            encoding="utf-8",
        )
        with self.assertRaises(RemoteWorldError):
            read_session(wrong_version)

        missing_generator = Path(self.temp.name) / "missing-generator.json"
        missing_generator.write_text(json.dumps({
            "app": "yam-adventure",
            "apiVersion": API_VERSION,
            "host": "127.0.0.1",
            "port": 1,
            "token": "token",
            "savePath": str(self.save_path),
            "worldId": "world",
            "worldName": "World",
            "seed": "seed",
        }), encoding="utf-8")
        with self.assertRaises(RemoteWorldError):
            read_session(missing_generator)

    def test_child_commands_switch_to_modes_when_running_as_a_frozen_exe(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            session = LocalGameSession(
                Path(temp) / "world.json",
                session_file=Path(temp) / "session.json",
                root=Path(temp),
                log_dir=Path(temp) / "logs",
                python="python-sentinel",
            )
            source_server = session._mode_command("server", "--save", "world.json")
            self.assertEqual(
                source_server,
                ["python-sentinel", "-m", "adventure.server", "--save", "world.json"],
            )
            with mock.patch.object(sys, "frozen", True, create=True):
                frozen_server = session._mode_command("server", "--save", "world.json")
                frozen_client = session._mode_command("client", "--session", "session.json")
            self.assertEqual(frozen_server, [sys.executable, "server", "--save", "world.json"])
            self.assertEqual(frozen_client, [sys.executable, "client", "--session", "session.json"])

    @unittest.skipUnless(os.name == "nt", "taskkill is Windows-specific")
    def test_frozen_child_termination_kills_the_process_tree(self) -> None:
        process = mock.Mock()
        process.pid = 4321
        process.wait.return_value = 0
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch(
            "adventure.processes.subprocess.run"
        ) as run:
            LocalGameSession._terminate_process(process, 0.1)
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["taskkill", "/PID"])
        self.assertEqual(command[2], "4321")
        self.assertIn("/T", command)
        self.assertIn("/F", command)
        process.wait.assert_called_once()

    def test_manager_refuses_to_start_while_a_server_is_already_running(self) -> None:
        session = LocalGameSession(
            self.save_path,
            session_file=self.session_file,
            root=Path.cwd(),
            log_dir=Path(self.temp.name) / "logs",
        )
        with self.assertRaises(GameSessionError):
            session.start()
        self.assertFalse(session.active)
        self.assertEqual(read_session(self.session_file).port, self.server.port)


if __name__ == "__main__":
    unittest.main()
