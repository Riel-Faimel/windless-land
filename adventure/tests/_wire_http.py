"""Shared binary-HTTP test client for the adventure game API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from adventure.api import API_VERSION
from adventure.wire import WIRE_CONTENT_TYPE, pack_wire, unpack_wire

_DEFAULT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def write_session_file(
    session_file: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 1,
    token: str = "host-token",
    save_path: str = "world.msgpack",
    world_id: str = "world-1",
    world_name: str = "测试世界",
    generator: str = "terrain-v2",
    seed: str = "session-test",
    **extra: Any,
) -> Path:
    """Write the (still JSON) controller discovery file used by client tests."""
    path = Path(session_file)
    payload: dict[str, Any] = {
        "app": "yam-adventure",
        "apiVersion": API_VERSION,
        "capabilities": [],
        "host": host,
        "port": port,
        "token": token,
        "pid": 1,
        "startedAt": 0,
        "savePath": save_path,
        "worldId": world_id,
        "worldName": world_name,
        "generator": generator,
        "seed": seed,
        "controllerTtlSeconds": 20,
    }
    payload.update(extra)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class WireHttpClient:
    """Small urllib wrapper that always encodes/decodes MessagePack bodies."""

    def __init__(
        self,
        base_url: str,
        *,
        opener: Any | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.opener = opener if opener is not None else _DEFAULT_OPENER
        self.timeout = timeout
        self.last_headers: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        raw_body: bytes | None = None,
        content_type: str | None = WIRE_CONTENT_TYPE,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        request_headers = {"Accept": WIRE_CONTENT_TYPE, **(headers or {})}
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        if raw_body is not None:
            data = raw_body
        elif body is not None:
            data = pack_wire(body)
        else:
            data = None
        if data is not None and content_type is not None:
            request_headers.setdefault("Content-Type", content_type)
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with self.opener.open(
                request, timeout=self.timeout if timeout is None else timeout
            ) as response:
                self.last_headers = {
                    key.lower(): value for key, value in response.headers.items()
                }
                return response.status, unpack_wire(response.read())
        except urllib.error.HTTPError as error:
            self.last_headers = {
                key.lower(): value for key, value in error.headers.items()
            }
            return error.code, unpack_wire(error.read())


__all__ = ["WireHttpClient", "write_session_file"]
