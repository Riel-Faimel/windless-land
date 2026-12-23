import copy
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from adventure.api import API_VERSION, GameApiServer
from adventure.ecology import ECOLOGY_VERSION
from adventure.client import (
    ACCOUNT_ERROR_TEXT,
    MAP_VIEW_MAX_HEIGHT,
    MAP_VIEW_MAX_WIDTH,
    RemoteWorld,
    RemoteWorldError,
    _parse_body,
    _parse_campfires,
    _parse_sleep_elapsed,
    _parse_sleep_quality,
    _request_wire,
    account_error_text,
    parse_server_address,
    read_session,
    request_server_shutdown,
    run_account_client,
)
from adventure.processes import GameSessionError, LocalGameSession
from adventure.solar import CELLS_PER_SOLAR_HOUR, SolarSnapshot
from adventure.tests._wire_http import write_session_file
from adventure.wire import WIRE_CONTENT_TYPE, pack_wire, unpack_wire
from adventure.world import World


class _WireResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_WireResponse":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


class _RecordingOpener:
    def __init__(self, body: bytes = b"", error: BaseException | None = None) -> None:
        self.body = body
        self.error = error
        self.requests: list[tuple[object, float | None]] = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return _WireResponse(self.body)


class AccountTransportTests(unittest.TestCase):
    """Binary account endpoints and controller-only follow-up traffic."""

    def account_payload(self, **overrides):
        payload = {
            "ok": True,
            "apiVersion": API_VERSION,
            "token": "controller-token",
            "controllerId": "controller-1",
            "resumeToken": "resume-token",
            "resumeRevision": 4,
            "actor": {
                "actorId": "account:alice",
                "kind": "human",
                "name": "爱丽丝",
                "x": 3,
                "y": -2,
                "steps": 7,
            },
            "created": False,
            "reclaimed": False,
            "worldId": "world-account",
            "worldName": "账号测试世界",
            "generator": "terrain-v2",
            "seed": "seed-account",
            "revision": 5,
        }
        payload.update(overrides)
        return payload

    @staticmethod
    def request_headers(request):
        return {key.lower(): value for key, value in request.header_items()}

    def test_login_is_binary_with_no_host_token_and_keeps_controller_token(self) -> None:
        world = RemoteWorld.for_address("http://192.168.1.20:8765/")
        self.assertEqual(world.base_url, "http://192.168.1.20:8765")
        self.assertEqual(world._session.token, "")
        opener = _RecordingOpener(pack_wire(self.account_payload()))
        world._opener = opener

        world.login_account("爱丽丝", "s3cret-pw")

        request, timeout = opener.requests[0]
        headers = self.request_headers(request)
        self.assertTrue(request.full_url.endswith("/api/accounts/login"))
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(headers["accept"], WIRE_CONTENT_TYPE)
        self.assertEqual(headers["content-type"], WIRE_CONTENT_TYPE)
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-adventure-world", headers)
        self.assertEqual(
            unpack_wire(request.data),
            {"name": "爱丽丝", "password": "s3cret-pw"},
        )
        self.assertEqual(timeout, world.timeout)

        self.assertEqual(world._controller_token, "controller-token")
        self.assertEqual(world._controller_id, "controller-1")
        self.assertEqual(world.actor_id, "account:alice")
        self.assertEqual(world.account_name, "爱丽丝")
        self.assertEqual(world.resume_token, "resume-token")
        self.assertEqual(world.resume_revision, 4)
        self.assertEqual(world.world_id, "world-account")
        self.assertEqual(world.name, "账号测试世界")
        self.assertEqual(world.generator, "terrain-v2")
        self.assertEqual(world.seed, "seed-account")
        self.assertEqual((world.x, world.y, world.steps), (3, -2, 7))
        self.assertEqual(world.api_version, API_VERSION)
        self.assertEqual(world.self_actor.actor_id, "account:alice")
        self.assertFalse(world.logged_out)

        info = world.connection_info()
        self.assertEqual(info.host_token, "")
        self.assertEqual(info.controller_token, "controller-token")
        self.assertEqual(info.world_id, "world-account")

        opener.requests.clear()
        opener.body = pack_wire({"ok": True, "result": {"moved": 1}})
        world.command({"action": "move", "dx": 1, "dy": 0})
        command_request, _timeout = opener.requests[0]
        command_headers = self.request_headers(command_request)
        self.assertEqual(
            command_headers["authorization"], "Bearer controller-token"
        )
        self.assertEqual(command_headers["x-adventure-world"], "world-account")
        self.assertIn("/api/actors/account%3Aalice/commands", command_request.full_url)

    def test_register_and_resume_are_binary_and_do_not_send_a_bearer_token(self) -> None:
        world = RemoteWorld.for_address("127.0.0.1:8765")
        opener = _RecordingOpener(
            pack_wire(
                self.account_payload(
                    created=True,
                    actor={
                        "actorId": "account:bob",
                        "kind": "human",
                        "name": "Bob",
                        "x": 0,
                        "y": 0,
                        "steps": 0,
                    },
                )
            )
        )
        world._opener = opener
        world.register_account("JOIN-777", "Bob", "pw-12345")
        request, _timeout = opener.requests[0]
        headers = self.request_headers(request)
        self.assertTrue(request.full_url.endswith("/api/accounts/register"))
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-adventure-world", headers)
        self.assertEqual(
            unpack_wire(request.data),
            {
                "joinCode": "JOIN-777",
                "name": "Bob",
                "password": "pw-12345",
                "kind": "human",
            },
        )
        self.assertEqual(world.account_name, "Bob")
        self.assertEqual(world.actor_id, "account:bob")
        self.assertEqual(world.resume_token, "resume-token")

        resumed = RemoteWorld.for_address("127.0.0.1:8765")
        resume_opener = _RecordingOpener(pack_wire(self.account_payload()))
        resumed._opener = resume_opener
        resumed.resume_account("resume-token")
        resume_request, _timeout = resume_opener.requests[0]
        self.assertTrue(resume_request.full_url.endswith("/api/accounts/resume"))
        self.assertNotIn("authorization", self.request_headers(resume_request))
        self.assertEqual(
            unpack_wire(resume_request.data), {"resumeToken": "resume-token"}
        )
        self.assertEqual(resumed._controller_token, "controller-token")
        self.assertEqual(resumed.account_name, "爱丽丝")

    def test_account_http_errors_have_codes_and_player_readable_text(self) -> None:
        cases = (
            (
                "/api/accounts/register",
                "INVALID_JOIN_CODE",
                403,
                lambda world: world.register_account("wrong", "Bob", "pw-12345"),
            ),
            (
                "/api/accounts/register",
                "ACCOUNT_EXISTS",
                409,
                lambda world: world.register_account("JOIN-777", "Bob", "pw-12345"),
            ),
            (
                "/api/accounts/login",
                "INVALID_CREDENTIALS",
                401,
                lambda world: world.login_account("Bob", "wrong-password"),
            ),
            (
                "/api/accounts/resume",
                "INVALID_RESUME_TOKEN",
                401,
                lambda world: world.resume_account("expired-token"),
            ),
        )
        for path, code, status, call in cases:
            with self.subTest(code=code):
                body = pack_wire(
                    {"ok": False, "error": {"code": code, "message": "raw message"}}
                )
                error = urllib.error.HTTPError(
                    f"http://example.test{path}",
                    status,
                    "error",
                    {},
                    io.BytesIO(body),
                )
                world = RemoteWorld.for_address("example.test:8765")
                world._opener = _RecordingOpener(error=error)
                with self.assertRaises(RemoteWorldError) as raised:
                    call(world)
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(raised.exception.status, status)
                self.assertEqual(account_error_text(raised.exception), ACCOUNT_ERROR_TEXT[code])
                self.assertNotEqual(account_error_text(raised.exception), "raw message")

        offline = RemoteWorld.for_address("example.test:8765")
        offline._opener = _RecordingOpener(pack_wire(self.account_payload()))
        offline.login_account("爱丽丝", "s3cret-pw")
        offline._opener = _RecordingOpener(
            error=urllib.error.HTTPError(
                "http://example.test/api/world/view",
                409,
                "offline",
                {},
                io.BytesIO(
                    pack_wire(
                        {
                            "ok": False,
                            "error": {
                                "code": "ACCOUNT_OFFLINE",
                                "message": "Account actor is offline.",
                            },
                        }
                    )
                ),
            )
        )
        with self.assertRaises(RemoteWorldError) as raised:
            offline.refresh_view(20, 10)
        self.assertEqual(raised.exception.code, "ACCOUNT_OFFLINE")
        self.assertEqual(
            account_error_text(raised.exception), ACCOUNT_ERROR_TEXT["ACCOUNT_OFFLINE"]
        )

    def test_incompatible_or_malformed_account_response_is_rejected(self) -> None:
        old_server = RemoteWorld.for_address("example.test:8765")
        old_server._opener = _RecordingOpener(
            pack_wire(self.account_payload(apiVersion=API_VERSION - 1))
        )
        with self.assertRaises(RemoteWorldError) as raised:
            old_server.login_account("爱丽丝", "s3cret-pw")
        self.assertEqual(raised.exception.code, "API_VERSION_MISMATCH")
        self.assertEqual(
            account_error_text(raised.exception),
            ACCOUNT_ERROR_TEXT["API_VERSION_MISMATCH"],
        )
        self.assertIsNone(old_server._controller_token)

        for payload in (
            {"ok": True, "apiVersion": API_VERSION},
            {"ok": True, "apiVersion": API_VERSION, "token": "t", "actor": {}},
            {"ok": True, "apiVersion": API_VERSION, "actor": {"actorId": "a"}},
        ):
            with self.subTest(payload=payload):
                world = RemoteWorld.for_address("example.test:8765")
                world._opener = _RecordingOpener(pack_wire(payload))
                with self.assertRaises(RemoteWorldError):
                    world.login_account("爱丽丝", "s3cret-pw")
                self.assertIsNone(world._controller_token)

    def test_heartbeat_and_logout_use_the_controller_but_release_keeps_resume(self) -> None:
        world = RemoteWorld.for_address("example.test:8765")
        world._opener = _RecordingOpener(pack_wire(self.account_payload()))
        world.login_account("爱丽丝", "s3cret-pw")

        heartbeat = _RecordingOpener(
            pack_wire(
                {
                    "ok": True,
                    "heartbeat": True,
                    "actor": {
                        "actorId": "account:alice",
                        "kind": "human",
                        "name": "爱丽丝",
                        "x": 9,
                        "y": 8,
                        "steps": 11,
                    },
                    "revision": 12,
                    "restored": True,
                }
            )
        )
        world._opener = heartbeat
        world.heartbeat_account()
        request, _timeout = heartbeat.requests[0]
        headers = self.request_headers(request)
        self.assertTrue(request.full_url.endswith("/api/accounts/heartbeat"))
        self.assertEqual(headers["authorization"], "Bearer controller-token")
        self.assertEqual(unpack_wire(request.data), {})
        self.assertEqual((world.x, world.y, world.steps, world.revision), (9, 8, 11, 12))

        released = _RecordingOpener(pack_wire({"ok": True, "released": True}))
        world._opener = released
        world.release_controller()
        request, _timeout = released.requests[0]
        self.assertTrue(request.full_url.endswith("/api/controllers/release"))
        self.assertEqual(
            self.request_headers(request)["authorization"], "Bearer controller-token"
        )
        self.assertIsNone(world._controller_token)
        self.assertEqual(world.resume_token, "resume-token")
        self.assertEqual(world.account_name, "爱丽丝")
        self.assertFalse(world.logged_out)

        logging_out = RemoteWorld.for_address("example.test:8765")
        logging_out._opener = _RecordingOpener(pack_wire(self.account_payload()))
        logging_out.login_account("爱丽丝", "s3cret-pw")
        logout = _RecordingOpener(
            pack_wire(
                {
                    "ok": True,
                    "loggedOut": True,
                    "actorId": "account:alice",
                    "resumeRevision": 5,
                }
            )
        )
        logging_out._opener = logout
        logging_out.logout_account()
        request, _timeout = logout.requests[0]
        self.assertTrue(request.full_url.endswith("/api/accounts/logout"))
        self.assertEqual(
            self.request_headers(request)["authorization"], "Bearer controller-token"
        )
        self.assertTrue(logging_out.logged_out)
        self.assertIsNone(logging_out._controller_token)
        self.assertIsNone(logging_out.resume_token)
        self.assertIsNone(logging_out.account_name)

    def test_server_address_parser_and_session_metadata(self) -> None:
        self.assertEqual(
            parse_server_address(" 192.168.1.8:8765 "), ("192.168.1.8", 8765)
        )
        self.assertEqual(
            parse_server_address("http://example.test:9000/path"),
            ("example.test", 9000),
        )
        self.assertEqual(parse_server_address("[::1]:8765"), ("::1", 8765))
        for address in (
            "",
            "example.test",
            ":8765",
            "host:0",
            "host:70000",
            "host:abc",
            "http://",
        ):
            with self.subTest(address=address):
                with self.assertRaises(ValueError):
                    parse_server_address(address)

        with tempfile.TemporaryDirectory() as temp:
            path = write_session_file(
                Path(temp) / "session.json",
                joinCode="JOIN-AB12",
                presenceGraceSeconds=17.5,
            )
            session = read_session(path)
            self.assertEqual(session.join_code, "JOIN-AB12")
            self.assertEqual(session.presence_grace_seconds, 17.5)
            missing = write_session_file(Path(temp) / "old.json")
            self.assertEqual(read_session(missing).join_code, "")
            self.assertEqual(read_session(missing).presence_grace_seconds, 30.0)

    def test_account_window_runner_does_not_claim_another_actor(self) -> None:
        world = RemoteWorld.for_address("example.test:8765")
        with mock.patch(
            "adventure.client._run_client_window", return_value=0
        ) as run:
            self.assertEqual(run_account_client(world), 0)
        run.assert_called_once_with(world, join=False)
        self.assertIsNone(world._controller_token)


