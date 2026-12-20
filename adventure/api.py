"""Loopback HTTP API exposed by the running Adventure game for AI tools."""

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
from urllib.parse import parse_qs, urlparse

from .world import (
    SaveError,
    World,
    WorldError,
)

APP_NAME = "yam-adventure"
API_VERSION = 2
API_CAPABILITIES = ("observe.compact", "observe.long-poll")
DEFAULT_SESSION_FILE = Path(__file__).resolve().parents[1] / "saves" / "session.json"
DEFAULT_VIEW_WIDTH = 21
DEFAULT_VIEW_HEIGHT = 11
DEFAULT_SPEECH_SECONDS = 8.0
MAX_BODY_BYTES = 16 * 1024
OBSERVE_MAX_WAIT_MS = 10_000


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
        # Keep the game console quiet; failures are returned over HTTP and
        # unexpected exceptions are printed by the handler itself.
        return

    # -------------------------------------------------------------- responses

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {
            "ok": False,
            "error": {"code": code, "message": message},
        })

    def _require_auth(self) -> bool:
        expected = f"Bearer {self.server.token}"
        provided = self.headers.get("Authorization", "")
        if not isinstance(provided, str) or not hmac.compare_digest(provided, expected):
            self._send_error_json(401, "UNAUTHORIZED", "Missing or invalid session token.")
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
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
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise _HttpError(400, "INVALID_JSON", "Request body must be valid JSON.") from error
        if not isinstance(payload, dict):
            raise _HttpError(400, "INVALID_BODY", "Request body must be a JSON object.")
        return payload

    # -------------------------------------------------------------- routes

    def do_GET(self) -> None:  # noqa: N802 - stdlib API name
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        if path == "/api/state":
            self._dispatch(self._state)
            return
        if path == "/api/observe":
            self._dispatch(self._observe)
            return
        self._send_error_json(404, "NOT_FOUND", "Unknown API path.")

    def do_POST(self) -> None:  # noqa: N802 - stdlib API name
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        if path not in ("/api/join", "/api/move", "/api/say"):
            self._send_error_json(404, "NOT_FOUND", "Unknown API path.")
            return
        self._dispatch(lambda: self._post_action(path))

    def _dispatch(self, action: Any) -> None:
        try:
            action()
        except BrokenPipeError:
            return
        except ConnectionResetError:
            return
        except _HttpError as error:
            self._send_error_json(error.status, error.code, error.message)
        except ValueError as error:
            self._send_error_json(400, "INVALID_REQUEST", str(error))
        except SaveError as error:
            self._send_error_json(500, "SAVE_ERROR", str(error))
        except WorldError as error:
            self._send_error_json(409, "GAME_ERROR", str(error))
        except Exception:  # noqa: BLE001 - keep the game alive on unexpected API errors
            traceback.print_exc()
            self._send_error_json(500, "INTERNAL_ERROR", "The game API could not complete the request.")

    def _state(self) -> None:
        state = self.server.world.api_snapshot(DEFAULT_VIEW_WIDTH, DEFAULT_VIEW_HEIGHT)
        self._send_json(200, {"ok": True, "state": state})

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

    def _observe(self) -> None:
        """Return a compact observation; optional query fields long-poll it."""
        query = parse_qs(urlparse(self.path).query)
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
        observation = world.observation_snapshot(radius)
        changed = since is None or observation["revision"] != since
        self._send_json(200, {
            "ok": True,
            "changed": changed,
            "observation": observation,
        })

    def _post_action(self, path: str) -> None:
        body = self._read_json_body()
        world: World = self.server.world
        if path == "/api/join":
            name = body.get("name")
            if name is not None and not isinstance(name, str):
                raise _HttpError(400, "INVALID_REQUEST", "name must be a string.")
            companion, created = world.join_companion(name)
            state = world.api_snapshot(DEFAULT_VIEW_WIDTH, DEFAULT_VIEW_HEIGHT)
            self._send_json(200, {
                "ok": True,
                "created": created,
                "companion": {
                    "name": companion.name,
                    "x": companion.x,
                    "y": companion.y,
                    "steps": companion.steps,
                },
                "state": state,
            })
            return
        if path == "/api/move":
            dx = body.get("dx")
            dy = body.get("dy")
            steps = body.get("steps", 1)
            result = world.move_companion(dx, dy, steps)
            state = world.api_snapshot(DEFAULT_VIEW_WIDTH, DEFAULT_VIEW_HEIGHT)
            self._send_json(200, {"ok": True, "result": result, "state": state})
            return
        if path == "/api/say":
            text = body.get("text")
            if not isinstance(text, str):
                raise _HttpError(400, "INVALID_REQUEST", "text must be a string.")
            world.set_companion_speech(text, DEFAULT_SPEECH_SECONDS)
            self._send_json(200, {"ok": True, "text": text.strip()})
            return
        raise _HttpError(404, "NOT_FOUND", "Unknown API path.")


class _AdventureHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(
        self,
        server_address: tuple[str, int],
        world_provider: Callable[[], World],
        token: str,
    ) -> None:
        self._world_provider = world_provider
        self.token = token
        super().__init__(server_address, _AdventureRequestHandler)

    @property
    def world(self) -> World:
        return self._world_provider()


class GameApiServer:
    """A loopback API guarded by a session token.

    The world may be a live provider. The desktop UI uses that to retarget the
    API when the player replaces the world with 新世界.
    """

    def __init__(
        self,
        world: World | Callable[[], World],
        session_file: str | Path = DEFAULT_SESSION_FILE,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self._world_source = world
        self.session_file = Path(session_file)
        self.host = host
        self.requested_port = port
        self.token = secrets.token_urlsafe(32)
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
        server = _AdventureHTTPServer((self.host, self.requested_port), lambda: self.world, self.token)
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
            "seed": self.world.seed,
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
