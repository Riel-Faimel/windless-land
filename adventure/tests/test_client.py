import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adventure.api import GameApiServer
from adventure.client import (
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
        self.world = World.create("client-seed", self.save_path, name="客户端测试世界")
        self.world.join_companion("RemoteAI")
        self.world.move_companion(0, 1)
        self.world.set_companion_speech("我在这里。", duration=5)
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

    def test_client_reads_state_moves_the_human_and_sees_ai_changes(self) -> None:
        session = read_session(self.session_file)
        self.assertEqual(session.name, "客户端测试世界")
        self.assertEqual(session.seed, "client-seed")
        self.assertEqual(session.world_id, self.world.world_id)
        self.assertEqual(session.port, self.server.port)

        remote = RemoteWorld(self.session_file)
        self.assertEqual(remote.name, "客户端测试世界")
        remote.sync_view(20, 10)
        self.assertEqual(remote.name, "客户端测试世界")
        self.assertEqual(remote.world_id, self.world.world_id)
        self.assertEqual(remote.seed, "client-seed")
        self.assertEqual((remote.x, remote.y), (0, 0))
        self.assertEqual(remote.companion.name, "RemoteAI")
        self.assertEqual((remote.companion.x, remote.companion.y), (1, 1))
        self.assertEqual(remote.active_companion_speech(), "我在这里。")
        self.assertTrue(remote.tile_code(0, 0) in range(4))
        # The request carries a two-cell margin; far outside cells fall back to
        # 0 until the next viewport fetch.
        self.assertEqual(remote.tile_code(1000, 1000), 0)

        self.assertTrue(remote.move_player(0, 1, view=(20, 10)))
        self.assertEqual((self.world.x, self.world.y), (0, 1))
        self.assertEqual((remote.x, remote.y), (0, 1))

        self.world.set_companion_speech("更新了。", duration=5)
        self.world.move_companion(1, 0)
        remote.sync_view(20, 10)
        self.assertEqual((remote.companion.x, remote.companion.y), (2, 1))
        self.assertEqual(remote.active_companion_speech(), "更新了。")
        self.assertGreater(remote.revision, 0)

    def test_shutdown_request_uses_the_session_token(self) -> None:
        self.assertTrue(request_server_shutdown(self.session_file))
        # The HTTP acknowledgement is written just before the handler wakes
        # the server's main thread, so wait for the callback to run.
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
        wrong_app.write_text(json.dumps({"app": "other", "apiVersion": 2}), encoding="utf-8")
        with self.assertRaises(RemoteWorldError):
            read_session(wrong_app)

        wrong_version = Path(self.temp.name) / "wrong-version.json"
        wrong_version.write_text(
            json.dumps({"app": "yam-adventure", "apiVersion": 99, "clientApiVersion": 1}),
            encoding="utf-8",
        )
        with self.assertRaises(RemoteWorldError):
            read_session(wrong_version)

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
        run.assert_called_once()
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
        # The existing server and its discovery file were left untouched.
        self.assertEqual(read_session(self.session_file).port, self.server.port)


if __name__ == "__main__":
    unittest.main()
