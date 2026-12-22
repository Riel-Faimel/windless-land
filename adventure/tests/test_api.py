import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from adventure.api import API_VERSION, GameApiServer
from adventure.ecology import ECOLOGY_VERSION
from adventure.tests._wire_http import WireHttpClient
from adventure.world import World


class GameApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._template_temp = tempfile.TemporaryDirectory()
        cls._template_path = Path(cls._template_temp.name) / "api-template.json"
        template_world = World.create("api-test", cls._template_path)
        # Pre-generate the nearby chunks once; most API tests view or observe
        # around the seeded actor and should not each pay terrain generation.
        template_world.view_snapshot(
            template_world.actors[0].actor_id, 41, 21
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._template_temp.cleanup()

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "adventure.msgpack"
        self.session_file = Path(self.temp.name) / "session.json"
        shutil.copyfile(self._template_path, self.save_path)
        self.world = World.load(self.save_path)
        self.server: GameApiServer | None = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self._stop_server)
        self.base = f"http://127.0.0.1:{self.server.port}"
        self.host = self.server.token
        self.actor_id = self.world.actors[0].actor_id
        self.http = WireHttpClient(self.base)

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def _call(self, base: str, token: str, method: str, path: str, body=None, headers=None):
        client = self.http if base == self.base else WireHttpClient(base)
        return client.request(method, path, body, token=token, headers=headers)

    def request(self, method: str, path: str, body=None, token: str | None = None, headers=None):
        if token is None:
            token = self.host
        return self._call(self.base, token, method, path, body, headers=headers)

    def claim(self, data, token=None):
        return self.request("POST", "/api/controllers", data, token=token)

    def test_session_file_auth_and_a_controller_claim(self) -> None:
        payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["app"], "yam-adventure")
        self.assertEqual(payload["apiVersion"], API_VERSION)
        self.assertEqual(API_VERSION, 5)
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
            ("GET", "/api/world/ecology", None, token),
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

    def test_ecology_debug_route_is_authorized_read_only_and_small(self) -> None:
        expected_keys = {
            "version",
            "knownLocalRegions",
            "macroRegions",
            "activeLocalRegions",
            "inactiveLocalRegions",
            "offlinePendingRegions",
            "interestRecords",
            "interestSequence",
            "interestEvictions",
            "offlineCatchups",
            "offlineAgentSteps",
            "offlineBirths",
            "offlineDeaths",
            "offlinePredationKills",
            "predatorMigrations",
            "migrationCooldowns",
        }
        status, denied = self.request("GET", "/api/world/ecology", token="")
        self.assertEqual(status, 401)
        _, human = self.claim({"kind": "human", "reuse": True})

        before_summary = self.world.ecology.debug_summary()
        before_revision = self.world.revision
        before_chunks = self.world.chunk_count
        before_actors = self.world.actor_count
        before_bytes = self.save_path.read_bytes()
        status, result = self.request(
            "GET",
            "/api/world/ecology",
            token=human["token"],
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        ecology = result["ecology"]
        self.assertEqual(set(ecology), expected_keys)
        self.assertEqual(ecology["version"], ECOLOGY_VERSION)
        self.assertEqual(ecology["version"], 5)
        for key, value in ecology.items():
            self.assertIsInstance(value, int)
            self.assertNotIsInstance(value, bool)
            self.assertGreaterEqual(value, 1 if key == "version" else 0)
        after_summary = self.world.ecology.debug_summary()
        self.assertEqual(after_summary, before_summary)
        self.assertEqual(self.world.revision, before_revision)
        self.assertEqual(self.world.chunk_count, before_chunks)
        self.assertEqual(self.world.actor_count, before_actors)
        self.assertEqual(self.save_path.read_bytes(), before_bytes)

        status, host_result = self.request("GET", "/api/world/ecology")
        self.assertEqual(status, 200)
        self.assertEqual(set(host_result["ecology"]), expected_keys)
        self.assertEqual(host_result["ecology"]["version"], ECOLOGY_VERSION)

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

    def test_wire_protocol_and_media_type_negotiation(self) -> None:
        status, world = self.request("GET", "/api/world")
        self.assertEqual(status, 200)
        self.assertTrue(world["ok"])
        self.assertEqual(
            self.http.last_headers.get("content-type"), "application/x-msgpack"
        )

        status, error = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(error["ok"])
        self.assertEqual(
            self.http.last_headers.get("content-type"), "application/x-msgpack"
        )

        # Text JSON is not a fallback: non-empty bodies must declare MessagePack.
        status, error = self.http.request(
            "POST",
            "/api/controllers",
            raw_body=b'{"kind": "ai"}',
            token=self.host,
            content_type="application/json",
        )
        self.assertEqual(status, 415)
        self.assertEqual(error["error"]["code"], "UNSUPPORTED_MEDIA_TYPE")
        self.assertEqual(
            self.http.last_headers.get("content-type"), "application/x-msgpack"
        )

        status, error = self.http.request(
            "POST",
            "/api/controllers",
            {"kind": "ai"},
            token=self.host,
            content_type=None,
        )
        self.assertEqual(status, 415)
        self.assertEqual(error["error"]["code"], "UNSUPPORTED_MEDIA_TYPE")

        # Media-type matching is case-insensitive and tolerates parameters.
        status, claimed = self.http.request(
            "POST",
            "/api/controllers",
            {"kind": "ai", "name": "MediaAI"},
            token=self.host,
            content_type="Application/X-Msgpack; charset=binary",
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["actor"]["name"], "MediaAI")

        # An empty POST body is an empty map even without Content-Type.
        status, error = self.http.request(
            "POST",
            "/api/controllers",
            raw_body=b"",
            token=self.host,
            content_type=None,
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "INVALID_REQUEST")

        status, error = self.http.request(
            "POST",
            "/api/controllers",
            raw_body=b"\xc1",
            token=self.host,
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "INVALID_MSGPACK")
        self.assertEqual(
            self.http.last_headers.get("content-type"), "application/x-msgpack"
        )

        status, error = self.http.request(
            "POST", "/api/controllers", [1, 2], token=self.host
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "INVALID_BODY")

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
