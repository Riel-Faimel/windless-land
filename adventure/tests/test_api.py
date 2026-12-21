import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from adventure.api import GameApiServer
from adventure.world import World


class GameApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "adventure.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("api-test", self.save_path)
        self.server: GameApiServer | None = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self._stop_server)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def _call(self, base: str, token: str, method: str, path: str, body=None, headers=None):
        headers = {"Accept": "application/json", **(headers or {})}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            payload = json.loads(error.read().decode("utf-8"))
            return error.code, payload
        except urllib.error.URLError as error:
            self.fail(f"API request failed: {error}")

    def request(self, method: str, path: str, body=None, token: str | None = None, headers=None):
        if token is None:
            token = self.server.token if self.server is not None else ""
        return self._call(self.base, token, method, path, body, headers=headers)

    def test_session_file_and_auth(self) -> None:
        payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["app"], "yam-adventure")
        self.assertEqual(payload["apiVersion"], 2)
        self.assertEqual(payload["clientApiVersion"], 1)
        self.assertIn("observe.compact", payload["capabilities"])
        self.assertIn("observe.long-poll", payload["capabilities"])
        self.assertIn("client.view", payload["capabilities"])
        self.assertIn("client.move", payload["capabilities"])
        self.assertIn("control.shutdown", payload["capabilities"])
        self.assertIn("world.identity", payload["capabilities"])
        self.assertEqual(payload["port"], self.server.port)
        self.assertEqual(payload["token"], self.server.token)
        self.assertEqual(payload["seed"], "api-test")
        self.assertEqual(payload["name"], "api-test")
        self.assertEqual(payload["worldId"], self.world.world_id)
        self.assertEqual(payload["savePath"], str(self.save_path))

        status, result = self.request("GET", "/api/state", token="")
        self.assertEqual(status, 401)
        self.assertEqual(result["error"]["code"], "UNAUTHORIZED")

        status, result = self.request("GET", "/api/state", token="wrong-token")
        self.assertEqual(status, 401)
        self.assertFalse(result["ok"])

        status, result = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertIsNone(result["state"]["companion"])
        self.assertEqual(result["state"]["human"]["x"], 0)
        self.assertEqual(result["state"]["view"]["width"], 21)

    def test_join_move_and_say(self) -> None:
        status, result = self.request("POST", "/api/move", {"dx": 0, "dy": 1})
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "GAME_ERROR")

        status, joined = self.request("POST", "/api/join", {"name": "TestAI"})
        self.assertEqual(status, 200)
        self.assertTrue(joined["created"])
        self.assertEqual(joined["companion"]["name"], "TestAI")
        self.assertEqual((joined["companion"]["x"], joined["companion"]["y"]), (1, 0))
        self.assertEqual(joined["state"]["companion"]["name"], "TestAI")

        status, again = self.request("POST", "/api/join", {})
        self.assertEqual(status, 200)
        self.assertFalse(again["created"])
        self.assertEqual(again["companion"]["name"], "TestAI")
        self.assertEqual((again["companion"]["x"], again["companion"]["y"]), (1, 0))

        status, renamed = self.request("POST", "/api/join", {"name": "Renamed"})
        self.assertEqual(status, 200)
        self.assertFalse(renamed["created"])
        self.assertEqual(renamed["companion"]["name"], "Renamed")

        status, moved = self.request("POST", "/api/move", {"dx": 0, "dy": 1, "steps": 2})
        self.assertEqual(status, 200)
        self.assertEqual(moved["result"], {"moved": 2, "blocked": None})
        self.assertEqual((moved["state"]["companion"]["x"], moved["state"]["companion"]["y"]), (1, 2))
        self.assertEqual(moved["state"]["humanOffset"], {"dx": -1, "dy": -2})

        status, spoke = self.request("POST", "/api/say", {"text": "hello"})
        self.assertEqual(status, 200)
        self.assertTrue(spoke["ok"])
        self.assertEqual(self.world.active_companion_speech(), "hello")

    def test_observe_is_compact_and_long_poll_wakes_on_change(self) -> None:
        status, joined = self.request("POST", "/api/join", {"name": "Watcher"})
        self.assertEqual(status, 200)
        self.assertTrue(joined["created"])

        status, result = self.request("GET", "/api/observe")
        self.assertEqual(status, 200)
        observation = result["observation"]
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertNotIn("view", observation)
        self.assertEqual(observation["radius"], 2)
        self.assertEqual(observation["worldId"], self.world.world_id)
        self.assertEqual(observation["worldName"], "api-test")
        self.assertEqual(observation["companion"]["name"], "Watcher")
        self.assertEqual(observation["area"]["width"], 5)
        self.assertEqual(len(observation["area"]["tiles"]), 5)
        self.assertEqual(observation["area"]["x0"], observation["companion"]["x"] - 2)
        revision = observation["revision"]

        result_box = []
        waiter = threading.Thread(
            target=lambda: result_box.append(
                self.request("GET", f"/api/observe?since={revision}&waitMs=2000")
            )
        )
        waiter.start()
        time.sleep(0.05)
        self.assertTrue(self.world.move_player(0, 1))
        waiter.join(timeout=3)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(len(result_box), 1)
        status, changed = result_box[0]
        self.assertEqual(status, 200)
        self.assertTrue(changed["changed"])
        self.assertGreater(changed["observation"]["revision"], revision)

        status, unchanged = self.request(
            "GET",
            f"/api/observe?since={changed['observation']['revision']}&waitMs=50",
        )
        self.assertEqual(status, 200)
        self.assertFalse(unchanged["changed"])
        self.assertEqual(unchanged["observation"]["revision"], changed["observation"]["revision"])

    def test_client_state_and_move_use_the_human_view(self) -> None:
        status, result = self.request("GET", "/api/client/state?width=31&height=17")
        self.assertEqual(status, 200)
        state = result["state"]
        self.assertEqual(state["name"], "api-test")
        self.assertEqual(state["worldName"], "api-test")
        self.assertEqual(state["worldId"], self.world.world_id)
        self.assertEqual((state["view"]["width"], state["view"]["height"]), (31, 17))
        self.assertEqual((state["view"]["x0"], state["view"]["y0"]), (-15, -8))
        self.assertEqual((state["human"]["x"], state["human"]["y"]), (0, 0))
        self.assertIsNone(state["speech"])
        self.assertIn("lastViewGenerated", state)

        status, moved = self.request(
            "POST",
            "/api/client/move",
            {"dx": 0, "dy": 1, "width": 31, "height": 17},
        )
        self.assertEqual(status, 200)
        self.assertEqual(moved["moved"], 1)
        self.assertIsNone(moved["blocked"])
        self.assertEqual((moved["state"]["human"]["x"], moved["state"]["human"]["y"]), (0, 1))
        self.assertEqual((self.world.x, self.world.y, self.world.steps), (0, 1, 1))

        self.request("POST", "/api/join", {"name": "BlockingClientAI"})
        companion = self.world.companion
        self.assertIsNotNone(companion)
        # The companion spawns beside the human; moving into it reports the
        # precise block reason to the UI.
        direction = (companion.x - self.world.x, companion.y - self.world.y)
        status, blocked = self.request(
            "POST",
            "/api/client/move",
            {"dx": direction[0], "dy": direction[1], "width": 31, "height": 17},
        )
        self.assertEqual(status, 200)
        self.assertEqual(blocked["moved"], 0)
        self.assertEqual(blocked["blocked"], "companion")

        for query in ("width=0&height=17", "width=162&height=17", "height=102", "width=no"):
            with self.subTest(query=query):
                status, result = self.request("GET", f"/api/client/state?{query}")
                self.assertEqual(status, 400)
        status, result = self.request("POST", "/api/client/move", {"dx": 0, "dy": 1, "width": 0})
        self.assertEqual(status, 400)
        status, result = self.request("POST", "/api/client/move", {"dx": 2, "dy": 0})
        self.assertEqual(status, 400)

    def test_requests_bound_to_another_world_are_rejected(self) -> None:
        status, joined = self.request("POST", "/api/join", {"name": "GuardAI"})
        self.assertEqual(status, 200)
        status, result = self.request(
            "GET",
            "/api/state",
            headers={"X-Adventure-World": self.world.world_id},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["state"]["worldId"], self.world.world_id)

        status, result = self.request(
            "GET",
            "/api/state",
            headers={"X-Adventure-World": "some-other-world"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "WORLD_MISMATCH")
        self.assertEqual(result["error"]["currentWorldId"], self.world.world_id)
        self.assertEqual(result["error"]["currentWorldName"], "api-test")
        self.assertIn("adventure_join", result["error"]["message"])

        status, result = self.request(
            "GET",
            "/api/observe?radius=1",
            headers={"X-Adventure-World": "some-other-world"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "WORLD_MISMATCH")

        status, result = self.request(
            "POST",
            "/api/move",
            {"dx": 1, "dy": 0},
            headers={"X-Adventure-World": "some-other-world"},
        )
        self.assertEqual(status, 409)
        companion = self.world.companion
        self.assertEqual((companion.x, companion.y), (1, 0))

        status, result = self.request(
            "POST",
            "/api/move",
            {"dx": 0, "dy": 1},
            headers={"X-Adventure-World": self.world.world_id},
        )
        self.assertEqual(status, 200)
        companion = self.world.companion
        self.assertEqual((companion.x, companion.y), (1, 1))
        self.assertEqual(result["state"]["worldId"], self.world.world_id)

    def test_shutdown_route_is_only_enabled_by_the_host(self) -> None:
        status, result = self.request("POST", "/api/shutdown", {})
        self.assertEqual(status, 404)
        self.assertFalse(result["ok"])

        calls = []
        callback_file = Path(self.temp.name) / "callback-session.json"
        callback_server = GameApiServer(
            self.world,
            callback_file,
            shutdown_callback=lambda: calls.append("shutdown"),
        )
        callback_server.start()
        self.addCleanup(callback_server.stop)
        status, result = self._call(
            f"http://127.0.0.1:{callback_server.port}",
            callback_server.token,
            "POST",
            "/api/shutdown",
            {},
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["shuttingDown"])
        deadline = time.monotonic() + 2.0
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(calls, ["shutdown"])

    def test_validation_and_unknown_routes(self) -> None:
        status, result = self.request("POST", "/api/join", {"name": "x" * 25})
        self.assertEqual(status, 400)
        self.assertEqual(result["error"]["code"], "INVALID_REQUEST")

        status, result = self.request("POST", "/api/join")
        self.assertEqual(status, 200)
        self.assertTrue(result["created"])
        self.assertEqual(result["companion"]["name"], "DeepSeek")

        status, result = self.request("POST", "/api/move", {"dx": 2, "dy": 0})
        self.assertEqual(status, 400)

        status, result = self.request("POST", "/api/move", {"dx": 0, "dy": 0})
        self.assertEqual(status, 400)

        status, result = self.request("POST", "/api/move", {"dx": 0, "dy": 1, "steps": 0})
        self.assertEqual(status, 400)

        status, result = self.request("POST", "/api/say", {"text": ""})
        self.assertEqual(status, 400)

        status, result = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        status, result = self.request("POST", "/api/nope", {})
        self.assertEqual(status, 404)

        status, result = self.request("POST", "/api/say", {"text": "y" * 161})
        self.assertEqual(status, 400)

        status, result = self.request("GET", "/api/observe?radius=0")
        self.assertEqual(status, 400)
        self.assertEqual(result["error"]["code"], "INVALID_QUERY")
        status, result = self.request("GET", "/api/observe?waitMs=10001")
        self.assertEqual(status, 400)
        status, result = self.request("GET", "/api/observe?since=not-an-int")
        self.assertEqual(status, 400)

    def test_api_tracks_world_provider_after_world_replacement(self) -> None:
        first = World.create("first-world", Path(self.temp.name) / "provider-first.json")
        second = World.create("second-world", Path(self.temp.name) / "provider-second.json")
        current = [first]
        provider = GameApiServer(lambda: current[0], Path(self.temp.name) / "provider-session.json")
        provider.start()
        self.addCleanup(provider.stop)
        base = f"http://127.0.0.1:{provider.port}"
        token = provider.token

        status, joined = self._call(base, token, "POST", "/api/join", {"name": "FirstAI"})
        self.assertEqual(status, 200)
        self.assertEqual(first.companion.name, "FirstAI")

        current[0] = second
        status, state = self._call(base, token, "GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["state"]["seed"], "second-world")
        self.assertIsNone(state["state"]["companion"])

        status, joined = self._call(base, token, "POST", "/api/join", {"name": "SecondAI"})
        self.assertEqual(status, 200)
        self.assertEqual(joined["state"]["seed"], "second-world")
        self.assertEqual(second.companion.name, "SecondAI")
        self.assertEqual(first.companion.name, "FirstAI")

    def test_stop_removes_owned_session_file(self) -> None:
        self.assertTrue(self.session_file.exists())
        self.server.stop()
        self.server = None
        self.assertFalse(self.session_file.exists())


if __name__ == "__main__":
    unittest.main()
