"""Stable seed normalization and hashing."""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

from .errors import InvalidSeedError

MASK64 = (1 << 64) - 1


def random_seed() -> str:
    """Return a short human-readable seed for a new world."""
    return secrets.token_hex(4)


def normalize_seed(seed: str | int | None) -> str:
    if isinstance(seed, bool):
        raise InvalidSeedError("种子必须是非空文本或整数。")
    if isinstance(seed, int):
        seed = str(seed)
    if not isinstance(seed, str):
        raise InvalidSeedError("种子必须是非空文本或整数。")
    value = seed.strip()
    if value == "":
        raise InvalidSeedError("种子不能为空。")
    return value


def seed_value(seed: str) -> int:
    """Hash a seed string into a stable 64-bit integer."""
    return int.from_bytes(hashlib.blake2b(seed.encode("utf-8"), digest_size=8).digest(), "little")


def mix64(value: int) -> int:
    """Mix a 64-bit integer (SplitMix64 finalizer)."""
    value &= MASK64
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & MASK64
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & MASK64
    value ^= value >> 31
    return value & MASK64
