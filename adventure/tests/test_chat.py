"""Nearby public chat: message state, persistence and view/observe snapshots."""

from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest
import urllib.request
from pathlib import Path

from adventure.actors import Actor
from adventure.api import GameApiServer
from adventure.chat import (
    CHAT_HISTORY_LIMIT,
    CHAT_RADIUS,
    CHAT_SNAPSHOT_LIMIT,
    ChatLog,
    ChatMessage,
)
from adventure.errors import SaveError
from adventure.world import SAVE_FORMAT, World


class _ChatTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"

    def _world(self, actors=None, *, seed: str = "performance") -> World:
        if actors is None:
            actors = [Actor("speaker", "human", "Alice", 0, 0, 0)]
        return World(seed=seed, save_path=self.save_path, actors=actors)


class ChatMessageTests(unittest.TestCase):
    def test_constants_and_public_storage_payload_shapes(self) -> None:
        self.assertEqual(CHAT_RADIUS, 8)
        self.assertEqual(CHAT_HISTORY_LIMIT, 200)
        self.assertEqual(CHAT_SNAPSHOT_LIMIT, 50)

        message = ChatMessage(
            id=7,
            at=12.5,
            actor_id="alice",
            name="Alice",
            kind="human",
            text="  hello  ",
            x=2,
            y=-3,
            audience=("bob", "alice"),
        )
        self.assertEqual(message.text, "hello")
        self.assertEqual(message.audience, ("alice", "bob"))
        self.assertEqual(
            message.to_public_payload(),
            {
                "id": 7,
                "at": 12.5,
                "actorId": "alice",
                "name": "Alice",
                "kind": "human",
                "text": "hello",
                "x": 2,
                "y": -3,
            },
        )
        storage = message.to_storage_payload()
        self.assertEqual(storage["audience"], ["alice", "bob"])
        self.assertNotIn("audience", message.to_public_payload())
        self.assertEqual(ChatMessage.from_payload(storage), message)

        with self.assertRaises(ValueError):
            ChatMessage.from_payload(dict(storage, id=0))
        with self.assertRaises(ValueError):
            ChatMessage.from_payload(dict(storage, at=-1.0))
        with self.assertRaises(ValueError):
            ChatMessage.from_payload(dict(storage, audience=("bob",)))
        with self.assertRaises(TypeError):
            ChatMessage.from_payload(dict(storage, audience="alice"))

    def test_chat_log_limits_and_visibility(self) -> None:
        actor = Actor("alice", "human", "Alice", 0, 0, 0)
        log = ChatLog()
        for index in range(CHAT_HISTORY_LIMIT + 5):
            log.append(actor, f"m{index}", float(index), ("alice",))
        self.assertEqual(len(log), CHAT_HISTORY_LIMIT)
        self.assertEqual(log.next_id, CHAT_HISTORY_LIMIT + 6)
        self.assertEqual(log.messages[0].id, 6)
        self.assertEqual(log.messages[-1].id, CHAT_HISTORY_LIMIT + 5)
        self.assertEqual(len(log.visible_to("alice")), CHAT_SNAPSHOT_LIMIT)
        self.assertEqual(log.visible_to("bob"), ())
        payload = log.to_payload()
        self.assertEqual(len(payload), CHAT_HISTORY_LIMIT)
        self.assertEqual(ChatLog.from_payload(payload).to_payload(), payload)

    def test_visible_snapshot_is_ordered_by_time_then_id(self) -> None:
        actor = Actor("alice", "human", "Alice", 0, 0, 0)
        log = ChatLog()
        log.append(actor, "late", 30.0, ("alice",))
        log.append(actor, "early", 10.0, ("alice",))
        log.append(actor, "middle", 20.0, ("alice",))
        self.assertEqual(
            [message.text for message in log.visible_to("alice")],
            ["early", "middle", "late"],
        )


