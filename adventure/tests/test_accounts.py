"""Account login, presence, controller revocation and binary-save tests."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from adventure.accounts import AccountStore
from adventure.actors import Actor
from adventure.api import API_VERSION, GameApiServer
from adventure.errors import SaveError, WorldError
from adventure.inventory import FLOWER_ITEM_ID
from adventure.tests._save import read_save_payload, write_save_payload
from adventure.tests._wire_http import WireHttpClient
from adventure.world import SAVE_FORMAT, World

JOIN_CODE = "JOIN-test-123"


class AccountTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._template_temp = tempfile.TemporaryDirectory()
        cls._template_path = Path(cls._template_temp.name) / "account-template.msgpack"
        template = World.create("accounts-test", cls._template_path)
        template.view_snapshot(template.actors[0].actor_id, 41, 21)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._template_temp.cleanup()

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
        self.session_file = Path(self.temp.name) / "session.json"
        shutil.copyfile(self._template_path, self.save_path)
        self.clock = [1000.0]
        self.world = World.load(self.save_path)
        self.world._account_clock = lambda: self.clock[0]
        self.server = GameApiServer(
            self.world,
            self.session_file,
            join_code=JOIN_CODE,
        )
        self.server.start()
        self.addCleanup(self.server.stop)
        self.http = WireHttpClient(f"http://127.0.0.1:{self.server.port}")
        self.host_token = self.server.token

    def register(
        self,
        name: str = "Alice",
        *,
        password: str = "secret",
        kind: str = "human",
        join_code: str = JOIN_CODE,
    ):
        return self.http.request(
            "POST",
            "/api/accounts/register",
            {
                "joinCode": join_code,
                "name": name,
                "password": password,
                "kind": kind,
            },
        )

    def login(self, name: str = "Alice", password: str = "secret"):
        return self.http.request(
            "POST",
            "/api/accounts/login",
            {"name": name, "password": password},
        )

    def resume(self, token: str):
        return self.http.request(
            "POST",
            "/api/accounts/resume",
            {"resumeToken": token},
        )

    def logout(self, token: str):
        return self.http.request(
            "POST", "/api/accounts/logout", {}, token=token
        )

    def heartbeat(self, token: str):
        return self.http.request(
            "POST", "/api/accounts/heartbeat", {}, token=token
        )

    def world_actors(self, *, host: bool = False):
        status, payload = self.http.request(
            "GET",
            "/api/world",
            token=self.host_token if host else None,
        )
        return status, payload


class AccountApiTests(AccountTestCase):
    def test_registration_join_code_duplicate_and_password_hash(self) -> None:
        status, bad = self.register(join_code="wrong-code")
        self.assertEqual(status, 403)
        self.assertEqual(bad["error"]["code"], "INVALID_JOIN_CODE")
        self.assertEqual(self.world.accounts, ())

        status, result = self.register()
        self.assertEqual(status, 201)
        self.assertTrue(result["ok"])
        self.assertEqual(result["apiVersion"], API_VERSION)
        self.assertEqual(result["resumeRevision"], 1)
        self.assertEqual(result["actor"]["name"], "Alice")
        self.assertEqual(result["worldId"], self.world.world_id)
        self.assertEqual(result["generator"], self.world.generator_id)
        self.assertEqual(result["seed"], self.world.seed)
        self.assertIn("token", result)
        self.assertIn("resumeToken", result)
        self.assertTrue(self.world.is_actor_visible(result["actor"]["actorId"]))

        status, duplicate = self.register(name="alice")
        self.assertEqual(status, 409)
        self.assertEqual(duplicate["error"]["code"], "ACCOUNT_EXISTS")

        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertIn("accounts", payload)
        self.assertEqual(payload["accounts"]["version"], 1)
        stored = payload["accounts"]["accounts"][0]
        self.assertNotIn("password", stored)
        self.assertNotIn("resumeToken", stored)
        self.assertTrue(stored["passwordHash"].startswith("pbkdf2_sha256$"))
        self.assertNotIn("secret", stored["passwordHash"])
        self.assertEqual(len(stored["resumeTokenHash"]), 64)
        self.assertNotEqual(stored["resumeTokenHash"], result["resumeToken"])

    def test_login_rotates_resume_token_and_takes_over_controllers(self) -> None:
        _, registered = self.register()
        old_resume = registered["resumeToken"]

        status, wrong = self.login(password="wrong-password")
        self.assertEqual(status, 401)
        self.assertEqual(wrong["error"]["code"], "INVALID_CREDENTIALS")
        status, unknown = self.login(name="Nobody")
        self.assertEqual(status, 401)
        self.assertEqual(unknown["error"]["code"], "INVALID_CREDENTIALS")

        status, logged_in = self.login()
        self.assertEqual(status, 200)
        self.assertNotEqual(logged_in["resumeToken"], old_resume)
        self.assertEqual(logged_in["resumeRevision"], 2)
        status, _ = self.world_actors()
        self.assertEqual(status, 401)  # old controller was revoked
        status, stale_resume = self.resume(old_resume)
        self.assertEqual(status, 401)
        self.assertEqual(stale_resume["error"]["code"], "INVALID_RESUME_TOKEN")

        login_token = logged_in["token"]
        status, resumed = self.resume(logged_in["resumeToken"])
        self.assertEqual(status, 200)
        self.assertEqual(resumed["resumeToken"], logged_in["resumeToken"])
        self.assertEqual(resumed["resumeRevision"], 2)
        status, _ = self.http.request(
            "GET", "/api/world", token=login_token
        )
        self.assertEqual(status, 401)  # resume claimed a fresh controller
        status, _ = self.http.request(
            "GET", "/api/world", token=resumed["token"]
        )
        self.assertEqual(status, 200)

        status, out = self.logout(resumed["token"])
        self.assertEqual(status, 200)
        self.assertTrue(out["loggedOut"])
        self.assertFalse(self.world.is_actor_visible(resumed["actor"]["actorId"]))
        self.assertEqual(out["resumeRevision"], 3)
        status, _ = self.resume(resumed["resumeToken"])
        self.assertEqual(status, 401)
        status, _ = self.world_actors()
        self.assertEqual(status, 401)

        status, again = self.login()
        self.assertEqual(status, 200)
        self.assertEqual(again["resumeRevision"], 4)
        self.assertEqual(again["actor"]["actorId"], resumed["actor"]["actorId"])

    def test_public_snapshots_commands_chat_and_host_claims_hide_account_actor(
        self,
    ) -> None:
        local_id = self.world.actors[0].actor_id
        _, alice = self.register("Alice")
        _, bob = self.register("Bob")
        alice_id = alice["actor"]["actorId"]
        bob_id = bob["actor"]["actorId"]
        alice_token = alice["token"]

        # Both accounts are close enough for Alice's nearby chat to include Bob.
        status, said = self.http.request(
            "POST",
            f"/api/actors/{alice_id}/commands",
            {"action": "say", "text": "before logout"},
            token=alice_token,
        )
        self.assertEqual(status, 200)
        self.assertIn(bob_id, self.world.chat[-1].audience)

        status, _ = self.logout(bob["token"])
        self.assertEqual(status, 200)
        self.assertNotIn(bob_id, self.world.visible_actors)
        status, error = self.http.request(
            "GET", "/api/world", token=bob["token"]
        )
        self.assertEqual(status, 401)

        status, world_payload = self.http.request(
            "GET", "/api/world", token=self.host_token
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            bob_id, {actor["actorId"] for actor in world_payload["world"]["actors"]}
        )
        for path in (
            f"/api/world/view?center={alice_id}&width=21&height=11",
            f"/api/world/observe?center={alice_id}&radius=2",
        ):
            status, payload = self.http.request("GET", path, token=alice_token)
            self.assertEqual(status, 200)
            state = payload.get("state") or payload.get("observation")
            self.assertNotIn(bob_id, {actor["actorId"] for actor in state["actors"]})

        # A new message after logout must not list the hidden actor in audience.
        status, _ = self.http.request(
            "POST",
            f"/api/actors/{alice_id}/commands",
            {"action": "say", "text": "after logout"},
            token=alice_token,
        )
        self.assertEqual(status, 200)
        self.assertNotIn(bob_id, self.world.chat[-1].audience)

        # Host claims cannot take account actors explicitly or through reuse.
        status, error = self.http.request(
            "POST",
            "/api/controllers",
            {"kind": "human", "actorId": bob_id},
            token=self.host_token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["error"]["code"], "ACCOUNT_REQUIRED")
        status, local = self.http.request(
            "POST",
            "/api/controllers",
            {"kind": "human", "reuse": True},
            token=self.host_token,
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(local["actor"]["actorId"], bob_id)
        status, local2 = self.http.request(
            "POST",
            "/api/controllers",
            {"kind": "human", "reuse": True},
            token=self.host_token,
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(local2["actor"]["actorId"], bob_id)
        self.assertNotIn(local2["actor"]["actorId"], {alice_id, bob_id})
        self.assertEqual(local_id, local["actor"]["actorId"])

    def test_grace_window_request_heartbeat_and_lazy_tick_hide(self) -> None:
        _, registered = self.register()
        token = registered["token"]
        actor_id = registered["actor"]["actorId"]

        self.clock[0] += 29.0
        status, _ = self.http.request("GET", "/api/world", token=token)
        self.assertEqual(status, 200)  # normal request refreshes presence

        self.clock[0] += 29.0
        self.assertEqual(self.world.expire_account_presence(), 0)
        self.assertTrue(self.world.is_actor_visible(actor_id))

        self.clock[0] += 2.0
        self.world.tick(0.0)  # tick lazily hides an expired account actor
        self.assertTrue(self.world.is_actor_hidden(actor_id))
        status, error = self.http.request("GET", "/api/world", token=token)
        self.assertEqual(status, 409)
        self.assertEqual(error["error"]["code"], "ACCOUNT_OFFLINE")
        status, error = self.http.request(
            "POST",
            f"/api/actors/{actor_id}/commands",
            {"action": "move", "dx": 1, "dy": 0},
            token=token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["error"]["code"], "ACCOUNT_OFFLINE")

        status, beat = self.heartbeat(token)
        self.assertEqual(status, 200)
        self.assertTrue(beat["heartbeat"])
        self.assertTrue(beat["restored"])
        self.assertTrue(self.world.is_actor_visible(actor_id))
        status, _ = self.http.request("GET", "/api/world", token=token)
        self.assertEqual(status, 200)

        # API snapshot expiry path: expired accounts are hidden before returning.
        self.clock[0] += 31.0
        status, payload = self.http.request(
            "GET", "/api/world", token=self.host_token
        )
        self.assertEqual(status, 200)
        self.assertNotIn(actor_id, {a["actorId"] for a in payload["world"]["actors"]})
        status, error = self.http.request("GET", "/api/world", token=token)
        self.assertEqual(status, 409)
        self.assertEqual(error["error"]["code"], "ACCOUNT_OFFLINE")

    def test_restart_hides_account_actor_and_resume_restores_state(self) -> None:
        _, registered = self.register()
        token = registered["token"]
        actor_id = registered["actor"]["actorId"]
        resume_token = registered["resumeToken"]
        status, _ = self.http.request(
            "POST",
            f"/api/actors/{actor_id}/commands",
            {"action": "move", "dx": 1, "dy": 0},
            token=token,
        )
        self.assertEqual(status, 200)
        moved = self.world.actor(actor_id)
        self.assertEqual(moved.steps, 1)
        position = (moved.x, moved.y)
        self.world.add_inventory_item(actor_id, FLOWER_ITEM_ID, 1)

        self.server.stop()
        loaded = World.load(self.save_path)
        loaded._account_clock = lambda: self.clock[0]
        status_snapshot = loaded.world_snapshot()
        self.assertNotIn(
            actor_id, {actor["actorId"] for actor in status_snapshot["actors"]}
        )
        new_server = GameApiServer(loaded, self.session_file, join_code=JOIN_CODE)
        new_server.start()
        self.addCleanup(new_server.stop)
        http = WireHttpClient(f"http://127.0.0.1:{new_server.port}")

        status, _ = http.request("GET", "/api/world", token=token)
        self.assertEqual(status, 401)  # controllers are process-local
        status, resumed = http.request(
            "POST", "/api/accounts/resume", {"resumeToken": resume_token}
        )
        self.assertEqual(status, 200)
        self.assertEqual(resumed["resumeToken"], resume_token)
        self.assertEqual(resumed["resumeRevision"], 1)
        restored = loaded.actor(actor_id)
        self.assertIsNotNone(restored)
        self.assertEqual((restored.x, restored.y), position)
        self.assertEqual(restored.steps, 1)
        status, view = http.request(
            "GET",
            f"/api/world/view?center={actor_id}&width=3&height=3",
            token=resumed["token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            view["state"]["inventory"]["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 1},
        )

    def test_join_code_is_published_and_zero_host_binding_works(self) -> None:
        session = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(session["apiVersion"], API_VERSION)
        self.assertEqual(session["joinCode"], JOIN_CODE)
        self.assertEqual(session["presenceGraceSeconds"], 30.0)
        self.assertEqual(session["host"], "127.0.0.1")

        world = World.create(
            "host-test",
            Path(self.temp.name) / "host-world.msgpack",
        )
        server = GameApiServer(
            world,
            Path(self.temp.name) / "host-session.json",
            host="0.0.0.0",
            join_code="HOST-JOIN",
        )
        server.start()
        self.addCleanup(server.stop)
        session_path = Path(self.temp.name) / "host-session.json"
        payload = json.loads(session_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["host"], "0.0.0.0")
        self.assertEqual(payload["joinCode"], "HOST-JOIN")
        http = WireHttpClient(f"http://127.0.0.1:{server.port}")
        status, result = http.request("GET", "/api/world", token=server.token)
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])


class AccountHiddenWorldTests(unittest.TestCase):
    def _world(self) -> World:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = AccountStore()
        store.register("Alice", "secret", "human", "alice")
        world = World(
            seed="performance",
            save_path=Path(temp.name) / "hidden.msgpack",
            actors=[
                Actor("anchor", "human", "Anchor", 0, 0, 0),
                Actor("alice", "human", "Alice", 1, 0, 0),
            ],
            accounts=store,
        )
        return world

    def test_hidden_actor_is_absent_from_public_snapshots_and_chat(self) -> None:
        world = self._world()
        self.assertIn("alice", {actor.actor_id for actor in world.actors})
        self.assertNotIn("alice", {actor.actor_id for actor in world.visible_actors})
        self.assertNotIn(
            "alice", {actor["actorId"] for actor in world.world_snapshot()["actors"]}
        )
        view = world.view_snapshot("anchor", 3, 3)
        self.assertNotIn("alice", {actor["actorId"] for actor in view["actors"]})
        observed = world.observation_snapshot("anchor", 2)
        self.assertNotIn(
            "alice", {actor["actorId"] for actor in observed["actors"]}
        )
        world.apply_command("anchor", {"action": "say", "text": "hello"})
        self.assertNotIn("alice", world.chat[-1].audience)

        with self.assertRaises(WorldError):
            world.apply_command("alice", {"action": "say", "text": "hidden"})
        self.assertTrue(world.is_actor_hidden("alice"))

    def test_hidden_actor_does_not_block_movement_or_spawn(self) -> None:
        world = self._world()
        moved = world.actor_manager.move("anchor", 1, 0)
        self.assertEqual(moved.moved, 1)
        self.assertEqual((moved.actor.x, moved.actor.y), (1, 0))

        world2 = self._world()
        spawned = world2.actor_manager.spawn(
            "human", "Spawned", anchor_actor_id="anchor"
        )
        self.assertEqual((spawned.actor.x, spawned.actor.y), (1, 0))
        self.assertNotEqual(spawned.actor.actor_id, "alice")

    def test_show_relocates_if_original_cell_is_occupied(self) -> None:
        world = self._world()
        self.assertEqual(world.actor_manager.move("anchor", 1, 0).moved, 1)
        _account, actor, restored, _generated = world.heartbeat_account("alice")
        self.assertTrue(restored)
        self.assertNotEqual((actor.x, actor.y), (1, 0))
        self.assertTrue(world.is_actor_visible("alice"))


class SaveFormatTests(unittest.TestCase):
    def test_binary_save_requires_all_current_keys_and_rejects_legacy_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "world.msgpack"
            world = World.create("performance", path)
            payload = read_save_payload(path)
            self.assertEqual(payload["format"], SAVE_FORMAT)
            self.assertEqual(payload["format"], 8)
            required = {
                "format", "worldId", "worldName", "generator", "seed",
                "chunkSize", "actors", "chat", "entities", "structures", "ecology",
                "chunks", "inventories", "bodies", "flower_regrowth", "campfires",
                "twig_cooldowns", "resting", "accounts",
                "createdAt", "updatedAt",
            }
            self.assertTrue(required <= set(payload))
            for key in sorted(required):
                broken = dict(payload)
                broken.pop(key)
                write_save_payload(path, broken)
                with self.subTest(missing=key), self.assertRaises(SaveError):
                    World.load(path)
            write_save_payload(path, payload)
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(SaveError):
                World.load(path)
            old_format = dict(payload)
            old_format["format"] = 5
            write_save_payload(path, old_format)
            with self.assertRaises(SaveError):
                World.load(path)
            self.assertFalse(world.is_actor_hidden(world.actors[0].actor_id))


if __name__ == "__main__":
    unittest.main()