class WireTransportTests(unittest.TestCase):
    """The client transport itself must speak only MessagePack HTTP."""

    def test_request_wire_sends_binary_post_and_decodes_binary_response(self) -> None:
        opener = _RecordingOpener(pack_wire({"ok": True, "value": 7}))
        result = _request_wire(
            "http://example.test",
            opener,
            "POST",
            "/api/actors/a1/commands",
            token="tok",
            world_id="world-1",
            body={"action": "say", "text": "hi"},
            timeout=3.0,
        )
        self.assertEqual(result, {"ok": True, "value": 7})
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, 3.0)
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["accept"], WIRE_CONTENT_TYPE)
        self.assertEqual(headers["content-type"], WIRE_CONTENT_TYPE)
        self.assertEqual(headers["authorization"], "Bearer tok")
        self.assertEqual(headers["x-adventure-world"], "world-1")
        self.assertEqual(
            unpack_wire(request.data),
            {"action": "say", "text": "hi"},
        )

        get_opener = _RecordingOpener(pack_wire({"ok": True, "world": {}}))
        _request_wire(
            "http://example.test",
            get_opener,
            "GET",
            "/api/world",
            token="tok",
        )
        get_request, _timeout = get_opener.requests[0]
        get_headers = {key.lower(): value for key, value in get_request.header_items()}
        self.assertEqual(get_headers["accept"], WIRE_CONTENT_TYPE)
        self.assertNotIn("content-type", get_headers)
        self.assertIsNone(get_request.data)

    def test_request_wire_decodes_binary_http_errors_and_rejects_json(self) -> None:
        error_body = pack_wire(
            {
                "ok": False,
                "error": {
                    "code": "WORLD_MISMATCH",
                    "message": "世界不匹配",
                },
            }
        )
        http_error = urllib.error.HTTPError(
            "http://example.test/api/world",
            409,
            "Conflict",
            {},
            io.BytesIO(error_body),
        )
        with self.assertRaises(RemoteWorldError) as raised:
            _request_wire(
                "http://example.test",
                _RecordingOpener(error=http_error),
                "GET",
                "/api/world",
                token="tok",
            )
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.code, "WORLD_MISMATCH")
        self.assertEqual(str(raised.exception), "世界不匹配")

        # A JSON response is not a fallback format anymore.
        json_response = json.dumps({"ok": True, "value": 1}).encode("utf-8")
        with self.assertRaises(RemoteWorldError):
            _request_wire(
                "http://example.test",
                _RecordingOpener(json_response),
                "GET",
                "/api/world",
                token="tok",
            )
        with self.assertRaises(RemoteWorldError):
            _request_wire(
                "http://example.test",
                _RecordingOpener(b""),
                "GET",
                "/api/world",
                token="tok",
            )

    def test_shutdown_request_posts_a_binary_empty_map(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            session_file = write_session_file(Path(temp) / "session.json")
            opener = _RecordingOpener(pack_wire({"ok": True}))
            with mock.patch(
                "adventure.client.urllib.request.build_opener",
                return_value=opener,
            ):
                self.assertTrue(request_server_shutdown(session_file))
        request, _timeout = opener.requests[0]
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertIn("/api/shutdown", request.full_url)
        self.assertEqual(headers["accept"], WIRE_CONTENT_TYPE)
        self.assertEqual(headers["content-type"], WIRE_CONTENT_TYPE)
        self.assertEqual(headers["authorization"], "Bearer host-token")
        self.assertEqual(request.data, pack_wire({}))
        self.assertEqual(unpack_wire(request.data), {})


class RemoteWorldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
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

    def test_view_solar_is_parsed_and_resamples_for_other_columns(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(21, 11)
        solar = remote.solar
        self.assertIsInstance(solar, SolarSnapshot)
        assert solar is not None
        self.assertEqual(solar.x, remote.x)
        self.assertIn(solar.period, {"night", "twilight", "day"})
        self.assertRegex(solar.local_clock, r"^(?:[01]\d|2[0-3]):[0-5]\d$")
        self.assertEqual(remote.daylight_at(remote.x), solar.daylight)
        east = remote.solar_at(remote.x + CELLS_PER_SOLAR_HOUR)
        self.assertIsNotNone(east)
        assert east is not None
        self.assertEqual(east.epoch, solar.epoch)
        self.assertAlmostEqual(
            east.local_hour, (solar.local_hour + 1.0) % 24.0, places=6
        )

        # fetch_map returns the raw server state (including its fresh solar
        # object) without touching the cached main-view solar snapshot.
        remote_state_solar = solar
        state = remote.fetch_map()
        self.assertIsInstance(state["solar"], dict)
        self.assertEqual(
            set(state["solar"]),
            {
                "epoch",
                "x",
                "latitudeDegrees",
                "longitudeDegrees",
                "longitudePeriodCells",
                "dayLengthSeconds",
                "phase",
                "localHour",
                "localClock",
                "sunElevation",
                "daylight",
                "period",
                "seasonAngleDegrees",
                "declinationDegrees",
                "dayLengthHours",
                "sunriseLocalHour",
                "sunsetLocalHour",
            },
        )
        self.assertIs(remote.solar, remote_state_solar)
        self.assertIsInstance(SolarSnapshot.from_payload(state["solar"]), SolarSnapshot)
        self.assertEqual(
            SolarSnapshot.from_payload(state["solar"]).latitude_degrees,
            state["solar"]["latitudeDegrees"],
        )

    def test_view_without_or_with_invalid_solar_keeps_working(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(21, 11)
        self.assertIsInstance(remote.solar, SolarSnapshot)
        state = copy.deepcopy(self.world.view_snapshot(remote.actor_id, 21, 11))

        legacy = copy.deepcopy(state)
        legacy.pop("solar")
        remote._apply_state(legacy)
        self.assertIsNone(remote.solar)
        self.assertIsNone(remote.solar_at(remote.x + 1))
        self.assertIsNone(remote.daylight_at(remote.x))
        self.assertEqual(remote.actor_count, self.world.actor_count)

        invalid = copy.deepcopy(state)
        invalid["solar"] = {"epoch": 0, "x": remote.x, "phase": "not-a-number"}
        remote._apply_state(invalid)
        self.assertIsNone(remote.solar)

        valid = copy.deepcopy(state)
        valid["solar"] = SolarSnapshot.sample(0, remote.x).to_payload()
        remote._apply_state(valid)
        self.assertIsInstance(remote.solar, SolarSnapshot)
        assert remote.solar is not None
        self.assertEqual(remote.solar.local_clock, "00:00")
        self.assertEqual(remote.solar.period, "night")

    def test_view_parses_body_campfires_resting_and_hand_inventory_shape(self) -> None:
        remote = RemoteWorld(self.session_file)
        self.assertIsNone(remote.body)
        self.assertEqual(remote.campfires, ())
        self.assertFalse(remote.resting)
        self.assertEqual(
            set(remote.inventory), {"right_hand", "left_hand", "backpack"}
        )
        remote.join_as_human()
        actor_id = remote.actor_id
        assert actor_id is not None
        remote.refresh_view(21, 11)
        self.assertEqual(
            [
                len(remote.inventory[container])
                for container in ("right_hand", "left_hand", "backpack")
            ],
            [3, 3, 27],
        )
        expected = self.world.body_snapshot(actor_id)
        self.assertIsNotNone(remote.body)
        assert remote.body is not None
        self.assertEqual(remote.body.needs, expected["needs"])
        self.assertEqual(remote.body.conditions, ())
        self.assertEqual(remote.body.symptoms, ())
        self.assertEqual(remote.campfires, ())
        self.assertFalse(remote.resting)

        self.world.apply_body_effect(actor_id, hydration=-90.0)
        self.assertTrue(self.world.force_flu(actor_id))
        remote.refresh_view(21, 11)
        expected = self.world.body_snapshot(actor_id)
        self.assertNotIn("health", expected)
        self.assertEqual(remote.body.needs, expected["needs"])
        self.assertEqual(remote.body.symptoms, tuple(expected["symptoms"]))
        self.assertIn("口渴", remote.body.symptoms)
        self.assertEqual(len(remote.body.conditions), 1)
        condition = remote.body.conditions[0]
        self.assertEqual(
            (condition.key, condition.name, condition.phase),
            ("flu", "流感", "incubating"),
        )

        # Build a campfire through the real command, then rest next to it.
        actor = self.world.require_actor(actor_id)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                self.world.set_tile_code(actor.x + dx, actor.y + dy, 0)
        self.world.add_inventory_item(actor_id, "twig", 3)
        response = remote.command(
            {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertTrue(response["result"]["used"], response["result"])
        campfire = response["result"]["campfire"]
        self.assertIsNone(response["inventory"]["right_hand"][0])
        remote.refresh_view(21, 11)
        self.assertEqual(remote.campfire_count, 1)
        self.assertEqual(len(remote.campfires), 1)
        parsed = remote.campfires[0]
        self.assertEqual(parsed.campfire_id, campfire["id"])
        self.assertEqual((parsed.x, parsed.y), (campfire["x"], campfire["y"]))
        self.assertAlmostEqual(parsed.expires_at, campfire["expiresAt"])

        response = remote.command({"action": "rest", "resting": True})
        self.assertTrue(response["result"]["resting"], response["result"])
        remote.refresh_view(21, 11)
        self.assertTrue(remote.resting)
        response = remote.command({"action": "rest", "resting": False})
        self.assertFalse(response["result"]["resting"])
        remote.refresh_view(21, 11)
        self.assertFalse(remote.resting)

        # Observation snapshots carry the same survival shapes.  The shared
        # helper parses them without going through the view-specific path.
        observation = self.world.observation_snapshot(actor_id, 2)
        self.assertFalse(observation["resting"])
        self.assertEqual(observation["campfires"][0]["id"], campfire["id"])
        self.assertNotIn("health", observation["body"])
        self.assertEqual(
            _parse_body(observation["body"]).needs,
            observation["body"]["needs"],
        )
        self.assertEqual(
            _parse_campfires(observation["campfires"])[0].x,
            campfire["x"],
        )
        remote.resting = True  # prove the observation assignment overrides it
        remote._apply_survival_fields(observation)
        self.assertFalse(remote.resting)
        self.assertEqual(remote.campfires[0].campfire_id, campfire["id"])
        self.assertEqual(remote.body.needs, observation["body"]["needs"])

    def test_sleep_state_parses_from_view_and_observation(self) -> None:
        remote = RemoteWorld(self.session_file)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)
        remote.join_as_human()
        actor_id = remote.actor_id
        assert actor_id is not None
        remote.refresh_view(21, 11)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)

        response = remote.command({"action": "sleep", "sleeping": True})
        self.assertEqual(response["action"], "sleep")
        self.assertIs(response["result"]["sleeping"], True)
        self.assertIsInstance(response["result"]["sleepQuality"], float)
        self.assertEqual(response["result"]["sleepElapsed"], 0.0)
        self.assertIs(response["result"]["sleepCanWake"], False)
        # The command result only updates inventory/revision; the view is
        # refreshed on the next request, which is what carries sleep state.
        self.assertFalse(remote.sleeping)
        remote.refresh_view(21, 11)
        view = self.world.view_snapshot(actor_id, 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertTrue(remote.sleeping)
        self.assertIsInstance(remote.sleep_quality, float)
        self.assertAlmostEqual(remote.sleep_quality, view["sleepQuality"])
        assert remote.sleep_quality is not None
        self.assertGreaterEqual(remote.sleep_quality, 0.0)
        self.assertLessEqual(remote.sleep_quality, 1.0)
        self.assertEqual(remote.sleep_elapsed, view["sleepElapsed"])
        self.assertIs(remote.sleep_can_wake, view["sleepCanWake"])
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)

        observation = self.world.observation_snapshot(actor_id, 2)
        self.assertTrue(observation["sleeping"])
        self.assertIsInstance(observation["sleepQuality"], float)
        self.assertEqual(observation["sleepElapsed"], 0.0)
        self.assertIs(observation["sleepCanWake"], False)
        remote.sleeping = False
        remote.sleep_quality = None
        remote.sleep_elapsed = 9.0
        remote.sleep_can_wake = True
        remote._apply_survival_fields(observation)
        self.assertTrue(remote.sleeping)
        self.assertAlmostEqual(
            remote.sleep_quality, observation["sleepQuality"]
        )
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)

        # An early wake fails and leaves the actor asleep; the refreshed view
        # still reports progress.
        with self.assertRaises(RemoteWorldError) as error:
            remote.command({"action": "sleep", "sleeping": False})
        self.assertIn("睡眠至少需要 4.0 游戏小时", str(error.exception))
        remote.refresh_view(21, 11)
        self.assertTrue(remote.sleeping)
        self.assertFalse(remote.sleep_can_wake)
        self.assertEqual(remote.sleep_elapsed, 0.0)

        # Progress is carried by every view while sleeping.
        body = self.world._bodies.require(actor_id)
        body.sleep_elapsed = 1.2
        remote.refresh_view(21, 11)
        view = self.world.view_snapshot(actor_id, 5, 5)
        self.assertEqual(view["sleepElapsed"], 1.2)
        self.assertIs(view["sleepCanWake"], False)
        self.assertAlmostEqual(remote.sleep_elapsed, 1.2)
        self.assertFalse(remote.sleep_can_wake)

        body.sleep_elapsed = 4.0
        remote.refresh_view(21, 11)
        view = self.world.view_snapshot(actor_id, 5, 5)
        self.assertEqual(view["sleepElapsed"], 4.0)
        self.assertIs(view["sleepCanWake"], True)
        self.assertAlmostEqual(remote.sleep_elapsed, 4.0)
        self.assertTrue(remote.sleep_can_wake)

        response = remote.command({"action": "sleep", "sleeping": False})
        self.assertEqual(
            response["result"],
            {"sleeping": False, "sleepElapsed": 0.0, "sleepCanWake": False},
        )
        remote.refresh_view(21, 11)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)
        observation = self.world.observation_snapshot(actor_id, 2)
        self.assertFalse(observation["sleeping"])
        self.assertIsNone(observation["sleepQuality"])
        self.assertEqual(observation["sleepElapsed"], 0.0)
        self.assertIs(observation["sleepCanWake"], False)
        remote.sleeping = True
        remote.sleep_quality = 0.9
        remote.sleep_elapsed = 2.0
        remote.sleep_can_wake = False
        remote._apply_survival_fields(observation)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)

        self.assertEqual(_parse_sleep_quality(0.0), 0.0)
        self.assertEqual(_parse_sleep_quality(1), 1.0)
        self.assertEqual(_parse_sleep_quality(0.75), 0.75)
        for invalid in (None, True, "0.5", -0.1, 1.01, float("nan"), float("inf")):
            self.assertIsNone(_parse_sleep_quality(invalid))
        self.assertEqual(_parse_sleep_elapsed(0.0), 0.0)
        self.assertEqual(_parse_sleep_elapsed(2), 2.0)
        self.assertEqual(_parse_sleep_elapsed(1.25), 1.25)
        for invalid in (
            None,
            True,
            "1.5",
            -0.1,
            float("nan"),
            float("inf"),
            [],
            {},
        ):
            self.assertEqual(_parse_sleep_elapsed(invalid), 0.0)

    def test_survival_parsers_degrade_safely_when_fields_are_missing_or_bad(self) -> None:
        self.assertIsNone(_parse_body(None))
        self.assertIsNone(_parse_body([1, 2]))
        parsed = _parse_body({"needs": "bad", "conditions": "bad", "symptoms": 4})
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(
            set(parsed.needs),
            {"hydration", "nutrition", "bodyTemperatureC", "energy", "morale"},
        )
        self.assertTrue(all(value is None for value in parsed.needs.values()))
        self.assertEqual(parsed.conditions, ())
        self.assertEqual(parsed.symptoms, ())

        parsed = _parse_body(
            {
                "needs": {
                    "hydration": 5,
                    "nutrition": True,
                    "bodyTemperatureC": "hot",
                    "energy": float("inf"),
                    "morale": 3.5,
                },
                "conditions": [
                    {"key": "flu", "name": "感冒", "phase": "symptomatic"},
                    {"key": "", "name": "bad"},
                    "bad",
                    {"key": "x"},
                ],
                "symptoms": ["发热", "", 7, "咳嗽"],
            }
        )
        self.assertEqual(
            parsed.needs,
            {
                "hydration": 5.0,
                "nutrition": None,
                "bodyTemperatureC": None,
                "energy": None,
                "morale": 3.5,
            },
        )
        self.assertEqual(
            [(item.key, item.name, item.phase) for item in parsed.conditions],
            [("flu", "感冒", "symptomatic"), ("x", "x", "")],
        )
        self.assertEqual(parsed.symptoms, ("发热", "咳嗽"))

        self.assertEqual(_parse_campfires(None), ())
        self.assertEqual(_parse_campfires({"id": "bad"}), ())
        fires = _parse_campfires(
            [
                "bad",
                {"id": "", "x": 1, "y": 2, "expiresAt": 3},
                {"id": "no-number", "x": True, "y": 2, "expiresAt": 3},
                {"id": "ok-1", "x": 4, "y": -2, "expiresAt": 123.5},
                {"id": "ok-2", "x": 1, "y": 2, "expiresAt": "soon"},
            ]
        )
        self.assertEqual(
            [(fire.campfire_id, fire.x, fire.y) for fire in fires],
            [("ok-1", 4, -2), ("ok-2", 1, 2)],
        )
        self.assertEqual(fires[0].expires_at, 123.5)
        self.assertIsNone(fires[1].expires_at)

        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(21, 11)
        state = copy.deepcopy(
            self.world.view_snapshot(remote.actor_id, 21, 11)
        )
        bad = copy.deepcopy(state)
        bad["body"] = {
            "needs": {"hydration": "bad"},
            "conditions": [{"key": 3}],
            "symptoms": [None, "乏力"],
        }
        bad["campfires"] = [
            {"id": "c1", "x": "no", "y": 0, "expiresAt": 1}
        ]
        bad["resting"] = "true"
        bad["sleeping"] = "yes"
        bad["sleepQuality"] = 1.5
        bad["sleepElapsed"] = "1.5"
        bad["sleepCanWake"] = "yes"
        remote._apply_state(bad)
        self.assertIsNotNone(remote.body)
        self.assertIsNone(remote.body.needs["hydration"])
        self.assertEqual(remote.body.symptoms, ("乏力",))
        self.assertEqual(remote.campfires, ())
        self.assertFalse(remote.resting)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)
        self.assertEqual(remote.actor_count, self.world.actor_count)

        # Every malformed combination falls back to the safe awake defaults.
        for raw_sleeping in ("true", 1, None, "false", [], {}, 99):
            for raw_quality in ("bad", True, -0.1, 1.5, float("nan"), [], {}):
                malformed = copy.deepcopy(state)
                malformed["sleeping"] = raw_sleeping
                malformed["sleepQuality"] = raw_quality
                remote._apply_state(malformed)
                self.assertFalse(remote.sleeping)
                self.assertIsNone(remote.sleep_quality)
        # Malformed progress fields are safe independently of sleeping.
        for raw_elapsed in ("1.0", True, -0.1, float("nan"), [], {}):
            for raw_can_wake in ("true", 1, None, [], {}):
                malformed = copy.deepcopy(state)
                malformed["sleepElapsed"] = raw_elapsed
                malformed["sleepCanWake"] = raw_can_wake
                remote._apply_state(malformed)
                self.assertEqual(remote.sleep_elapsed, 0.0)
                self.assertFalse(remote.sleep_can_wake)

        # A valid sleeping flag with an unreadable quality still parses the
        # flag and simply has no quality label to show.
        degraded = copy.deepcopy(state)
        degraded["sleeping"] = True
        degraded["sleepQuality"] = "unknown"
        degraded["sleepElapsed"] = 1.2
        degraded["sleepCanWake"] = False
        remote._apply_state(degraded)
        self.assertTrue(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 1.2)
        self.assertFalse(remote.sleep_can_wake)

        # A valid sleeping flag with valid elapsed still parses even when the
        # other sleep fields are unreadable; sleepCanWake defaults to False.
        degraded_no_wake = copy.deepcopy(state)
        degraded_no_wake["sleeping"] = True
        degraded_no_wake["sleepQuality"] = "unknown"
        degraded_no_wake["sleepElapsed"] = "bad"
        degraded_no_wake["sleepCanWake"] = "yes"
        remote._apply_state(degraded_no_wake)
        self.assertTrue(remote.sleeping)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)

        none_body = copy.deepcopy(state)
        none_body["body"] = None
        remote._apply_state(none_body)
        self.assertIsNone(remote.body)

        legacy = copy.deepcopy(state)
        legacy.pop("body")
        legacy.pop("campfires")
        legacy.pop("resting")
        legacy.pop("sleeping")
        legacy.pop("sleepQuality")
        legacy.pop("sleepElapsed")
        legacy.pop("sleepCanWake")
        remote._apply_state(legacy)
        self.assertIsNone(remote.body)
        self.assertEqual(remote.campfires, ())
        self.assertFalse(remote.resting)
        self.assertFalse(remote.sleeping)
        self.assertIsNone(remote.sleep_quality)
        self.assertEqual(remote.sleep_elapsed, 0.0)
        self.assertFalse(remote.sleep_can_wake)
        self.assertEqual(remote.actor_count, self.world.actor_count)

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

    def test_fetch_ecology_debug_is_a_read_only_binary_summary(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(21, 11)
        before_view = copy.deepcopy(remote._view)
        before_state = (
            remote.x,
            remote.y,
            remote.steps,
            remote.revision,
            remote.actor_count,
            remote.entity_count,
            remote.creature_count,
            remote.chat_count,
        )
        before_inventory = copy.deepcopy(remote.inventory)
        before_summary = self.world.ecology.debug_summary()
        before_world_state = (
            self.world.revision,
            self.world.chunk_count,
            self.world.actor_count,
        )
        before_bytes = self.save_path.read_bytes()

        summary = remote.fetch_ecology_debug()
        self.assertIsInstance(summary, dict)
        self.assertEqual(
            set(summary),
            {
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
            },
        )
        self.assertEqual(summary["version"], ECOLOGY_VERSION)
        self.assertEqual(summary["version"], 5)
        self.assertEqual(remote._view, before_view)
        self.assertEqual(
            (
                remote.x,
                remote.y,
                remote.steps,
                remote.revision,
                remote.actor_count,
                remote.entity_count,
                remote.creature_count,
                remote.chat_count,
            ),
            before_state,
        )
        self.assertEqual(remote.inventory, before_inventory)
        self.assertEqual(self.world.ecology.debug_summary(), before_summary)
        self.assertEqual(
            (
                self.world.revision,
                self.world.chunk_count,
                self.world.actor_count,
            ),
            before_world_state,
        )
        self.assertEqual(self.save_path.read_bytes(), before_bytes)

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
                Path(temp) / "world.msgpack",
                session_file=Path(temp) / "session.json",
                root=Path(temp),
                log_dir=Path(temp) / "logs",
                python="python-sentinel",
            )
            source_server = session._mode_command("server", "--save", "world.msgpack")
            self.assertEqual(
                source_server,
                ["python-sentinel", "-m", "adventure.server", "--save", "world.msgpack"],
            )
            with mock.patch.object(sys, "frozen", True, create=True):
                frozen_server = session._mode_command("server", "--save", "world.msgpack")
                frozen_client = session._mode_command("client", "--session", "session.json")
            self.assertEqual(frozen_server, [sys.executable, "server", "--save", "world.msgpack"])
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

    def test_managed_server_command_binds_all_interfaces(self) -> None:
        session = LocalGameSession(
            self.save_path,
            session_file=self.session_file,
            root=Path.cwd(),
            log_dir=Path(self.temp.name) / "logs",
        )
        command = session._server_command()
        self.assertIn("--save", command)
        self.assertIn(str(self.save_path), command)
        self.assertIn("--session-file", command)
        self.assertIn(str(self.session_file), command)
        host_index = command.index("--host")
        self.assertEqual(command[host_index + 1], "0.0.0.0")


