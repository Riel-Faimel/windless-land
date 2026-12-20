"""Deterministic, lazy, save-backed world generation for the adventure prototype.

The only terrain type in this milestone is empty land. Every empty-land tile
also carries a seed-derived surface variant (0..3) so that seed changes and
viewport scrolling are visible; the variant is stored together with the tile.
The chunk/save pipeline, not the variety of terrain, is the point here.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CHUNK_SIZE = 16
SAVE_FORMAT = 1
GENERATOR_ID = "empty-v1"
TERRAIN_EMPTY = 0
VARIANTS_PER_TERRAIN = 16
EMPTY_VARIANTS = 4

_MASK64 = (1 << 64) - 1


class WorldError(Exception):
    """Base class for world/save failures."""


class SaveError(WorldError):
    """Raised when a save cannot be read or written."""


class InvalidSeedError(WorldError, ValueError):
    """Raised when an unusable seed is supplied."""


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


def _mix64(value: int) -> int:
    value &= _MASK64
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & _MASK64
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & _MASK64
    value ^= value >> 31
    return value & _MASK64


def ground_variant(seed_int: int, world_x: int, world_y: int) -> int:
    """Return a deterministic empty-ground visual variant (0..3)."""
    value = seed_int
    value ^= (world_x * 0x9E3779B97F4A7C15) & _MASK64
    value ^= (world_y * 0xC2B2AE3D27D4EB4F) & _MASK64
    value = _mix64(value)
    bucket = (value >> 32) & 0xFF
    if bucket < 150:
        return 0
    if bucket < 205:
        return 1
    if bucket < 236:
        return 2
    return 3


def tile_terrain(code: int) -> int:
    return code // VARIANTS_PER_TERRAIN


def tile_variant(code: int) -> int:
    return code % VARIANTS_PER_TERRAIN


def is_walkable(code: int) -> bool:
    return tile_terrain(code) == TERRAIN_EMPTY


def terrain_name(code: int) -> str:
    return "empty" if tile_terrain(code) == TERRAIN_EMPTY else "unknown"


def _validate_tile_code(code: Any) -> int:
    if isinstance(code, bool) or not isinstance(code, int):
        raise ValueError(f"invalid tile code: {code!r}")
    # Only the current empty-v1 generator's variants are legal in a save.
    if code < 0 or code >= EMPTY_VARIANTS:
        raise ValueError(f"tile code out of range for {GENERATOR_ID}: {code!r}")
    return code


@dataclass(frozen=True, slots=True)
class Chunk:
    """A fixed-size square of generated tiles."""

    cx: int
    cy: int
    tiles: tuple[tuple[int, ...], ...]

    def __post_init__(self) -> None:
        if len(self.tiles) != CHUNK_SIZE:
            raise ValueError(f"chunk must have {CHUNK_SIZE} rows")
        rows: list[tuple[int, ...]] = []
        for row in self.tiles:
            if len(row) != CHUNK_SIZE:
                raise ValueError(f"chunk row must have {CHUNK_SIZE} cells")
            rows.append(tuple(_validate_tile_code(code) for code in row))
        object.__setattr__(self, "tiles", tuple(rows))

    def tile(self, local_x: int, local_y: int) -> int:
        return self.tiles[local_y][local_x]

    def to_dict(self) -> dict[str, Any]:
        return {"tiles": [list(row) for row in self.tiles]}

    @classmethod
    def from_dict(cls, cx: int, cy: int, payload: Any) -> "Chunk":
        if not isinstance(payload, dict):
            raise ValueError("chunk payload must be an object")
        rows = payload.get("tiles")
        if not isinstance(rows, list) or len(rows) != CHUNK_SIZE:
            raise ValueError(f"chunk tiles must contain {CHUNK_SIZE} rows")
        normalized: list[tuple[int, ...]] = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != CHUNK_SIZE:
                raise ValueError(f"chunk row must contain {CHUNK_SIZE} cells")
            normalized.append(tuple(row))
        return cls(cx, cy, tuple(normalized))


def generate_chunk(seed: str, cx: int, cy: int, *, seed_int: int | None = None) -> Chunk:
    """Generate one chunk deterministically from the seed and chunk coordinates.

    Nothing outside the requested chunk is inspected or generated, so this is
    safe to call lazily in any order.
    """
    base = seed_value(seed) if seed_int is None else seed_int
    rows: list[tuple[int, ...]] = []
    for local_y in range(CHUNK_SIZE):
        world_y = cy * CHUNK_SIZE + local_y
        rows.append(tuple(
            ground_variant(base, cx * CHUNK_SIZE + local_x, world_y)
            for local_x in range(CHUNK_SIZE)
        ))
    return Chunk(cx, cy, tuple(rows))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def chunk_key(cx: int, cy: int) -> str:
    return f"{cx},{cy}"


def parse_chunk_key(key: str) -> tuple[int, int]:
    if not isinstance(key, str):
        raise ValueError("chunk key must be a string")
    parts = key.split(",")
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise ValueError(f"invalid chunk key: {key!r}")
    return int(parts[0]), int(parts[1])


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


class World:
    """A lazy infinite world plus its player and save file."""

    def __init__(
        self,
        *,
        seed: str,
        save_path: str | Path,
        chunks: dict[tuple[int, int], Chunk] | None = None,
        x: int = 0,
        y: int = 0,
        steps: int = 0,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> None:
        self.seed = normalize_seed(seed)
        self.seed_int = seed_value(self.seed)
        self.save_path = Path(save_path)
        self.chunks: dict[tuple[int, int], Chunk] = dict(chunks or {})
        self.x = int(x)
        self.y = int(y)
        self.steps = int(steps)
        self.created_at = created_at or _utc_now()
        self.updated_at = updated_at or self.created_at
        self.last_saved_at: float | None = None
        self.last_view_generated = 0

    # -------------------------------------------------------------- construction

    @classmethod
    def create(cls, seed: str | None, save_path: str | Path) -> "World":
        seed_text = random_seed() if seed is None else normalize_seed(seed)
        world = cls(seed=seed_text, save_path=save_path)
        world.save()
        return world

    @classmethod
    def open_or_create(
        cls,
        save_path: str | Path,
        *,
        seed: str | None = None,
        force_new: bool = False,
    ) -> "World":
        path = Path(save_path)
        if force_new or not path.exists():
            return cls.create(seed=seed, save_path=path)
        return cls.load(path)

    @classmethod
    def load(cls, save_path: str | Path) -> "World":
        path = Path(save_path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            raise SaveError(f"无法读取存档 {path}: {error}") from error
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as error:
            raise SaveError(f"存档不是有效的 JSON（{path}）: {error}") from error
        if not isinstance(payload, dict):
            raise SaveError("存档顶层必须是一个对象。")
        if payload.get("format") != SAVE_FORMAT:
            raise SaveError(
                f"不支持的存档格式 {payload.get('format')!r}；当前需要格式 {SAVE_FORMAT}。"
            )
        if payload.get("generator") != GENERATOR_ID:
            raise SaveError(
                f"不支持的生成器 {payload.get('generator')!r}；当前需要 {GENERATOR_ID}。"
            )
        if payload.get("chunkSize") != CHUNK_SIZE:
            raise SaveError(f"不支持的区块大小；当前需要 {CHUNK_SIZE}。")
        try:
            seed = normalize_seed(payload.get("seed"))
        except WorldError as error:
            raise SaveError(f"存档中的种子无效: {error}") from error

        player = payload.get("player")
        if not isinstance(player, dict):
            raise SaveError("存档缺少 player 对象。")
        try:
            x = _require_int(player.get("x"), "player.x")
            y = _require_int(player.get("y"), "player.y")
            steps = _require_int(player.get("steps", 0), "player.steps")
        except ValueError as error:
            raise SaveError(f"存档中的玩家位置无效: {error}") from error

        raw_chunks = payload.get("chunks")
        if not isinstance(raw_chunks, dict):
            raise SaveError("存档缺少 chunks 对象。")
        chunks: dict[tuple[int, int], Chunk] = {}
        for key, chunk_payload in raw_chunks.items():
            try:
                cx, cy = parse_chunk_key(key)
                chunks[(cx, cy)] = Chunk.from_dict(cx, cy, chunk_payload)
            except (TypeError, ValueError) as error:
                raise SaveError(f"存档中的区块 {key!r} 无效: {error}") from error

        created_at = payload.get("createdAt")
        updated_at = payload.get("updatedAt")
        world = cls(
            seed=seed,
            save_path=path,
            chunks=chunks,
            x=x,
            y=y,
            steps=steps,
            created_at=created_at if isinstance(created_at, str) else None,
            updated_at=updated_at if isinstance(updated_at, str) else None,
        )
        return world

    # -------------------------------------------------------------- geometry

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)

    @property
    def player_chunk(self) -> tuple[int, int]:
        return self.x // CHUNK_SIZE, self.y // CHUNK_SIZE

    def view_origin(self, cols: int, rows: int) -> tuple[int, int]:
        """Top-left world coordinate for a viewport centered on the player."""
        if cols < 1 or rows < 1:
            raise ValueError("viewport must have positive width and height")
        return self.x - cols // 2, self.y - rows // 2

    # -------------------------------------------------------------- chunk access

    def _ensure_chunk(self, cx: int, cy: int, *, save: bool) -> tuple[Chunk, bool]:
        chunk = self.chunks.get((cx, cy))
        if chunk is not None:
            return chunk, False
        chunk = generate_chunk(self.seed, cx, cy, seed_int=self.seed_int)
        self.chunks[(cx, cy)] = chunk
        if save:
            self.save()
        return chunk, True

    def ensure_rect(self, x0: int, y0: int, width: int, height: int, *, save: bool = True) -> int:
        """Generate every missing chunk that intersects the given rectangle."""
        if width < 1 or height < 1:
            raise ValueError("rectangle must have positive width and height")
        cx0 = x0 // CHUNK_SIZE
        cy0 = y0 // CHUNK_SIZE
        cx1 = (x0 + width - 1) // CHUNK_SIZE
        cy1 = (y0 + height - 1) // CHUNK_SIZE
        created = 0
        for cy in range(cy0, cy1 + 1):
            for cx in range(cx0, cx1 + 1):
                _, new = self._ensure_chunk(cx, cy, save=False)
                if new:
                    created += 1
        if created:
            self.last_view_generated = created
            if save:
                self.save()
        else:
            self.last_view_generated = 0
        return created

    def ensure_view(self, cols: int, rows: int, *, save: bool = True) -> int:
        origin_x, origin_y = self.view_origin(cols, rows)
        return self.ensure_rect(origin_x, origin_y, cols, rows, save=save)

    def tile_code(self, x: int, y: int) -> int:
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, created = self._ensure_chunk(cx, cy, save=True)
        if created:
            self.last_view_generated = 1
        return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    # -------------------------------------------------------------- player

    def move_player(self, dx: int, dy: int, *, view: tuple[int, int] | None = None) -> bool:
        """Move one grid step if the destination is walkable; autosave on success."""
        if isinstance(dx, bool) or isinstance(dy, bool) or not isinstance(dx, int) or not isinstance(dy, int):
            raise ValueError("movement offsets must be integers")
        if dx == 0 and dy == 0:
            raise ValueError("movement must change position")
        if abs(dx) > 1 or abs(dy) > 1:
            raise ValueError("movement is limited to one grid cell at a time")

        target_x, target_y = self.x + dx, self.y + dy
        target_cx, target_cy = target_x // CHUNK_SIZE, target_y // CHUNK_SIZE
        target_chunk, generated = self._ensure_chunk(target_cx, target_cy, save=False)
        destination = target_chunk.tile(target_x % CHUNK_SIZE, target_y % CHUNK_SIZE)
        if not is_walkable(destination):
            if generated:
                self.save()
            return False

        self.x, self.y = target_x, target_y
        self.steps += 1
        if view is not None:
            cols, rows = view
            self.ensure_view(cols, rows, save=False)
        self.save()
        return True

    # -------------------------------------------------------------- persistence

    def save(self) -> None:
        self.updated_at = _utc_now()
        payload = {
            "format": SAVE_FORMAT,
            "generator": GENERATOR_ID,
            "seed": self.seed,
            "chunkSize": CHUNK_SIZE,
            "player": {"x": self.x, "y": self.y, "steps": self.steps},
            "chunks": {
                chunk_key(cx, cy): self.chunks[(cx, cy)].to_dict()
                for cx, cy in sorted(self.chunks)
            },
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }
        temp_path = self.save_path.with_name(self.save_path.name + ".tmp")
        try:
            self.save_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp_path, self.save_path)
        except OSError as error:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise SaveError(f"无法写入存档 {self.save_path}: {error}") from error
        self.last_saved_at = time.time()
