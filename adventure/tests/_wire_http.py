"""Shared binary-HTTP test client for the adventure game API."""

from __future__ import annotations

import urllib.error
import urllib.request
from typing import Any

from adventure.wire import WIRE_CONTENT_TYPE, pack_wire, unpack_wire

_DEFAULT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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


__all__ = ["WireHttpClient"]