def _structure_state(**overrides) -> dict:
    actor = {
        "actorId": "self",
        "kind": "human",
        "name": "Structure Tester",
        "x": 0,
        "y": 0,
        "steps": 0,
    }
    state = {
        "worldId": "structure-ui-world",
        "worldName": "结构解析测试世界",
        "generator": "terrain-v2",
        "seed": "structure-ui-seed",
        "revision": 3,
        "generatedChunks": 1,
        "lastViewGenerated": 0,
        "selfActorId": "self",
        "self": actor,
        "actors": [actor],
        "view": {
            "x0": -1,
            "y0": -1,
            "width": 3,
            "height": 3,
            "tiles": [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
        },
    }
    state.update(overrides)
    return state


class StructureParsingTests(unittest.TestCase):
    """RemoteWorld parses optional structure blocks without breaking views."""

    def setUp(self) -> None:
        self.remote = RemoteWorld.for_address("127.0.0.1:9")
        self.assertEqual(self.remote.structures, ())
        self.assertEqual(self.remote.structure_count, 0)

    def test_valid_structures_become_lightweight_blocks(self) -> None:
        self.remote._apply_state(
            _structure_state(
                structures=[
                    {"kind": "wall", "x": 1, "y": 2, "variant": 2},
                    {"kind": "floor", "x": -1, "y": 0, "variant": 3},
                    {"kind": "pillar", "x": 0, "y": 1, "variant": 1},
                    {"kind": "rubble", "x": 2, "y": 2, "variant": 0},
                ]
            )
        )
        self.assertIsInstance(self.remote.structures, tuple)
        self.assertEqual(self.remote.structure_count, 4)
        self.assertEqual(
            [
                (block.kind, block.x, block.y, block.variant)
                for block in self.remote.structures
            ],
            [
                ("wall", 1, 2, 2),
                ("floor", -1, 0, 3),
                ("pillar", 0, 1, 1),
                ("rubble", 2, 2, 0),
            ],
        )
        first = self.remote.structures[0]
        self.assertEqual(
            {name: getattr(first, name) for name in ("kind", "x", "y", "variant")},
            {"kind": "wall", "x": 1, "y": 2, "variant": 2},
        )
        self.assertEqual(self.remote._view["width"], 3)
        self.assertEqual(self.remote.actor_count, 1)

    def test_missing_or_malformed_structures_leave_an_empty_tuple(self) -> None:
        self.remote._apply_state(_structure_state())
        self.assertEqual(self.remote.structures, ())
        self.assertEqual(self.remote.structure_count, 0)
        self.assertEqual(self.remote.actor_count, 1)

        for bad in (None, "not-a-list", {"kind": "wall"}, 7):
            with self.subTest(bad=bad):
                self.remote._apply_state(_structure_state(structures=bad))
                self.assertEqual(self.remote.structures, ())
                self.assertEqual(self.remote.structure_count, 0)
                self.assertEqual(self.remote.actor_count, 1)

        mixed = [
            None,
            "bad",
            {},
            {"kind": "", "x": 1, "y": 2, "variant": 0},
            {"kind": "wall", "x": "1", "y": 2, "variant": 0},
            {"kind": "wall", "x": True, "y": 2, "variant": 0},
            {"kind": 4, "x": 1, "y": 2, "variant": 0},
            {"kind": "floor", "x": 1, "y": 2, "variant": "bad"},
            {"kind": "pillar", "x": 3, "y": 4, "variant": 1},
            {"kind": "rubble", "x": 5, "y": 6},
        ]
        self.remote._apply_state(_structure_state(structures=mixed))
        self.assertEqual(
            [
                (block.kind, block.x, block.y, block.variant)
                for block in self.remote.structures
            ],
            [
                ("floor", 1, 2, 0),
                ("pillar", 3, 4, 1),
                ("rubble", 5, 6, 0),
            ],
        )
        self.assertEqual(self.remote.structure_count, 3)
        self.remote._apply_state(_structure_state())
        self.assertEqual(self.remote.structures, ())
        self.assertEqual(self.remote.structure_count, 0)

    def test_fetch_map_still_returns_the_raw_structures_list(self) -> None:
        self.remote.actor_id = "self"
        self.remote._controller_token = "controller-token"
        raw = [{"kind": "wall", "x": 1, "y": 2, "variant": 2}]
        state = _structure_state(structures=raw)
        self.remote._request = lambda *args, **kwargs: {"state": state}
        fetched = self.remote.fetch_map(width=3, height=3)
        self.assertIs(fetched, state)
        self.assertIs(fetched["structures"], raw)
        self.assertEqual(self.remote.structures, ())
        self.assertEqual(self.remote.structure_count, 0)


if __name__ == "__main__":
    unittest.main()
