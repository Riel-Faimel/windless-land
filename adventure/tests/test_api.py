import json
import tempfile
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

    def _call(self, base: str, token: str, method: str, path: str, body=None):
        headers = {"Accept": "application/json"}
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

    def request(self, method: str, path: str, body=None, token: str | None = None):
        if token is None:
            token = self.server.token if self.server is not None else ""
        return self._call(self.base, token, method, path, body)

    def test_session_file_and_auth(self) -> None:
        payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["app"], "yam-adventure")
        self.assertEqual(payload["port"], self.server.port)
        self.assertEqual(payload["token"], self.server.token)
        self.assertEqual(payload["seed"], "api-test")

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
