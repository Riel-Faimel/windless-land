"""Remote game client and the process entry point for the desktop window.

The client process never opens a ``World`` or writes a save file. It claims a
human controller, then renders a view centered on its actor and sends generic
actor commands. The AI plugin uses the same controller and command endpoints.

The optional top-level ``solar`` payload is parsed into ``RemoteWorld.solar``
and resampled per column for the UI; it is derived request data, never saved.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .api import API_VERSION, APP_NAME, DEFAULT_SESSION_FILE
from .errors import WorldError
from .inventory import empty_inventory, normalize_inventory
from .solar import SolarSnapshot
from .terrain import AppearanceError, get_generator_appearance
from .wire import WIRE_CONTENT_TYPE, WireDecodeError, pack_wire, unpack_wire

#: Default HTTP timeout.  Slow terrain generation can take many seconds, so
#: avoid treating a normal cold-tile build as a broken connection.  The desktop
#: client performs its requests on a worker thread and therefore can afford
#: this generous timeout without freezing the UI.
DEFAULT_TIMEOUT_SECONDS = 30.0
VIEW_MARGIN = 2
ACCOUNT_ERROR_TEXT = {
    "INVALID_JOIN_CODE": "加入码无效，请向世界管理员确认。",
    "ACCOUNT_EXISTS": "该昵称已被注册；请直接登录或换一个昵称。",
    "INVALID_CREDENTIALS": "昵称或密码错误。",
    "INVALID_RESUME_TOKEN": "保存的登录凭据已失效，请重新登录。",
    "ACCOUNT_REQUIRED": "该角色没有账号；账号操作需要账号角色。",
    "ACCOUNT_OFFLINE": "账号角色当前离线，请重新登录或恢复。",
    "UNAUTHORIZED": "登录凭据无效或已过期，请重新登录。",
    "API_VERSION_MISMATCH": "服务器协议版本不兼容，请更新客户端。",
}


def account_error_text(error: BaseException) -> str:
    """Return a player-readable message for account/transport failures."""
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in ACCOUNT_ERROR_TEXT:
        return ACCOUNT_ERROR_TEXT[code]
    return str(error) or error.__class__.__name__


def parse_server_address(address: str) -> tuple[str, int]:
    """Parse a ``host:port`` (or ``http://host:port``) remote server address."""
    if not isinstance(address, str):
        raise ValueError("服务器地址格式应为 host:port")
    text = address.strip()
    if not text:
        raise ValueError("请输入服务器地址（host:port）")
    parsed = urlsplit(text if "://" in text else f"//{text}")
    host = parsed.hostname
    port = parsed.port
    if not host:
        raise ValueError("服务器地址缺少主机名（host:port）")
    if port is None or not 1 <= port <= 65535:
        raise ValueError("服务器地址需要有效端口（host:port）")
    return host, port


#: Largest viewport the existing /api/world/view route accepts (no new route).
MAP_VIEW_MAX_WIDTH = 161
MAP_VIEW_MAX_HEIGHT = 101


class RemoteWorldError(WorldError):
    """A connection or protocol failure while talking to the game server."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_file: Path
    host: str
    port: int
    token: str
    save_path: str
    world_id: str
    world_name: str
    generator: str
    seed: str
    join_code: str = ""
    presence_grace_seconds: float = 30.0


MAX_CHAT_MESSAGES = 50


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """One read-only public chat message parsed from a view state.

    ``id`` keeps the server's scalar value, while the JSON field ``actorId`` is
    exposed as the same snake_case naming used by the other client objects.
    """

    id: int | str
    at: float
    actor_id: str
    name: str
    kind: str
    text: str
    x: int
    y: int

    @property
    def message_id(self) -> int | str:
        return self.id


def _parse_chat_messages(raw: object) -> tuple[ChatMessage, ...]:
    """Parse ``state["chat"]`` defensively, keeping the newest 50 valid items.

    Chat is a convenience layer: a missing field (older servers), wrong
    container types, or malformed individual entries must never invalidate the
    rest of the world view.
    """
    if not isinstance(raw, list):
        return ()
    messages: list[ChatMessage] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        message_id = item.get("id")
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, (int, str))
            or message_id == ""
        ):
            continue
        raw_at = item.get("at")
        if isinstance(raw_at, bool) or not isinstance(raw_at, (int, float)):
            continue
        try:
            at_value = float(raw_at)
        except (OverflowError, ValueError):
            continue
        if not math.isfinite(at_value):
            continue
        actor_id = item.get("actorId")
        if not isinstance(actor_id, str) or actor_id == "":
            continue
        text = item.get("text")
        if not isinstance(text, str) or text.strip() == "":
            continue
        name = item.get("name")
        if not isinstance(name, str) or name.strip() == "":
            name = actor_id
        kind = item.get("kind")
        if not isinstance(kind, str):
            kind = ""
        raw_x, raw_y = item.get("x"), item.get("y")
        if (
            isinstance(raw_x, bool)
            or isinstance(raw_y, bool)
            or not isinstance(raw_x, int)
            or not isinstance(raw_y, int)
        ):
            continue
        messages.append(
            ChatMessage(
                id=message_id,
                at=at_value,
                actor_id=actor_id,
                name=name,
                kind=kind,
                text=text,
                x=raw_x,
                y=raw_y,
            )
        )
    if len(messages) > MAX_CHAT_MESSAGES:
        messages = messages[-MAX_CHAT_MESSAGES:]
    return tuple(messages)


def _parse_structure_blocks(raw: object) -> tuple[SimpleNamespace, ...]:
    """Parse optional ``state["structures"]`` best-effort.

    Structure blocks are a display concern: older servers omit the field, and
    a wrong container or malformed individual entries must never invalidate
    the rest of the view.  Each kept block mirrors the compact wire fields
    (``kind``, ``x``, ``y``, ``variant``) as a lightweight namespace.
    """
    if not isinstance(raw, list):
        return ()
    blocks: list[SimpleNamespace] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if not isinstance(kind, str) or kind == "":
            continue
        raw_x, raw_y = item.get("x"), item.get("y")
        if (
            isinstance(raw_x, bool)
            or isinstance(raw_y, bool)
            or not isinstance(raw_x, int)
            or not isinstance(raw_y, int)
        ):
            continue
        raw_variant = item.get("variant", 0)
        if (
            isinstance(raw_variant, bool)
            or not isinstance(raw_variant, int)
            or raw_variant < 0
        ):
            raw_variant = 0
        blocks.append(
            SimpleNamespace(kind=kind, x=raw_x, y=raw_y, variant=raw_variant)
        )
    return tuple(blocks)


_BODY_NEED_KEYS = (
    "hydration",
    "nutrition",
    "bodyTemperatureC",
    "energy",
    "morale",
)


def _parse_body(raw: object) -> SimpleNamespace | None:
    """Parse the optional public ``body`` payload, never raising.

    The server deliberately exposes only needs, conditions and readable
    symptoms (never the hidden health aggregate).  Older servers omit the
    field and observation snapshots may carry ``None`` when there is no
    center actor, so ``None`` is a normal value here.  Individual malformed
    needs become ``None`` and malformed condition entries are skipped rather
    than invalidating the whole view.
    """
    if not isinstance(raw, dict):
        return None
    raw_needs = raw.get("needs")
    needs: dict[str, float | None] = {}
    for key in _BODY_NEED_KEYS:
        value = raw_needs.get(key) if isinstance(raw_needs, dict) else None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
        ):
            needs[key] = None
            continue
        try:
            number = float(value)
        except (OverflowError, ValueError):
            needs[key] = None
            continue
        needs[key] = number if math.isfinite(number) else None
    conditions: list[SimpleNamespace] = []
    raw_conditions = raw.get("conditions")
    if isinstance(raw_conditions, (list, tuple)):
        for item in raw_conditions:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if not isinstance(key, str) or key == "":
                continue
            name = item.get("name")
            if not isinstance(name, str) or name == "":
                name = key
            phase = item.get("phase")
            conditions.append(
                SimpleNamespace(
                    key=key,
                    name=name,
                    phase=phase if isinstance(phase, str) else "",
                )
            )
    symptoms: list[str] = []
    raw_symptoms = raw.get("symptoms")
    if isinstance(raw_symptoms, (list, tuple)):
        for symptom in raw_symptoms:
            if isinstance(symptom, str) and symptom.strip() != "":
                symptoms.append(symptom)
    return SimpleNamespace(
        needs=needs,
        conditions=tuple(conditions),
        symptoms=tuple(symptoms),
    )


def _parse_campfires(raw: object) -> tuple[SimpleNamespace, ...]:
    """Parse visible lit campfires best-effort, skipping malformed entries."""
    if not isinstance(raw, (list, tuple)):
        return ()
    campfires: list[SimpleNamespace] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        campfire_id = item.get("id")
        if not isinstance(campfire_id, str) or campfire_id.strip() == "":
            continue
        x, y = item.get("x"), item.get("y")
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, int)
            or not isinstance(y, int)
        ):
            continue
        raw_expires = item.get("expiresAt")
        expires_at: float | None = None
        if (
            not isinstance(raw_expires, bool)
            and isinstance(raw_expires, (int, float))
        ):
            try:
                number = float(raw_expires)
            except (OverflowError, ValueError):
                number = None
            if number is not None and math.isfinite(number):
                expires_at = number
        campfires.append(
            SimpleNamespace(
                campfire_id=campfire_id,
                x=x,
                y=y,
                expires_at=expires_at,
            )
        )
    return tuple(campfires)


def _parse_sleep_quality(raw: object) -> float | None:
    """Parse the optional public ``sleepQuality`` (0..1) without raising.

    The server only reports a quality while the actor is sleeping and uses
    ``None`` otherwise.  Missing, non-numeric, non-finite or out-of-range
    values are treated as unavailable rather than failing the whole view.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        return None
    return value


def _parse_sleep_elapsed(raw: object) -> float:
    """Parse the optional public ``sleepElapsed`` (game hours) safely.

    Missing, non-numeric, non-finite or negative values fall back to ``0.0``
    so a partial/legacy payload never breaks the view or observation.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    try:
        value = float(raw)
    except (OverflowError, ValueError):
        return 0.0
    if not math.isfinite(value) or value < 0.0:
        return 0.0
    return value


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    """Immutable credentials used by the background client transport."""

    base_url: str
    world_id: str
    host_token: str
    controller_token: str
    actor_id: str
    timeout: float


def _request_wire(
    base_url: str,
    opener: urllib.request.OpenerDirector,
    method: str,
    path: str,
    *,
    token: str,
    world_id: str | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Perform one binary MessagePack request and return its decoded envelope."""
    headers = {"Accept": WIRE_CONTENT_TYPE}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if world_id:
        headers["X-Adventure-World"] = world_id
    data = None
    if body is not None:
        data = pack_wire(body)
        headers["Content-Type"] = WIRE_CONTENT_TYPE
    request = urllib.request.Request(
        base_url + path,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        message = f"服务端返回 HTTP {error.code}。"
        code = None
        try:
            payload = unpack_wire(error.read())
            if isinstance(payload, dict):
                info = payload.get("error")
                if isinstance(info, dict):
                    message = info.get("message") or message
                    code = info.get("code")
        except (OSError, WireDecodeError, ValueError, TypeError, AttributeError):
            pass
        raise RemoteWorldError(message, code=code, status=error.code) from error
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise RemoteWorldError(
            f"无法连接冒险世界服务端 {base_url}：{error}"
        ) from error
    try:
        payload = unpack_wire(raw)
    except WireDecodeError as error:
        raise RemoteWorldError("服务端返回了无效的 MessagePack。") from error
    if not isinstance(payload, dict):
        raise RemoteWorldError("服务端返回了无效的响应。")
    if payload.get("ok") is not True:
        info = payload.get("error")
        message = info.get("message") if isinstance(info, dict) else None
        code = info.get("code") if isinstance(info, dict) else None
        raise RemoteWorldError(
            message or "服务端拒绝了请求。",
            code=code if isinstance(code, str) else None,
        )
    return payload


def read_session(session_file: str | Path = DEFAULT_SESSION_FILE) -> SessionInfo:
    """Read and validate the server discovery file written by the server."""
    path = Path(session_file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise RemoteWorldError(
            f"没有找到运行中的冒险世界服务端（会话文件 {path}）。"
            "请先在管理界面启动世界，或运行 python -m adventure.server。"
        ) from error
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise RemoteWorldError(f"服务端会话文件不是有效的 JSON：{path}") from error
    if not isinstance(payload, dict) or payload.get("app") != APP_NAME:
        raise RemoteWorldError(f"会话文件不属于冒险世界服务端：{path}")
    if payload.get("apiVersion") != API_VERSION:
        raise RemoteWorldError(
            f"服务端 API 版本不受支持：{payload.get('apiVersion')!r}（客户端需要 {API_VERSION}）。"
        )
    host = payload.get("host")
    port = payload.get("port")
    token = payload.get("token")
    if not isinstance(host, str) or not host:
        raise RemoteWorldError("服务端会话文件缺少 host。")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RemoteWorldError("服务端会话文件中的 port 无效。")
    if not isinstance(token, str) or token == "":
        raise RemoteWorldError("服务端会话文件缺少 token。")
    save_path = payload.get("savePath")
    seed = payload.get("seed")
    world_id = payload.get("worldId")
    world_name = payload.get("worldName")
    generator = payload.get("generator")
    join_code = payload.get("joinCode")
    if not isinstance(join_code, str):
        join_code = ""
    raw_grace = payload.get("presenceGraceSeconds")
    if (
        isinstance(raw_grace, bool)
        or not isinstance(raw_grace, (int, float))
        or raw_grace < 0
    ):
        presence_grace_seconds = 30.0
    else:
        presence_grace_seconds = float(raw_grace)
    for label, value in (
        ("savePath", save_path),
        ("seed", seed),
        ("worldId", world_id),
        ("worldName", world_name),
        ("generator", generator),
    ):
        if not isinstance(value, str) or value == "":
            raise RemoteWorldError(f"服务端会话文件缺少 {label}。")
    return SessionInfo(
        session_file=path,
        host=host,
        port=port,
        token=token,
        save_path=save_path,
        world_id=world_id,
        world_name=world_name,
        generator=generator,
        seed=seed,
        join_code=join_code,
        presence_grace_seconds=presence_grace_seconds,
    )


class RemoteWorld:
    """Client-side actor-scoped proxy for a world owned by another process."""

    def __init__(
        self,
        session_file: str | Path = DEFAULT_SESSION_FILE,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        address: str | None = None,
    ) -> None:
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if address is not None:
            host, port = parse_server_address(address)
            if host in ("0.0.0.0", "::", "[::]"):
                host = "127.0.0.1"
            self.session_file = Path()
            self._session = SessionInfo(
                session_file=Path(),
                host=host,
                port=port,
                token="",
                save_path="",
                world_id="",
                world_name="",
                generator="",
                seed="",
            )
            self.base_url = f"http://{host}:{port}"
            self.name = ""
            self.world_id = ""
            self.generator = ""
            self.seed = ""
            self.save_path = Path()
        else:
            self.session_file = Path(session_file)
            self._session = read_session(self.session_file)
            host = self._session.host
            if host in ("0.0.0.0", "::", "[::]"):
                host = "127.0.0.1"
            self.base_url = f"http://{host}:{self._session.port}"
            self.name = self._session.world_name
            self.world_id = self._session.world_id
            self.generator = self._session.generator
            self.seed = self._session.seed
            self.save_path = Path(self._session.save_path)

        self.revision = -1
        self.chunk_count = 0
        self.last_view_generated = 0
        self.updated_at: str | None = None
        self.actor_id: str | None = None
        self.self_actor: SimpleNamespace | None = None
        self.actors: tuple[SimpleNamespace, ...] = ()
        self.actor_count = 0
        self.entities: tuple[SimpleNamespace, ...] = ()
        self.entity_count = 0
        self.creatures: tuple[SimpleNamespace, ...] = ()
        self.creature_count = 0
        #: Visible, optional ruin/structure blocks from the latest view state.
        self.structures: tuple[SimpleNamespace, ...] = ()
        self.structure_count = 0
        #: Read-only nearby public chat from the latest view/observe state.
        self.chat: tuple[ChatMessage, ...] = ()
        self.chat_count = 0
        #: Public body needs/conditions/symptoms (None when unavailable).
        self.body: SimpleNamespace | None = None
        #: Visible lit campfires from the latest view/observation (id, x, y).
        self.campfires: tuple[SimpleNamespace, ...] = ()
        self.campfire_count = 0
        #: Whether the server currently reports this actor as resting.
        self.resting: bool = False
        #: Whether the server currently reports this actor as sleeping.
        self.sleeping: bool = False
        #: Visible sleep quality (0..1) while sleeping; None when awake/unknown.
        self.sleep_quality: float | None = None
        #: Game hours slept in the current sleep (0.0 while awake/unknown).
        self.sleep_elapsed: float = 0.0
        #: Whether the server says this sleeper may wake now (default False).
        self.sleep_can_wake: bool = False
        #: Derived local solar sample from the latest view (None without solar).
        self.solar: SolarSnapshot | None = None
        self.x = 0
        self.y = 0
        self.steps = 0
        #: The bound actor's authoritative inventory from the last view/command.
        self.inventory: dict[str, Any] = empty_inventory()
        self._view: dict[str, Any] | None = None
        self._speech: dict[str, str] = {}
        self._controller_token: str | None = None
        self._controller_id: str | None = None
        #: Account-session state (None for local host-token clients).
        self.account_name: str | None = None
        self.resume_token: str | None = None
        self.resume_revision: int | None = None
        self.api_version: int = 0
        #: True only after this client explicitly logged the account out.
        self.logged_out: bool = False

    @classmethod
    def for_address(
        cls,
        address: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> "RemoteWorld":
        """Create a proxy for a remote server without reading a local session file."""
        return cls(address=address, timeout=timeout)

    # -------------------------------------------------------------- protocol

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        token: str | None = None,
        expected_world: bool = False,
    ) -> dict[str, Any]:
        used_token = token if token is not None else self._session.token
        return _request_wire(
            self.base_url,
            self._opener,
            method,
            path,
            token=used_token,
            world_id=self.world_id if expected_world else None,
            body=body,
            timeout=self.timeout,
        )

    def connection_info(self) -> ConnectionInfo:
        """Return the immutable credentials needed by a background worker."""
        token = self._require_controller()
        if not self.actor_id:
            raise RemoteWorldError("尚未加入世界；请先认领一个角色。")
        return ConnectionInfo(
            base_url=self.base_url,
            world_id=self.world_id,
            host_token=self._session.token,
            controller_token=token,
            actor_id=self.actor_id,
            timeout=self.timeout,
        )

    def _apply_account_session(
        self,
        payload: dict[str, Any],
        *,
        account_name: str | None = None,
    ) -> None:
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RemoteWorldError("服务端返回了无效的账号响应。")
        if payload.get("apiVersion") != API_VERSION:
            raise RemoteWorldError(
                f"服务器协议版本不兼容：需要 API {API_VERSION}，收到 {payload.get('apiVersion')!r}。",
                code="API_VERSION_MISMATCH",
            )
        token = payload.get("token")
        actor = payload.get("actor")
        if (
            not isinstance(token, str)
            or not token
            or not isinstance(actor, dict)
            or not isinstance(actor.get("actorId"), str)
            or not actor.get("actorId")
        ):
            raise RemoteWorldError("服务端返回了无效的账号响应。")
        self._controller_token = token
        controller_id = payload.get("controllerId")
        self._controller_id = controller_id if isinstance(controller_id, str) else None
        self.actor_id = str(actor["actorId"])
        if isinstance(payload.get("worldId"), str):
            self.world_id = payload["worldId"]
        if isinstance(payload.get("worldName"), str):
            self.name = payload["worldName"]
        if isinstance(payload.get("generator"), str):
            self.generator = payload["generator"]
        if isinstance(payload.get("seed"), str):
            self.seed = payload["seed"]
        revision = payload.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            self.revision = revision
        resume_token = payload.get("resumeToken")
        if isinstance(resume_token, str) and resume_token:
            self.resume_token = resume_token
        resume_revision = payload.get("resumeRevision")
        if isinstance(resume_revision, int) and not isinstance(resume_revision, bool):
            self.resume_revision = resume_revision
        if isinstance(actor.get("name"), str) and actor["name"]:
            self.account_name = actor["name"]
        elif account_name:
            self.account_name = account_name
        self.api_version = API_VERSION
        self.logged_out = False
        self.x = int(actor.get("x", 0))
        self.y = int(actor.get("y", 0))
        self.steps = int(actor.get("steps", 0))
        self.self_actor = SimpleNamespace(
            actor_id=self.actor_id,
            kind=str(actor.get("kind", "human")),
            name=str(actor.get("name") or self.account_name or ""),
            x=self.x,
            y=self.y,
            steps=self.steps,
            inventory=self.inventory,
        )

    def register_account(
        self,
        join_code: str,
        name: str,
        password: str,
        kind: str = "human",
    ) -> dict[str, Any]:
        payload = self._request(
            "POST",
            "/api/accounts/register",
            {
                "joinCode": join_code,
                "name": name,
                "password": password,
                "kind": kind,
            },
            token="",
            expected_world=True,
        )
        self._apply_account_session(payload, account_name=name)
        return payload

    def login_account(self, name: str, password: str) -> dict[str, Any]:
        payload = self._request(
            "POST",
            "/api/accounts/login",
            {"name": name, "password": password},
            token="",
            expected_world=True,
        )
        self._apply_account_session(payload, account_name=name)
        return payload

    def resume_account(self, resume_token: str) -> dict[str, Any]:
        payload = self._request(
            "POST",
            "/api/accounts/resume",
            {"resumeToken": resume_token},
            token="",
            expected_world=True,
        )
        self._apply_account_session(payload)
        return payload

    # Short aliases matching the server endpoint names.
    register = register_account
    login = login_account
    resume = resume_account

    def logout_account(self) -> dict[str, Any]:
        token = self._require_controller()
        payload = self._request(
            "POST",
            "/api/accounts/logout",
            {},
            token=token,
            expected_world=True,
        )
        self._controller_token = None
        self._controller_id = None
        self.resume_token = None
        self.resume_revision = None
        self.account_name = None
        self.logged_out = True
        return payload

    logout = logout_account

    def heartbeat_account(self) -> dict[str, Any]:
        payload = self._request(
            "POST",
            "/api/accounts/heartbeat",
            {},
            token=self._require_controller(),
            expected_world=True,
        )
        actor = payload.get("actor")
        if isinstance(actor, dict):
            try:
                self.x = int(actor["x"])
                self.y = int(actor["y"])
                self.steps = int(actor.get("steps", self.steps))
            except (KeyError, TypeError, ValueError):
                pass
        revision = payload.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            self.revision = revision
        return payload

    heartbeat = heartbeat_account

    def _require_controller(self) -> str:
        if not self.actor_id or not self._controller_token:
            raise RemoteWorldError("尚未加入世界；请先认领一个角色。")
        return self._controller_token

    def _apply_state(self, state: Any) -> None:
        if not isinstance(state, dict) or not isinstance(state.get("view"), dict):
            raise RemoteWorldError("服务端返回了无效的世界状态。")
        try:
            view = state["view"]
            self_actor = state["self"]
            actors = state["actors"]
            if not isinstance(actors, list):
                raise TypeError("actors must be a list")
            self_id = str(state["selfActorId"])
            if self.actor_id is None:
                self.actor_id = self_id
            elif self.actor_id != self_id:
                raise ValueError(f"server returned a different self actor {self_id}")
            self.name = str(state["worldName"])
            self.world_id = str(state.get("worldId") or self.world_id)
            self.generator = str(state["generator"])
            self.seed = str(state["seed"])
            self.revision = int(state["revision"])
            self.chunk_count = int(state["generatedChunks"])
            self.last_view_generated = int(state.get("lastViewGenerated", 0))
            self.save_path = Path(state.get("savePath") or self._session.save_path)
            self.updated_at = state.get("updatedAt")

            parsed: list[SimpleNamespace] = []
            speech: dict[str, str] = {}
            for item in actors:
                actor = SimpleNamespace(
                    actor_id=str(item["actorId"]),
                    kind=str(item["kind"]),
                    name=str(item["name"]),
                    x=int(item["x"]),
                    y=int(item["y"]),
                    steps=int(item.get("steps", 0)),
                )
                parsed.append(actor)
                if isinstance(item.get("speech"), str):
                    speech[actor.actor_id] = item["speech"]
            self.actors = tuple(parsed)
            self.actor_count = len(parsed)
            self._speech = speech
            # Older servers omit top-level inventory; keep the last known one.
            normalized_inventory = None
            if state.get("inventory") is not None:
                normalized_inventory = normalize_inventory(state["inventory"])
                if normalized_inventory is None:
                    raise ValueError("inventory is invalid")
            if normalized_inventory is not None:
                self.inventory = normalized_inventory
            raw_entities = state.get("entities", [])
            if not isinstance(raw_entities, list):
                raise TypeError("entities must be a list")
            parsed_entities: list[SimpleNamespace] = []
            for item in raw_entities:
                if not isinstance(item, dict):
                    raise TypeError("entity must be an object")
                raw_mature = item.get("mature", True)
                if not isinstance(raw_mature, bool):
                    raise TypeError("entity mature must be a boolean")
                raw_regrow = item.get("regrowAt")
                if raw_regrow is not None and (
                    isinstance(raw_regrow, bool)
                    or not isinstance(raw_regrow, (int, float))
                ):
                    raise TypeError("entity regrowAt must be a number or null")
                parsed_entities.append(
                    SimpleNamespace(
                        entity_id=str(item["id"]),
                        kind=str(item["kind"]),
                        x=int(item["x"]),
                        y=int(item["y"]),
                        variant=int(item.get("variant", 0)),
                        mature=raw_mature,
                        regrow_at=(
                            None if raw_regrow is None else float(raw_regrow)
                        ),
                    )
                )
            self.entities = tuple(parsed_entities)
            self.entity_count = len(parsed_entities)

            raw_creatures = state.get("creatures", [])
            if not isinstance(raw_creatures, list):
                raise TypeError("creatures must be a list")
            parsed_creatures: list[SimpleNamespace] = []
            for item in raw_creatures:
                if not isinstance(item, dict):
                    raise TypeError("creature must be an object")
                parsed_creatures.append(
                    SimpleNamespace(
                        creature_id=str(item["id"]),
                        kind=str(item["kind"]),
                        x=int(item["x"]),
                        y=int(item["y"]),
                        variant=int(item.get("variant", 0)),
                        facing=str(item.get("facing", "south")),
                        next_move_at=float(item.get("nextMoveAt", 0.0)),
                        sequence=int(item.get("sequence", 0)),
                    )
                )
            self.creatures = tuple(parsed_creatures)
            self.creature_count = len(parsed_creatures)

            # Chat is optional and non-authoritative for gameplay: older
            # servers omit it, and individual malformed entries are skipped
            # instead of failing the whole view.
            self.chat = _parse_chat_messages(state.get("chat"))
            self.chat_count = len(self.chat)
            # Structure blocks are likewise optional and purely visual here;
            # a missing or malformed payload leaves the rest of the view valid.
            self.structures = _parse_structure_blocks(state.get("structures"))
            self.structure_count = len(self.structures)
            # Survival payloads are optional/display-only here.  Both view and
            # observation snapshots carry the same top-level shapes; a missing
            # or malformed value leaves a safe neutral default.
            self._apply_survival_fields(state)
            # Solar is derived per request from the server clock and the
            # center actor's column. It is optional here (mocks/legacy states
            # may omit it) and never fails a view; invalid payloads become None.
            self.solar = SolarSnapshot.from_payload(state.get("solar"))

            self.self_actor = SimpleNamespace(
                actor_id=self_id,
                kind=str(self_actor["kind"]),
                name=str(self_actor["name"]),
                x=int(self_actor["x"]),
                y=int(self_actor["y"]),
                steps=int(self_actor.get("steps", 0)),
                inventory=self.inventory,
            )
            self.x = self.self_actor.x
            self.y = self.self_actor.y
            self.steps = self.self_actor.steps
            self._view = {
                "x0": int(view["x0"]),
                "y0": int(view["y0"]),
                "width": int(view["width"]),
                "height": int(view["height"]),
                "tiles": view["tiles"],
            }
            tiles = self._view["tiles"]
            if len(tiles) != self._view["height"] or any(
                len(row) != self._view["width"] for row in tiles
            ):
                raise ValueError("view dimensions do not match its tiles")
        except (KeyError, TypeError, ValueError) as error:
            raise RemoteWorldError(f"服务端返回了不完整的世界状态：{error}") from error

    def _apply_survival_fields(self, state: Any) -> None:
        """Apply the optional survival fields shared by view/observation."""
        source = state if isinstance(state, dict) else {}
        self.body = _parse_body(source.get("body"))
        self.campfires = _parse_campfires(source.get("campfires"))
        self.campfire_count = len(self.campfires)
        raw_resting = source.get("resting")
        self.resting = raw_resting if isinstance(raw_resting, bool) else False
        raw_sleeping = source.get("sleeping")
        self.sleeping = raw_sleeping if isinstance(raw_sleeping, bool) else False
        self.sleep_quality = _parse_sleep_quality(source.get("sleepQuality"))
        self.sleep_elapsed = _parse_sleep_elapsed(source.get("sleepElapsed"))
        raw_sleep_can_wake = source.get("sleepCanWake")
        self.sleep_can_wake = (
            raw_sleep_can_wake if isinstance(raw_sleep_can_wake, bool) else False
        )

    def _view_size(self, cols: int, rows: int) -> tuple[int, int]:
        if isinstance(cols, bool) or isinstance(rows, bool) or cols < 1 or rows < 1:
            raise ValueError("viewport must have positive integer dimensions")
        return cols + VIEW_MARGIN * 2, rows + VIEW_MARGIN * 2

    # -------------------------------------------------------------- membership

    def join_as_human(self, name: str | None = None) -> dict[str, Any]:
        """Reuse an unclaimed human actor, or create a new human."""
        if self.actor_id is not None:
            raise RemoteWorldError("这个客户端已经认领了角色。")
        body: dict[str, Any] = {"kind": "human", "reuse": True}
        if name is not None:
            body["name"] = name
        response = self._request("POST", "/api/controllers", body, token=self._session.token)
        token = response.get("token")
        actor = response.get("actor")
        if not isinstance(token, str) or not isinstance(actor, dict):
            raise RemoteWorldError("服务端返回了无效的控制者信息。")
        self._controller_token = token
        self._controller_id = response.get("controllerId") if isinstance(response.get("controllerId"), str) else None
        self.actor_id = str(actor["actorId"])
        self.world_id = str(response.get("worldId") or self.world_id)
        if isinstance(response.get("generator"), str) and response["generator"]:
            self.generator = response["generator"]
        return response

    def release_controller(self) -> None:
        token = self._controller_token
        if not token:
            return
        try:
            self._request("POST", "/api/controllers/release", {}, token=token)
        except (WorldError, OSError):
            pass
        self._controller_token = None
        self._controller_id = None

    # -------------------------------------------------------------- client interface

    def speech_for(self, actor_id: str) -> str | None:
        return self._speech.get(actor_id)

    def solar_at(self, x: int | float) -> SolarSnapshot | None:
        """Resample the latest view's solar snapshot for another world column."""
        snapshot = self.solar
        if not isinstance(snapshot, SolarSnapshot):
            return None
        return snapshot.sample_at(x)

    def daylight_at(self, x: int | float) -> float | None:
        """Return smooth daylight (0 night .. 1 day) at another column, or None."""
        snapshot = self.solar_at(x)
        return None if snapshot is None else snapshot.daylight

    def refresh_view(self, cols: int, rows: int) -> int:
        token = self._require_controller()
        width, height = self._view_size(cols, rows)
        query = urlencode({"center": self.actor_id, "width": width, "height": height})
        payload = self._request(
            "GET",
            f"/api/world/view?{query}",
            token=token,
            expected_world=True,
        )
        self._apply_state(payload.get("state"))
        return self.last_view_generated

    def fetch_map(
        self,
        width: int = MAP_VIEW_MAX_WIDTH,
        height: int = MAP_VIEW_MAX_HEIGHT,
    ) -> dict[str, Any]:
        """Fetch a fresh, large local map without touching the cached main view.

        This uses the existing ``/api/world/view`` route with the server's
        maximum viewport (161x101 by default).  The decoded state is returned to
        the caller untouched: no field or actor cache on this proxy is updated,
        so the game view and any session prediction state stay authoritative for
        rendering and movement.
        """
        for label, value, maximum in (
            ("width", width, MAP_VIEW_MAX_WIDTH),
            ("height", height, MAP_VIEW_MAX_HEIGHT),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
                or value > maximum
            ):
                raise ValueError(f"{label} must be between 1 and {maximum}")
        token = self._require_controller()
        query = urlencode({"center": self.actor_id, "width": width, "height": height})
        payload = self._request(
            "GET",
            f"/api/world/view?{query}",
            token=token,
            expected_world=True,
        )
        state = payload.get("state")
        if not isinstance(state, dict) or not isinstance(state.get("view"), dict):
            raise RemoteWorldError("服务端返回了无效的地图状态。")
        return state

    def fetch_ecology_debug(self) -> dict[str, Any]:
        """Read the small read-only ecology diagnostics summary over the wire.

        No view, interest, prediction or inventory cache is changed by this
        request.
        """
        token = self._require_controller()
        payload = self._request(
            "GET",
            "/api/world/ecology",
            token=token,
            expected_world=True,
        )
        ecology = payload.get("ecology")
        if not isinstance(ecology, dict):
            raise RemoteWorldError("服务端返回了无效的生态调试摘要。")
        return ecology

    def command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send one generic actor command and return the server response.

        A response that carries the authoritative ``inventory`` (for example
        ``interact``/``inventory_move``) or a newer ``revision`` updates this
        client-side cache immediately, so the synchronous UI path sees the
        result without waiting for the next view.
        """
        token = self._require_controller()
        payload = self._request(
            "POST",
            f"/api/actors/{quote(str(self.actor_id), safe='')}/commands",
            command,
            token=token,
            expected_world=True,
        )
        inventory = payload.get("inventory")
        if inventory is not None:
            self.apply_inventory(inventory)
        revision = payload.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            self.revision = revision
        return payload

    def apply_inventory(self, inventory: Any) -> None:
        """Replace the cached self inventory from an authoritative payload."""
        normalized = normalize_inventory(inventory)
        if normalized is None:
            raise RemoteWorldError("服务端返回了无效的物品栏。")
        self.inventory = normalized
        if self.self_actor is not None:
            self.self_actor.inventory = normalized

    def tile_code(self, x: int, y: int) -> int:
        view = self._view
        if view is None:
            return 0
        col = x - view["x0"]
        row = y - view["y0"]
        if 0 <= row < view["height"] and 0 <= col < view["width"]:
            return int(view["tiles"][row][col])
        return 0


def request_server_shutdown(
    session_file: str | Path = DEFAULT_SESSION_FILE,
    *,
    timeout: float = 2.0,
) -> bool:
    """Ask a local server to exit cleanly. Returns False if it is already gone."""
    try:
        session = read_session(session_file)
    except RemoteWorldError:
        return False
    host = session.host
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    request = urllib.request.Request(
        f"http://{host}:{session.port}/api/shutdown",
        data=pack_wire({}),
        headers={
            "Accept": WIRE_CONTENT_TYPE,
            "Authorization": f"Bearer {session.token}",
            "Content-Type": WIRE_CONTENT_TYPE,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout):
            return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _run_client_window(
    world: RemoteWorld,
    *,
    name: str | None = None,
    join: bool = True,
) -> int:
    """Create the desktop window for a joined (or account-bound) world."""
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .ui import MainWindow, apply_dark_theme

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)

    if join:
        try:
            world.join_as_human(name)
        except (WorldError, OSError) as error:
            print(f"[adventure] 无法加入服务端：{error}", file=sys.stderr)
            world.release_controller()
            QMessageBox.critical(None, "无法加入世界", account_error_text(error))
            return 2

    try:
        world.refresh_view(33, 20)
        get_generator_appearance(world.generator)
    except (WorldError, OSError, AppearanceError) as error:
        print(f"[adventure] 无法进入世界：{error}", file=sys.stderr)
        world.release_controller()
        QMessageBox.critical(None, "无法进入世界", account_error_text(error))
        return 2

    # Network traffic after the initial join/view is owned by a background
    # worker.  The window only sees predicted and corrected snapshots, so a
    # slow terrain generation request can no longer freeze rendering/input.
    from .client_session import ClientSession
    from .remote_worker import RemoteConnection, RemoteWorker

    session: ClientSession | None = None
    try:
        connection = RemoteConnection(world.connection_info())
        worker = RemoteWorker(connection)
        session = ClientSession(world, worker)
        window = MainWindow(world, session=session)
    except (WorldError, OSError) as error:
        world.release_controller()
        QMessageBox.critical(None, "无法启动客户端", account_error_text(error))
        return 2

    def on_connection_lost(message: str) -> None:
        QMessageBox.critical(
            window,
            "连接已断开",
            f"与冒险世界服务端的连接已断开：\n{message}",
        )
        window.close()

    window.connectionLost.connect(on_connection_lost)
    window.show()
    window.raise_()
    window.activateWindow()
    window.canvas.setFocus()
    try:
        return app.exec()
    finally:
        if session is not None:
            session.stop()
        world.release_controller()


def run_client(
    world: RemoteWorld,
    *,
    name: str | None = None,
) -> int:
    """Run the PySide6 window for a local-session (host-token) world."""
    return _run_client_window(world, name=name, join=True)


def run_account_client(world: RemoteWorld) -> int:
    """Run the PySide6 window for an account already logged in via its API.

    Account sessions already carry a controller token bound to their own
    character.  They must never claim an extra actor with the host token (which
    an address-only world does not have anyway).
    """
    return _run_client_window(world, join=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m adventure.client",
        description="连接到运行中的冒险世界服务端并打开桌面客户端窗口。",
    )
    parser.add_argument(
        "--session",
        type=Path,
        default=DEFAULT_SESSION_FILE,
        help=f"服务端会话文件（默认：{DEFAULT_SESSION_FILE}）",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="新人类角色的名称；领取已有角色时忽略",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"单次 HTTP 请求超时秒数（默认：{DEFAULT_TIMEOUT_SECONDS}）",
    )
    args = parser.parse_args(argv)

    try:
        world = RemoteWorld(args.session, timeout=args.timeout)
    except (WorldError, OSError) as error:
        print(f"[adventure] {error}", file=sys.stderr)
        return 2
    return run_client(world, name=args.name)


if __name__ == "__main__":
    raise SystemExit(main())
