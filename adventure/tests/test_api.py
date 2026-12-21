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
        self.host = self.server.token
        self.actor_id = self.world.actors[0].actor_id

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

    def request(self, method: str, path: str, body=None, token: str | None = None, headers=None):
        if token is None:
            token = self.host
        return self._call(self.base, token, method, path, body, headers=headers)

    def claim(self, data, token=None):
        return self.request("POST", "/api/controllers", data, token=token)

    def test_session_file_auth_and_a_controller_claim(self) -> None:
        payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["app"], "yam-adventure")
        self.assertEqual(payload["apiVersion"], 3)
        self.assertIn("actor.commands", payload["capabilities"])
        self.assertIn("controllers", payload["capabilities"])
        self.assertIn("control.shutdown", payload["capabilities"])
        self.assertEqual(payload["port"], self.server.port)
        self.assertEqual(payload["token"], self.host)
        self.assertEqual(payload["worldName"], self.world.name)
        self.assertEqual(payload["worldId"], self.world.world_id)
        self.assertEqual(payload["generator"], self.world.generator_id)
        self.assertNotIn("primaryActorId", payload)

        status, result = self.request("GET", "/api/world", token="")
        self.assertEqual(status, 401)
        self.assertEqual(result["error"]["code"], "UNAUTHORIZED")

        status, result = self.request("GET", "/api/world")
        self.assertEqual(status, 200)
        self.assertEqual(result["world"]["worldName"], self.world.name)
        self.assertEqual(result["world"]["generator"], self.world.generator_id)
        self.assertNotIn("primaryActorId", result["world"])
        self.assertEqual(len(result["world"]["actors"]), 1)

        status, joined = self.claim({"kind": "human", "reuse": True})
        self.assertEqual(status, 200)
        self.assertFalse(joined["created"])
        self.assertEqual(joined["actor"]["actorId"], self.actor_id)
        controller = joined["token"]
        self.assertEqual(joined["worldId"], self.world.world_id)
        self.assertEqual(joined["generator"], self.world.generator_id)

        status, view = self.request("GET", f"/api/world/view?center={self.actor_id}", token=controller)
        self.assertEqual(status, 200)
        self.assertEqual(view["state"]["selfActorId"], self.actor_id)
        self.assertEqual(view["state"]["generator"], self.world.generator_id)
        self.assertEqual(len(view["state"]["actors"]), 1)

        status, result = self.request("POST", f"/api/actors/{self.actor_id}/commands", {
            "action": "move", "dx": 1, "dy": 0,
        })
        self.assertEqual(status, 403)
        status, result = self.request("POST", "/api/shutdown", {}, token=controller)
        self.assertEqual(status, 403)
        status, result = self.claim({"kind": "ai"}, token=controller)
        self.assertEqual(status, 403)

    def test_human_actor_creation_and_controller_reuse(self) -> None:
        status, first = self.claim({"kind": "human", "reuse": True})
        self.assertEqual(status, 200)
        self.assertFalse(first["created"])
        status, second = self.claim({"kind": "human", "reuse": True, "name": "Alice"})
        self.assertEqual(status, 200)
        self.assertTrue(second["created"])
        self.assertNotEqual(second["actor"]["actorId"], first["actor"]["actorId"])
        self.assertEqual(second["actor"]["name"], "Alice")

        status, third = self.claim({"kind": "ai", "name": "DeepSeek"})
        self.assertEqual(status, 200)
        self.assertTrue(third["created"])
        self.assertEqual(third["actor"]["kind"], "ai")
        self.assertEqual(third["actor"]["name"], "DeepSeek")

        # Releasing another human actor makes it available to a new local client.
        status, released = self.request("POST", "/api/controllers/release", {}, token=second["token"])
        self.assertEqual(status, 200)
        status, reused = self.claim({"kind": "human", "reuse": True})
        self.assertEqual(status, 200)
        self.assertFalse(reused["created"])
        self.assertEqual(reused["actor"]["actorId"], second["actor"]["actorId"])
        self.assertEqual(self.world.actor_count, 3)

    def test_force_claim_revokes_the_previous_controller(self) -> None:
        status, first = self.claim({"kind": "ai", "name": "A"})
        self.assertEqual(status, 200)
        old_token = first["token"]
        status, second = self.claim({"kind": "ai", "actorId": first["actor"]["actorId"], "force": True})
        self.assertEqual(status, 200)
        self.assertTrue(second["reclaimed"])
        status, result = self.request(
            "GET",
            f"/api/world/view?center={first['actor']['actorId']}",
            token=old_token,
        )
        self.assertEqual(status, 401)

    def test_actor_commands_are_generic_and_authorized(self) -> None:
        status, human = self.claim({"kind": "human", "reuse": True})
        self.assertEqual(status, 200)
        status, ai = self.claim({"kind": "ai", "name": "TestAI"})
        self.assertEqual(status, 200)
        ai_id = ai["actor"]["actorId"]
        ai_token = ai["token"]

        status, result = self.request(
            "POST",
            f"/api/actors/{ai_id}/commands",
            {"action": "move", "dx": -1, "dy": 0},
            token=ai_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["result"]["moved"], 0)
        self.assertEqual(result["result"]["blockedBy"]["kind"], "actor")
        self.assertEqual(result["result"]["blockedBy"]["actorId"], self.actor_id)
        self.assertEqual(result["result"]["blockedBy"]["name"], "Human")

        status, moved = self.request(
            "POST",
            f"/api/actors/{ai_id}/commands",
            {"action": "move", "dx": 0, "dy": 1, "steps": 2},
            token=ai_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(moved["result"], {"moved": 2, "blockedBy": None, "generated": 0})
        self.assertEqual((moved["actor"]["x"], moved["actor"]["y"]), (1, 2))

        status, said = self.request(
            "POST",
            f"/api/actors/{ai_id}/commands",
            {"action": "say", "text": "hello"},
            token=ai_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(said["text"], "hello")

        status, view = self.request("GET", f"/api/world/view?center={self.actor_id}", token=human["token"])
        self.assertEqual(status, 200)
        self.assertEqual(len(view["state"]["actors"]), 2)
        speech = {actor["actorId"]: actor["speech"] for actor in view["state"]["actors"]}
        self.assertEqual(speech[ai_id], "hello")

    def test_controllers_cannot_read_or_command_other_actors(self) -> None:
        _, human = self.claim({"kind": "human", "reuse": True})
        _, ai = self.claim({"kind": "ai", "name": "TestAI"})
        ai_id = ai["actor"]["actorId"]
        human_token = human["token"]
        for path in (
            f"/api/world/view?center={ai_id}",
            f"/api/world/observe?center={ai_id}",
        ):
            status, result = self.request("GET", path, token=human_token)
            self.assertEqual(status, 403)
        status, result = self.request(
            "POST",
            f"/api/actors/{ai_id}/commands",
            {"action": "move", "dx": 1, "dy": 0},
            token=human_token,
        )
        self.assertEqual(status, 403)
        status, result = self.request("GET", "/api/world/view?center=missing", token=self.host)
        self.assertEqual(status, 404)

    def test_world_guard_rejects_reads_and_mutations(self) -> None:
        _, human = self.claim({"kind": "human", "reuse": True})
        token = human["token"]
        before = (self.world.require_actor(self.actor_id).x, self.world.require_actor(self.actor_id).y)
        header = {"X-Adventure-World": "some-other-world"}
        for method, path, body, caller in (
            ("GET", f"/api/world/view?center={self.actor_id}", None, token),
            ("GET", f"/api/world/observe?center={self.actor_id}", None, token),
            ("POST", f"/api/actors/{self.actor_id}/commands", {"action": "move", "dx": 1, "dy": 0}, token),
            ("POST", "/api/controllers", {"kind": "ai"}, self.host),
        ):
            status, result = self.request(method, path, body, token=caller, headers=header)
            self.assertEqual(status, 409)
            self.assertEqual(result["error"]["code"], "WORLD_MISMATCH")
            self.assertEqual(result["error"]["currentWorldId"], self.world.world_id)
        self.assertEqual((self.world.require_actor(self.actor_id).x, self.world.require_actor(self.actor_id).y), before)
        status, result = self.request(
            "GET",
            f"/api/world/view?center={self.actor_id}",
            token=token,
            headers={"X-Adventure-World": self.world.world_id},
        )
        self.assertEqual(status, 200)

    def test_observe_is_compact_and_long_poll_wakes_on_change(self) -> None:
        _, human = self.claim({"kind": "human", "reuse": True})
        _, ai = self.claim({"kind": "ai", "name": "Watcher"})
        ai_id = ai["actor"]["actorId"]
        status, result = self.request("GET", f"/api/world/observe?center={ai_id}")
        self.assertEqual(status, 200)
        observation = result["observation"]
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertNotIn("view", observation)
        self.assertEqual(observation["radius"], 2)
        self.assertEqual(observation["worldId"], self.world.world_id)
        self.assertEqual(observation["selfActorId"], ai_id)
        self.assertEqual(observation["self"]["name"], "Watcher")
        self.assertEqual(observation["area"]["width"], 5)
        self.assertEqual(len(observation["area"]["tiles"]), 5)
        self.assertEqual(observation["area"]["x0"], ai["actor"]["x"] - 2)
        revision = observation["revision"]

        result_box = []
        waiter = threading.Thread(
            target=lambda: result_box.append(
                self.request("GET", f"/api/world/observe?center={ai_id}&since={revision}&waitMs=2000")
            )
        )
        waiter.start()
        time.sleep(0.05)
        status, moved = self.request(
            "POST",
            f"/api/actors/{self.actor_id}/commands",
            {"action": "move", "dx": 0, "dy": 1},
            token=human["token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(moved["result"]["moved"], 1)
        waiter.join(timeout=3)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(len(result_box), 1)
        status, changed = result_box[0]
        self.assertEqual(status, 200)
        self.assertTrue(changed["changed"])
        self.assertGreater(changed["observation"]["revision"], revision)

        status, unchanged = self.request(
            "GET",
            f"/api/world/observe?center={ai_id}&since={changed['observation']['revision']}&waitMs=50",
        )
        self.assertEqual(status, 200)
        self.assertFalse(unchanged["changed"])

    def test_shutdown_route_is_only_enabled_for_the_host(self) -> None:
        status, result = self.request("POST", "/api/shutdown", {})
        self.assertEqual(status, 404)
        self.assertFalse(result["ok"])
        _, human = self.claim({"kind": "human", "reuse": True})
        status, result = self.request("POST", "/api/shutdown", {}, token=human["token"])
        self.assertEqual(status, 403)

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
        status, result = self.claim({})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "robot"})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "ai", "reuse": "yes"})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "human", "unknown": True})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "human", "rename": True})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "human", "actorId": self.actor_id, "reuse": True})
        self.assertEqual(status, 400)
        status, result = self.claim({"kind": "human", "name": "x" * 25})
        self.assertEqual(status, 400)

        _, human = self.claim({"kind": "human", "reuse": True})
        token = human["token"]
        for body in (
            {"action": "move", "dx": 2, "dy": 0},
            {"action": "move", "dx": 0, "dy": 0},
            {"action": "move", "dx": 0, "dy": 1, "steps": 0},
            {"action": "say", "text": ""},
            {"action": "say", "text": "y" * 161},
        ):
            status, result = self.request(
                "POST", f"/api/actors/{self.actor_id}/commands", body, token=token
            )
            self.assertEqual(status, 400, msg=body)

        status, result = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        status, result = self.request("POST", "/api/nope", {})
        self.assertEqual(status, 404)
        status, result = self.request("GET", f"/api/world/observe?center={self.actor_id}&radius=0")
        self.assertEqual(status, 400)
        status, result = self.request("GET", f"/api/world/observe?center={self.actor_id}&waitMs=10001")
        self.assertEqual(status, 400)
        status, result = self.request("GET", f"/api/world/observe?center={self.actor_id}&since=no")
        self.assertEqual(status, 400)
        status, result = self.request("GET", f"/api/world/view?center={self.actor_id}&width=0")
        self.assertEqual(status, 400)
        status, result = self.request("GET", "/api/world/view")
        self.assertEqual(status, 400)
        status, result = self.request("GET", "/api/world/view?center=missing")
        self.assertEqual(status, 404)

    def test_api_tracks_world_provider_and_rejects_old_controller(self) -> None:
        first = World.create("first-world", Path(self.temp.name) / "provider-first.json")
        second = World.create("second-world", Path(self.temp.name) / "provider-second.json")
        current = [first]
        provider = GameApiServer(lambda: current[0], Path(self.temp.name) / "provider-session.json")
        provider.start()
        self.addCleanup(provider.stop)
        base = f"http://127.0.0.1:{provider.port}"
        host = provider.token

        status, claim = self._call(base, host, "POST", "/api/controllers", {"kind": "ai", "name": "FirstAI"})
        self.assertEqual(status, 200)
        old_actor = claim["actor"]["actorId"]
        old_token = claim["token"]
        self.assertEqual(first.actor_count, 2)

        current[0] = second
        status, view = self._call(base, host, "GET", f"/api/world/view?center={first.actors[0].actor_id}")
        self.assertEqual(status, 404)
        status, old_view = self._call(base, old_token, "GET", f"/api/world/view?center={old_actor}")
        self.assertEqual(status, 404)
        status, world = self._call(base, host, "GET", "/api/world")
        self.assertEqual(world["world"]["seed"], "second-world")
        status, claim = self._call(base, host, "POST", "/api/controllers", {"kind": "ai", "name": "SecondAI"})
        self.assertEqual(status, 200)
        self.assertEqual(claim["actor"]["name"], "SecondAI")
        self.assertEqual(second.actor_count, 2)
        self.assertEqual(first.actor_count, 2)

    def test_stop_removes_owned_session_file(self) -> None:
        self.assertTrue(self.session_file.exists())
        self.server.stop()
        self.server = None
        self.assertFalse(self.session_file.exists())


if __name__ == "__main__":
    unittest.main()