class ChatWorldTests(_ChatTestCase):
    def test_say_records_snapshot_keeps_speech_and_persists(self) -> None:
        world = self._world()
        result = world.apply_command(
            "speaker",
            {"action": "say", "text": "  hello  ", "duration": 5},
        )
        self.assertEqual(result["text"], "hello")

        messages = world.chat
        self.assertEqual(len(messages), 1)
        message = messages[0]
        self.assertEqual(message.id, 1)
        self.assertEqual(message.actor_id, "speaker")
        self.assertEqual(message.name, "Alice")
        self.assertEqual(message.kind, "human")
        self.assertEqual(message.text, "hello")
        self.assertEqual((message.x, message.y), (0, 0))
        self.assertIsInstance(message.at, float)
        self.assertTrue(math.isfinite(message.at))
        self.assertEqual(message.audience, ("speaker",))

        # Existing speech bubble behavior is unchanged.
        actors = {actor["actorId"]: actor for actor in world.world_snapshot()["actors"]}
        self.assertEqual(actors["speaker"]["speech"], "hello")

        # Renaming and moving later must not rewrite the stored message.
        world.rename_actor("speaker", "Alicia")
        moved = world.apply_command("speaker", {"action": "move", "dx": 0, "dy": 1})
        self.assertEqual(moved["result"]["moved"], 1)
        self.assertEqual(world.require_actor("speaker").name, "Alicia")
        self.assertEqual((message.name, message.x, message.y), ("Alice", 0, 0))

        observation = world.observation_snapshot("speaker", 1)
        self.assertEqual(len(observation["chat"]), 1)
        chat_entry = observation["chat"][0]
        self.assertEqual(
            set(chat_entry),
            {"id", "at", "actorId", "name", "kind", "text", "x", "y"},
        )
        self.assertEqual(chat_entry["name"], "Alice")
        self.assertEqual(chat_entry["actorId"], "speaker")
        self.assertNotIn("audience", chat_entry)

        # Invalid text still fails through the existing validation path and
        # does not append a message.
        for text in ("   ", "x" * 161, None):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    world.apply_command("speaker", {"action": "say", "text": text})
        self.assertEqual(len(world.chat), 1)

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chat, world.chat)

    def test_audience_radius_boundary_and_role_isolation(self) -> None:
        actors = [
            Actor("sender", "human", "Sender", 0, 0, 0),
            Actor("near_edge", "ai", "NearEdge", 8, 0, 0),
            Actor("near_diag", "ai", "NearDiag", -8, 8, 0),
            Actor("far", "ai", "Far", 9, 0, 0),
            Actor("far_diag", "ai", "FarDiag", -9, -9, 0),
        ]
        world = self._world(actors)
        world.apply_command("sender", {"action": "say", "text": "hello"})
        message = world.chat[0]
        self.assertEqual(
            set(message.audience),
            {"sender", "near_edge", "near_diag"},
        )

        very_near = world.observation_snapshot("near_edge", 1)
        self.assertEqual([entry["text"] for entry in very_near["chat"]], ["hello"])
        sender_obs = world.observation_snapshot("sender", 1)
        self.assertEqual([entry["text"] for entry in sender_obs["chat"]], ["hello"])
        near_view = world.view_snapshot("near_edge", 21, 11)
        self.assertEqual([entry["text"] for entry in near_view["chat"]], ["hello"])

        for hidden in ("far", "far_diag"):
            with self.subTest(hidden=hidden):
                observation = world.observation_snapshot(hidden, 1)
                self.assertEqual(observation["chat"], [])
        far_view = world.view_snapshot("far", 21, 11)
        self.assertEqual(far_view["chat"], [])

        # A second speaker's audience is computed independently; the first
        # sender does not hear a message outside their own send-time radius.
        world.apply_command("far", {"action": "say", "text": "far hello"})
        far_message = world.chat[-1]
        self.assertEqual(set(far_message.audience), {"far", "near_edge"})
        self.assertEqual(
            [
                entry["text"]
                for entry in world.observation_snapshot("sender", 1)["chat"]
            ],
            ["hello"],
        )
        self.assertEqual(
            [entry["text"] for entry in world.observation_snapshot("far", 1)["chat"]],
            ["far hello"],
        )
        nearby = world.observation_snapshot("near_edge", 1)
        self.assertEqual(
            [entry["text"] for entry in nearby["chat"]],
            ["hello", "far hello"],
        )

    def test_history_trim_id_increment_and_snapshot_limit(self) -> None:
        world = self._world()
        for index in range(CHAT_HISTORY_LIMIT + 5):
            world.apply_command("speaker", {"action": "say", "text": f"m{index}"})
        messages = world.chat
        self.assertEqual(len(messages), CHAT_HISTORY_LIMIT)
        self.assertEqual(messages[0].id, 6)
        self.assertEqual(messages[-1].id, CHAT_HISTORY_LIMIT + 5)
        self.assertEqual(messages[0].text, "m5")

        snapshot = world.observation_snapshot("speaker", 1)["chat"]
        self.assertEqual(len(snapshot), CHAT_SNAPSHOT_LIMIT)
        self.assertEqual(
            [entry["id"] for entry in snapshot],
            list(
                range(
                    CHAT_HISTORY_LIMIT - CHAT_SNAPSHOT_LIMIT + 6, CHAT_HISTORY_LIMIT + 6
                )
            ),
        )
        self.assertEqual(snapshot[0]["text"], "m155")

        world.apply_command("speaker", {"action": "say", "text": "next"})
        self.assertEqual(world.chat[-1].id, CHAT_HISTORY_LIMIT + 6)
        self.assertEqual(len(world.chat), CHAT_HISTORY_LIMIT)
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chat, world.chat)
        loaded.apply_command("speaker", {"action": "say", "text": "after load"})
        self.assertEqual(loaded.chat[-1].id, CHAT_HISTORY_LIMIT + 7)

    def test_old_save_without_chat_and_id_continuity(self) -> None:
        world = self._world()
        world.observation_snapshot("speaker", 1)
        world.apply_command("speaker", {"action": "say", "text": "one"})
        world.apply_command("speaker", {"action": "say", "text": "two"})
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertIn("chat", payload)
        self.assertEqual(len(payload["chat"]), 2)
        self.assertIn("audience", payload["chat"][0])

        loaded = World.load(self.save_path)
        self.assertEqual([message.id for message in loaded.chat], [1, 2])
        self.assertEqual([message.text for message in loaded.chat], ["one", "two"])
        self.assertEqual(loaded.chat[0].audience, world.chat[0].audience)
        loaded.apply_command("speaker", {"action": "say", "text": "three"})
        self.assertEqual(loaded.chat[-1].id, 3)
        reloaded = World.load(self.save_path)
        self.assertEqual([message.id for message in reloaded.chat], [1, 2, 3])

        old_payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        old_payload.pop("chat")
        self.save_path.write_text(json.dumps(old_payload), encoding="utf-8")
        old_loaded = World.load(self.save_path)
        self.assertEqual(old_loaded.chat, ())
        self.assertEqual(old_loaded.chunks, reloaded.chunks)
        self.assertEqual(old_loaded.actors, reloaded.actors)
        self.assertEqual(old_loaded.ecology.to_payload(), reloaded.ecology.to_payload())
        self.assertEqual(old_loaded.entities, reloaded.entities)
        old_loaded.apply_command("speaker", {"action": "say", "text": "fresh"})
        self.assertEqual(old_loaded.chat[-1].id, 1)

    def test_missing_audience_record_loads_sender_only(self) -> None:
        actors = [
            Actor("alice", "human", "Alice", 0, 0, 0),
            Actor("bob", "human", "Bob", 1, 0, 0),
        ]
        world = self._world(actors)
        world.apply_command("alice", {"action": "say", "text": "private fallback"})
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["chat"][0].pop("audience")
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chat[0].audience, ("alice",))
        self.assertEqual(
            loaded.observation_snapshot("alice", 1)["chat"][0]["text"],
            "private fallback",
        )
        self.assertEqual(loaded.observation_snapshot("bob", 1)["chat"], [])

    def test_invalid_chat_payloads_raise_save_error(self) -> None:
        world = self._world()
        world.apply_command("speaker", {"action": "say", "text": "hello"})
        base = json.loads(self.save_path.read_text(encoding="utf-8"))

        def bad_chat(mutator):
            payload = copy.deepcopy(base)
            mutator(payload)
            self.save_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(SaveError):
                World.load(self.save_path)

        bad_chat(lambda payload: payload.__setitem__("chat", "not a list"))
        bad_chat(lambda payload: payload.__setitem__("chat", {"bad": "shape"}))
        bad_chat(lambda payload: payload.__setitem__("chat", [None]))
        bad_chat(lambda payload: payload["chat"][0].pop("text"))
        for field, value in (
            ("id", True),
            ("id", 0),
            ("id", "1"),
            ("at", -1.0),
            ("at", "yesterday"),
            ("actorId", 123),
            ("actorId", "bad id"),
            ("name", ""),
            ("name", 5),
            ("kind", "robot"),
            ("text", ""),
            ("text", "x" * 161),
            ("x", True),
            ("x", 1.5),
            ("y", "0"),
            ("audience", "speaker"),
            ("audience", []),
            ("audience", ["other"]),
            ("audience", ["speaker", "speaker"]),
            ("audience", [1]),
        ):
            with self.subTest(field=field, value=value):
                bad_chat(
                    lambda payload, field=field, value=value: payload["chat"][
                        0
                    ].__setitem__(field, value)
                )
        bad_chat(
            lambda payload: payload["chat"].append(copy.deepcopy(payload["chat"][0]))
        )

        # The original valid save still loads and other sections still work.
        self.save_path.write_text(json.dumps(base), encoding="utf-8")
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chat, world.chat)
        self.assertEqual(loaded.actor_count, 1)


class ChatApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "api-world.json"
        self.session_path = Path(self.temp.name) / "session.json"
        self.world = World.create("chat-api-test", self.save_path)
        self.server = GameApiServer(self.world, self.session_path)
        self.server.start()
        self.addCleanup(self._stop_server)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _stop_server(self) -> None:
        self.server.stop()

    def _call(self, method, path, body=None, token=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        with self.opener.open(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_view_state_and_observation_include_chat(self) -> None:
        status, claimed = self._call(
            "POST",
            "/api/controllers",
            {"kind": "human", "reuse": True},
            token=self.server.token,
        )
        self.assertEqual(status, 200)
        actor_id = claimed["actor"]["actorId"]
        controller = claimed["token"]
        status, said = self._call(
            "POST",
            f"/api/actors/{actor_id}/commands",
            {"action": "say", "text": "nearby"},
            token=controller,
        )
        self.assertEqual(status, 200)
        self.assertEqual(said["text"], "nearby")

        status, view = self._call(
            "GET",
            f"/api/world/view?center={actor_id}",
            token=controller,
        )
        self.assertEqual(status, 200)
        self.assertEqual(view["state"]["chat"][-1]["text"], "nearby")
        self.assertNotIn("audience", view["state"]["chat"][-1])

        status, observation = self._call(
            "GET",
            f"/api/world/observe?center={actor_id}&radius=2",
            token=controller,
        )
        self.assertEqual(status, 200)
        self.assertEqual(observation["observation"]["chat"][-1]["text"], "nearby")


if __name__ == "__main__":
    unittest.main()
