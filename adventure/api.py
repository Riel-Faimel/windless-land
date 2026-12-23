"""Loopback HTTP API for actors, controllers and world views."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .accounts import AccountError
from .actors import normalize_actor_id
from .controllers import (
    Controller,
    ControllerError,
    ControllerManager,
    DEFAULT_CONTROLLER_TTL_SECONDS,
)
from .paths import default_session_file
from .world import (
    CLIENT_VIEW_MAX_HEIGHT,
    CLIENT_VIEW_MAX_WIDTH,
    SaveError,
    World,
    WorldError,
)
from .wire import WIRE_CONTENT_TYPE, WireDecodeError, pack_wire, unpack_wire

APP_NAME = "yam-adventure"
API_VERSION = 5
API_CAPABILITIES = (
    "world.identity",
    "observe.compact",
    "observe.long-poll",
    "actor.view",
    "actor.commands",
    "controllers",
    "control.shutdown",
    "accounts",
    "accounts.resume",
    "accounts.heartbeat",
    "accounts.join-code",
)
DEFAULT_SESSION_FILE = default_session_file()
DEFAULT_VIEW_WIDTH = 21
DEFAULT_VIEW_HEIGHT = 11
OBSERVE_MAX_WAIT_MS = 10_000
MAX_BODY_BYTES = 16 * 1024
WORLD_HEADER = "X-Adventure-World"


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class _AdventureRequestHandler(BaseHTTPRequestHandler):
    server_version = "yam-adventure"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        return

    # -------------------------------------------------------------- responses

    def _send_wire(self, status: int, payload: dict[str, Any]) -> None:
        body = pack_wire(payload)
        self.send_response(status)
        self.send_header("Content-Type", WIRE_CONTENT_TYPE)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_wire(self, status: int, code: str, message: str) -> None:
        self._send_wire(status, {
            "ok": False,
            "error": {"code": code, "message": message},
        })

    def _discard_body(self) -> None:
        """Consume a request body before replying so closing is clean."""
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return
        try:
            length = int(raw_length)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            return
        self.rfile.read(length)

    def _read_wire_body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            length = 0
        else:
            try:
                length = int(raw_length)
            except ValueError as error:
                raise _HttpError(400, "INVALID_CONTENT_LENGTH", "Content-Length must be an integer.") from error
        if length < 0:
            raise _HttpError(400, "INVALID_CONTENT_LENGTH", "Content-Length must not be negative.")
        if length > MAX_BODY_BYTES:
            raise _HttpError(413, "BODY_TOO_LARGE", "Request body is too large.")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        content_type = self.headers.get("Content-Type")
        media_type = (
            content_type.split(";", 1)[0].strip().lower()
            if isinstance(content_type, str)
            else ""
        )
        if media_type != WIRE_CONTENT_TYPE:
            raise _HttpError(
                415,
                "UNSUPPORTED_MEDIA_TYPE",
                f"Content-Type must be {WIRE_CONTENT_TYPE} for a non-empty request body.",
            )
        try:
            payload = unpack_wire(raw)
        except WireDecodeError as error:
            raise _HttpError(400, "INVALID_MSGPACK", "Request body must be valid MessagePack.") from error
        if not isinstance(payload, dict):
            raise _HttpError(400, "INVALID_BODY", "Request body must be a MessagePack map.")
        return payload

    # -------------------------------------------------------------- authorization

    def _bearer_token(self) -> str:
        provided = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if isinstance(provided, str) and provided.startswith(prefix):
            return provided[len(prefix):]
        return ""

    def _authorize(
        self,
        *,
        allow_host: bool,
        allow_controller: bool,
    ) -> tuple[str, Controller | None] | None:
        token = self._bearer_token()
        if not token:
            self._reject(401, "UNAUTHORIZED", "Missing session or controller token.")
            return None
        if allow_host and hmac.compare_digest(token, self.server.token):
            return ("host", None)
        controller = self.server.controllers.resolve(token)
        if controller is not None:
            world = self.server.world
            world.expire_account_presence()
            if world.is_account_actor(controller.actor_id):
                path = urlparse(self.path).path
                if world.is_actor_hidden(controller.actor_id):
                    if path not in (
                        "/api/accounts/heartbeat",
                        "/api/accounts/logout",
                    ):
                        self._reject(
                            409,
                            "ACCOUNT_OFFLINE",
                            "Account actor is offline; login, resume, or heartbeat first.",
                        )
                        return None
                else:
                    world.touch_account_presence(controller.actor_id)
            if allow_controller:
                return ("controller", controller)
            self._reject(403, "FORBIDDEN", "This route requires the host session token.")
            return None
        if hmac.compare_digest(token, self.server.token):
            self._reject(403, "FORBIDDEN", "This route requires a controller token.")
            return None
        self._reject(401, "UNAUTHORIZED", "Missing or invalid token.")
        return None

    def _reject(self, status: int, code: str, message: str) -> None:
        if self.command == "POST":
            self._discard_body()
        self._send_error_wire(status, code, message)

    def _require_world(self) -> bool:
        expected = self.headers.get(WORLD_HEADER)
        if expected is None:
            return True
        world = self.server.world
        if expected == world.world_id:
            return True
        if self.command == "POST":
            self._discard_body()
        message = (
            f"This server is running world {world.name!r} ({world.world_id}), "
            f"but the request is bound to world {expected!r}. "
            "Call adventure_join to bind the currently running world."
        )
        self._send_wire(409, {
            "ok": False,
            "error": {
                "code": "WORLD_MISMATCH",
                "message": message,
                "currentWorldId": world.world_id,
                "currentWorldName": world.name,
            },
        })
        return False

    # -------------------------------------------------------------- routing

    def do_GET(self) -> None:  # noqa: N802 - stdlib API name
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/api/world":
            principal = self._authorize(allow_host=True, allow_controller=True)
            if principal is None or not self._require_world():
                return
            self._dispatch(self._world)
            return
        if parsed.path == "/api/world/ecology":
            principal = self._authorize(allow_host=True, allow_controller=True)
            if principal is None or not self._require_world():
                return
            self._dispatch(self._ecology_debug)
            return
        if parsed.path == "/api/world/view":
            principal = self._authorize(allow_host=True, allow_controller=True)
            if principal is None or not self._require_world():
                return
            self._dispatch(lambda: self._view(query, principal))
            return
        if parsed.path == "/api/world/observe":
            principal = self._authorize(allow_host=True, allow_controller=True)
            if principal is None or not self._require_world():
                return
            self._dispatch(lambda: self._observe(query, principal))
            return
        principal = self._authorize(allow_host=True, allow_controller=True)
        if principal is None or not self._require_world():
            return
        self._send_error_wire(404, "NOT_FOUND", "Unknown API path.")

    def do_POST(self) -> None:  # noqa: N802 - stdlib API name
        path = urlparse(self.path).path
        command_actor_id = _command_actor_id(path)
        if path in (
            "/api/accounts/register",
            "/api/accounts/login",
            "/api/accounts/resume",
        ):
            if not self._require_world():
                return
            self._dispatch(lambda: self._account_public(path))
            return
        if path in ("/api/accounts/logout", "/api/accounts/heartbeat"):
            principal = self._authorize(allow_host=False, allow_controller=True)
            if principal is None or not self._require_world():
                return
            controller = principal[1]
            if controller is None:
                self._reject(403, "ACCOUNT_REQUIRED", "A controller token is required.")
                return
            self._dispatch(lambda: self._account_controller(path, controller))
            return
        if path == "/api/controllers":
            principal = self._authorize(allow_host=True, allow_controller=False)
            if principal is None or not self._require_world():
                return
            self._dispatch(self._claim_controller)
            return
        if path == "/api/controllers/release":
            principal = self._authorize(allow_host=False, allow_controller=True)
            if principal is None or not self._require_world():
                return
            self._dispatch(lambda: self._release_controller(principal))
            return
        if path == "/api/shutdown":
            principal = self._authorize(allow_host=True, allow_controller=False)
            if principal is None or not self._require_world():
                return
            self._dispatch(self._shutdown)
            return
        if command_actor_id is not None:
            principal = self._authorize(allow_host=False, allow_controller=True)
            if principal is None or not self._require_world():
                return
            if principal[1] is None or principal[1].actor_id != command_actor_id:
                self._reject(403, "FORBIDDEN", "A controller may command only its own actor.")
                return
            self._dispatch(lambda: self._command(command_actor_id))
            return
        principal = self._authorize(allow_host=True, allow_controller=True)
        if principal is None or not self._require_world():
            return
        self._reject(404, "NOT_FOUND", "Unknown API path.")

    def _dispatch(self, action: Any) -> None:
        try:
            action()
        except BrokenPipeError:
            return
        except ConnectionResetError:
            return
        except _HttpError as error:
            self._send_error_wire(error.status, error.code, error.message)
        except ControllerError as error:
            self._send_error_wire(error.status, error.code, error.message)
        except AccountError as error:
            self._send_error_wire(error.status, error.code, error.message)
        except ValueError as error:
            self._send_error_wire(400, "INVALID_REQUEST", str(error))
        except SaveError as error:
            self._send_error_wire(500, "SAVE_ERROR", str(error))
        except WorldError as error:
            self._send_error_wire(409, "GAME_ERROR", str(error))
        except Exception:  # noqa: BLE001 - keep the game alive on unexpected API errors
            traceback.print_exc()
            self._send_error_wire(500, "INTERNAL_ERROR", "The game API could not complete the request.")

    # -------------------------------------------------------------- helpers

    def _query_integer(
        self,
        query: dict[str, list[str]],
        name: str,
        default: int,
        minimum: int,
        maximum: int | None = None,
    ) -> int:
        values = query.get(name)
        if not values:
            return default
        if len(values) != 1:
            raise _HttpError(400, "INVALID_QUERY", f"{name} must be provided once.")
        try:
            value = int(values[0])
        except ValueError as error:
            raise _HttpError(400, "INVALID_QUERY", f"{name} must be an integer.") from error
        if value < minimum or (maximum is not None and value > maximum):
            range_text = f"at least {minimum}" if maximum is None else f"between {minimum} and {maximum}"
            raise _HttpError(400, "INVALID_QUERY", f"{name} must be {range_text}.")
        return value

    def _query_actor_id(self, query: dict[str, list[str]]) -> str:
        values = query.get("center")
        if not values or len(values) != 1:
            raise _HttpError(400, "INVALID_QUERY", "center must be provided exactly once.")
        try:
            return normalize_actor_id(values[0])
        except ValueError as error:
            raise _HttpError(400, "INVALID_QUERY", str(error)) from error

    @staticmethod
    def _principal_actor(principal: tuple[str, Controller | None]) -> Controller | None:
        return principal[1] if principal[0] == "controller" else None

    # -------------------------------------------------------------- read routes

    def _world(self) -> None:
        self._send_wire(200, {"ok": True, "world": self.server.world.world_snapshot()})

    def _ecology_debug(self) -> None:
        """Read-only ecology diagnostics; does not register interest or tick."""
        self._send_wire(
            200,
            {"ok": True, "ecology": self.server.world.ecology.debug_summary()},
        )

    def _view(
        self,
        query: dict[str, list[str]],
        principal: tuple[str, Controller | None],
    ) -> None:
        center_id = self._query_actor_id(query)
        controller = self._principal_actor(principal)
        if controller is not None and controller.actor_id != center_id:
            raise _HttpError(403, "FORBIDDEN", "A controller may view only its own actor.")
        width = self._query_integer(query, "width", DEFAULT_VIEW_WIDTH, 1, CLIENT_VIEW_MAX_WIDTH)
        height = self._query_integer(query, "height", DEFAULT_VIEW_HEIGHT, 1, CLIENT_VIEW_MAX_HEIGHT)
        world = self.server.world
        if world.visible_actor(center_id) is None:
            raise _HttpError(404, "ACTOR_NOT_FOUND", f"Unknown actor {center_id!r}.")
        state = world.view_snapshot(center_id, width, height)
        self._send_wire(200, {"ok": True, "state": state})

    def _observe(
        self,
        query: dict[str, list[str]],
        principal: tuple[str, Controller | None],
    ) -> None:
        center_id = self._query_actor_id(query)
        controller = self._principal_actor(principal)
        if controller is not None and controller.actor_id != center_id:
            raise _HttpError(403, "FORBIDDEN", "A controller may observe only its own actor.")
        radius = self._query_integer(query, "radius", 2, 1, 8)
        wait_ms = self._query_integer(query, "waitMs", 0, 0, OBSERVE_MAX_WAIT_MS)
        since_values = query.get("since")
        since: int | None = None
        if since_values:
            if len(since_values) != 1:
                raise _HttpError(400, "INVALID_QUERY", "since must be provided once.")
            try:
                since = int(since_values[0])
            except ValueError as error:
                raise _HttpError(400, "INVALID_QUERY", "since must be an integer.") from error
            if since < 0:
                raise _HttpError(400, "INVALID_QUERY", "since must not be negative.")
        if since is not None and wait_ms > 0:
            self.server.world.wait_for_revision_change(since, wait_ms / 1000.0)
        world = self.server.world
        observation = world.observation_snapshot(center_id, radius)
        changed = since is None or observation["revision"] != since
        self._send_wire(200, {
            "ok": True,
            "changed": changed,
            "observation": observation,
        })

    # -------------------------------------------------------------- command routes

    def _claim_controller(self) -> None:
        body = self._read_wire_body()
        allowed = {"kind", "name", "actorId", "reuse", "spawnNearActorId", "rename", "force"}
        unknown = set(body) - allowed
        if unknown:
            raise _HttpError(400, "INVALID_REQUEST", f"Unknown controller fields: {', '.join(sorted(unknown))}")
        kind = body.get("kind")
        if not isinstance(kind, str):
            raise _HttpError(400, "INVALID_REQUEST", "kind must be a string.")
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise _HttpError(400, "INVALID_REQUEST", "name must be a string.")
        actor_id = body.get("actorId")
        if actor_id is not None and not isinstance(actor_id, str):
            raise _HttpError(400, "INVALID_REQUEST", "actorId must be a string.")
        reuse = body.get("reuse", False)
        spawn_near = body.get("spawnNearActorId")
        rename = body.get("rename", False)
        force = body.get("force", False)
        for label, value in (
            ("reuse", reuse),
            ("rename", rename),
            ("force", force),
        ):
            if not isinstance(value, bool):
                raise _HttpError(400, "INVALID_REQUEST", f"{label} must be a boolean.")
        if spawn_near is not None and not isinstance(spawn_near, str):
            raise _HttpError(400, "INVALID_REQUEST", "spawnNearActorId must be a string.")
        outcome = self.server.controllers.claim(
            kind,
            name=name,
            actor_id=actor_id,
            reuse=reuse,
            spawn_near_actor_id=spawn_near,
            rename=rename,
            force=force,
        )
        world = self.server.world
        self._send_wire(200, {
            "ok": True,
            "controllerId": outcome.controller.controller_id,
            "token": outcome.controller.token,
            "actor": outcome.actor.to_dict(),
            "created": outcome.created,
            "reclaimed": outcome.reclaimed,
            "worldId": world.world_id,
            "worldName": world.name,
            "generator": world.generator_id,
            "revision": world.revision,
        })

    def _account_response(
        self,
        account: Any,
        outcome: Any,
        resume_token: str,
        actor: Any,
        *,
        created: bool = False,
    ) -> dict[str, Any]:
        world = self.server.world
        return {
            "ok": True,
            "apiVersion": API_VERSION,
            "token": outcome.controller.token,
            "controllerId": outcome.controller.controller_id,
            "resumeToken": resume_token,
            "resumeRevision": account.resume_revision,
            "actor": world._actor_payload(actor),
            "created": created,
            "reclaimed": outcome.reclaimed,
            "worldId": world.world_id,
            "worldName": world.name,
            "generator": world.generator_id,
            "seed": world.seed,
            "revision": world.revision,
        }

    def _account_public(self, path: str) -> None:
        body = self._read_wire_body()
        world = self.server.world
        if path == "/api/accounts/register":
            allowed = {"joinCode", "name", "password", "kind"}
            unknown = set(body) - allowed
            if unknown:
                raise _HttpError(
                    400,
                    "INVALID_REQUEST",
                    f"Unknown account fields: {', '.join(sorted(unknown))}",
                )
            missing = sorted(allowed - set(body))
            if missing:
                raise _HttpError(
                    400,
                    "INVALID_REQUEST",
                    f"account fields missing: {', '.join(missing)}",
                )
            join_code = body.get("joinCode")
            if not isinstance(join_code, str) or not hmac.compare_digest(
                join_code, self.server.join_code
            ):
                raise _HttpError(
                    403,
                    "INVALID_JOIN_CODE",
                    "The join code is invalid for this server.",
                )
            account, resume_token, actor = world.register_account(
                body.get("name"), body.get("password"), body.get("kind")
            )
            outcome = self.server.controllers.claim_account(
                actor.actor_id, account.kind
            )
            _account, actor, _restored, _generated = world.heartbeat_account(
                actor.actor_id
            )
            self._send_wire(
                201,
                self._account_response(
                    account, outcome, resume_token, actor, created=True
                ),
            )
            return
        if path == "/api/accounts/login":
            allowed = {"name", "password"}
            unknown = set(body) - allowed
            if unknown:
                raise _HttpError(
                    400,
                    "INVALID_REQUEST",
                    f"Unknown account fields: {', '.join(sorted(unknown))}",
                )
            missing = sorted(allowed - set(body))
            if missing:
                raise _HttpError(
                    400,
                    "INVALID_REQUEST",
                    f"account fields missing: {', '.join(missing)}",
                )
            account, resume_token, actor, _restored = world.login_account(
                body.get("name"), body.get("password")
            )
            outcome = self.server.controllers.claim_account(
                actor.actor_id, account.kind
            )
            self._send_wire(
                200, self._account_response(account, outcome, resume_token, actor)
            )
            return
        if path == "/api/accounts/resume":
            allowed = {"resumeToken"}
            unknown = set(body) - allowed
            if unknown:
                raise _HttpError(
                    400,
                    "INVALID_REQUEST",
                    f"Unknown account fields: {', '.join(sorted(unknown))}",
                )
            token = body.get("resumeToken")
            if not isinstance(token, str) or not token:
                raise _HttpError(
                    401, "INVALID_RESUME_TOKEN", "Resume token is missing or invalid."
                )
            account, resume_token, actor, _restored = world.resume_account(token)
            outcome = self.server.controllers.claim_account(
                actor.actor_id, account.kind
            )
            self._send_wire(
                200, self._account_response(account, outcome, resume_token, actor)
            )
            return
        raise _HttpError(404, "NOT_FOUND", "Unknown account path.")

    def _account_controller(self, path: str, controller: Controller) -> None:
        self._read_wire_body()
        world = self.server.world
        if path == "/api/accounts/logout":
            account = world.account_for_actor(controller.actor_id)
            if account is None:
                raise _HttpError(
                    403,
                    "ACCOUNT_REQUIRED",
                    "A controller for an account actor is required.",
                )
            world.logout_account(controller.actor_id)
            self.server.controllers.release_actor(controller.actor_id)
            self._send_wire(
                200,
                {
                    "ok": True,
                    "loggedOut": True,
                    "actorId": controller.actor_id,
                    "resumeRevision": account.resume_revision,
                },
            )
            return
        if path == "/api/accounts/heartbeat":
            account, actor, restored, generated = world.heartbeat_account(
                controller.actor_id
            )
            self._send_wire(
                200,
                {
                    "ok": True,
                    "heartbeat": True,
                    "actorId": actor.actor_id,
                    "actor": world._actor_payload(actor),
                    "restored": restored,
                    "generated": generated,
                    "resumeRevision": account.resume_revision,
                    "revision": world.revision,
                },
            )
            return
        raise _HttpError(404, "NOT_FOUND", "Unknown account path.")

    def _release_controller(self, principal: tuple[str, Controller | None]) -> None:
        self._read_wire_body()
        controller = self._principal_actor(principal)
        if controller is None:
            raise _HttpError(403, "FORBIDDEN", "A controller token is required.")
        self.server.controllers.release(controller.token)
        self._send_wire(200, {"ok": True, "released": True})

    def _command(self, actor_id: str) -> None:
        body = self._read_wire_body()
        result = self.server.world.apply_command(actor_id, body)
        self._send_wire(200, {"ok": True, **result})

    def _shutdown(self) -> None:
        self._read_wire_body()
        callback = self.server.shutdown_callback
        if callback is None:
            raise _HttpError(404, "NOT_FOUND", "This server does not allow remote shutdown.")
        self._send_wire(200, {"ok": True, "shuttingDown": True})
        callback()


def _command_actor_id(path: str) -> str | None:
    prefix = "/api/actors/"
    suffix = "/commands"
    if not path.startswith(prefix) or not path.endswith(suffix):
        return None
    segment = path[len(prefix):-len(suffix)]
    if segment == "" or "/" in segment:
        return None
    try:
        return normalize_actor_id(unquote(segment))
    except ValueError:
        return None


class _AdventureHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(
        self,
        server_address: tuple[str, int],
        world_provider: Callable[[], World],
        token: str,
        controllers: ControllerManager,
        join_code: str,
        shutdown_callback: Callable[[], None] | None = None,
    ) -> None:
        self._world_provider = world_provider
        self.token = token
        self.controllers = controllers
        self.join_code = join_code
        self.shutdown_callback = shutdown_callback
        super().__init__(server_address, _AdventureRequestHandler)

    @property
    def world(self) -> World:
        return self._world_provider()


class GameApiServer:
    """Loopback HTTP API for the current world and its controllers.

    The session file's ``token`` is the host credential used by the manager,
    local client startup and the plugin's read-only watcher. Actor-scoped
    clients and agents claim controllers through ``POST /api/controllers`` and
    use the returned controller token for reads and commands.
    """

    def __init__(
        self,
        world: World | Callable[[], World],
        session_file: str | Path = DEFAULT_SESSION_FILE,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        shutdown_callback: Callable[[], None] | None = None,
        controller_ttl_seconds: float = DEFAULT_CONTROLLER_TTL_SECONDS,
        join_code: str | None = None,
        presence_grace_seconds: float | None = None,
    ) -> None:
        self._world_source = world
        self.session_file = Path(session_file)
        self.host = host
        self.requested_port = port
        self.shutdown_callback = shutdown_callback
        if join_code is None:
            self.join_code = secrets.token_urlsafe(12)
        elif isinstance(join_code, str) and join_code.strip() != "":
            self.join_code = join_code
        else:
            raise ValueError("join_code must be a non-empty string or None")
        if presence_grace_seconds is not None:
            if (
                isinstance(presence_grace_seconds, bool)
                or not isinstance(presence_grace_seconds, (int, float))
                or float(presence_grace_seconds) <= 0.0
            ):
                raise ValueError("presence_grace_seconds must be a positive number")
            self.world.account_grace_seconds = float(presence_grace_seconds)
        self.token = secrets.token_urlsafe(32)
        self.controllers = ControllerManager(
            lambda: self.world,
            ttl_seconds=controller_ttl_seconds,
        )
        self._server: _AdventureHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int | None = None
        self.started_at: float | None = None

    @property
    def world(self) -> World:
        source = self._world_source
        return source() if callable(source) else source

    def start(self) -> None:
        if self._server is not None:
            return
        if not (0 <= self.requested_port <= 65535):
            raise ValueError("port must be between 0 and 65535")
        server = _AdventureHTTPServer(
            (self.host, self.requested_port),
            lambda: self.world,
            self.token,
            self.controllers,
            self.join_code,
            self.shutdown_callback,
        )
        self._server = server
        self.port = int(server.server_address[1])
        self.started_at = time.time()
        self._thread = threading.Thread(target=server.serve_forever, name="adventure-api", daemon=True)
        self._thread.start()
        try:
            self._write_session_file()
        except BaseException:
            self._stop_server()
            raise

    def stop(self) -> None:
        self._stop_server()

    def _stop_server(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            finally:
                server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._remove_session_file()
        self.port = None

    def _write_session_file(self) -> None:
        payload = {
            "app": APP_NAME,
            "apiVersion": API_VERSION,
            "capabilities": list(API_CAPABILITIES),
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "pid": os.getpid(),
            "startedAt": self.started_at,
            "savePath": str(self.world.save_path),
            "worldId": self.world.world_id,
            "worldName": self.world.name,
            "generator": self.world.generator_id,
            "seed": self.world.seed,
            "controllerTtlSeconds": self.controllers.ttl_seconds,
            "joinCode": self.join_code,
            "presenceGraceSeconds": self.world.account_grace_seconds,
        }
        temp_path = self.session_file.with_name(self.session_file.name + f".{os.getpid()}.tmp")
        try:
            self.session_file.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp_path, self.session_file)
            try:
                self.session_file.chmod(0o600)
            except OSError:
                pass
        except OSError:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _remove_session_file(self) -> None:
        try:
            payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if payload.get("app") != APP_NAME:
            return
        if payload.get("token") != self.token or payload.get("pid") != os.getpid():
            return
        try:
            self.session_file.unlink(missing_ok=True)
        except OSError:
            pass
