"""Helpers for tests that inspect or mutate binary world saves."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from adventure.wire import pack_wire, unpack_wire


def read_save_payload(path: str | Path) -> dict[str, Any]:
    return unpack_wire(Path(path).read_bytes())


def write_save_payload(path: str | Path, payload: dict[str, Any]) -> None:
    Path(path).write_bytes(pack_wire(payload))


__all__ = ["read_save_payload", "write_save_payload"]
