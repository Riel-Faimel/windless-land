"""Small shared validators."""

from __future__ import annotations

from typing import Any


def require_int(value: Any, name: str) -> int:
    """Return *value* when it is a non-bool integer, otherwise raise."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value
