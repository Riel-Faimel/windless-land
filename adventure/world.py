"""The top-level world manager.

``World`` composes a terrain manager and an actor manager. It coordinates their
shared concerns (locking, revision accounting and persistence) while leaving
chunk ownership and actor behavior to the managers themselves.  The lower-level
names are re-exported here so existing callers and save-format code keep a
stable import location.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .actors import (
    DEFAULT_COMPANION_NAME,
    DEFAULT_HUMAN_NAME,
    MAX_COMPANION_NAME_LENGTH,
    MAX_COMPANION_STEPS,
    MAX_SPEECH_LENGTH,
    Actor,
    ActorManager,
    Companion,
    Human,
    JoinOutcome,
    MoveOutcome,
    TerrainProbe,
    normalize_actor_name,
    normalize_companion_name,
)
from .errors import InvalidSeedError, SaveError, WorldError
from .managed import ManagedObject
from .seeds import normalize_seed, random_seed, seed_value
from .terrain import (
    CHUNK_SIZE,
    EMPTY_VARIANTS,
    GENERATOR_ID,
    TERRAIN_EMPTY,
    VARIANTS_PER_TERRAIN,
    Chunk,
    ChunkManager,
    chunk_key,
    generate_chunk,
    ground_variant,
    is_walkable,
    parse_chunk_key,
    terrain_name,
    tile_terrain,
    tile_variant,
)

SAVE_FORMAT = 4
SUPPORTED_SAVE_FORMATS = (1, 2, 3, 4)
MAX_WORLD_NAME_LENGTH = 48
MAX_WORLD_ID_LENGTH = 128
CLIENT_VIEW_MAX_WIDTH = 161
CLIENT_VIEW_MAX_HEIGHT = 101
_SAVE_REPLACE_ATTEMPTS = 5
_SAVE_REPLACE_DELAY_SECONDS = 0.08


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_world_name(name: Any) -> str:
    """Return a display name suitable for the world list and save file."""
    if not isinstance(name, str):
        raise ValueError("世界名称必须是文本。")
    value = name.strip()
    if value == "":
        raise ValueError("世界名称不能为空。")
    if len(value) > MAX_WORLD_NAME_LENGTH:
        raise ValueError(f"世界名称不能超过 {MAX_WORLD_NAME_LENGTH} 个字符。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("世界名称不能包含控制字符。")
    return value


def _seed_world_name(seed: str) -> str:
    """Default display name for worlds that have no explicit name."""
    if len(seed) <= MAX_WORLD_NAME_LENGTH:
        return seed
    return seed[: MAX_WORLD_NAME_LENGTH - 1] + "…"


def normalize_world_id(world_id: Any) -> str:
    """Validate the stable identifier written to saves, sessions and AI state."""
    if not isinstance(world_id, str):
        raise ValueError("worldId 必须是文本。")
    value = world_id.strip()
    if value == "":
        raise ValueError("worldId 不能为空。")
    if len(value) > MAX_WORLD_ID_LENGTH:
        raise ValueError(f"worldId 不能超过 {MAX_WORLD_ID_LENGTH} 个字符。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("worldId 不能包含控制字符。")
    return value


def _legacy_world_id(path: Path, seed: str, created_at: str | None) -> str:
    """Derive a stable id for format 1-3 saves that predate worldId.

    The id becomes fixed in the file as soon as the world is saved in format 4.
    Including the resolved path keeps two identical seeds in separate save
    files distinct without rewriting the old file merely to list it.
    """
    basis = f"{path.resolve()}|{seed}|{created_at or ''}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"yam-adventure:legacy:{basis}"))


class World:
    """Manager for one save: composes terrain and actor managers."""

    def __init__(
        self,
        *,
        seed: str | int | None,
        save_path: str | Path,
        name: str | None = None,
        world_id: str | None = None,
        chunks: dict[tuple[int, int], Chunk] | None = None,
        x: int = 0,
        y: int = 0,
        steps: int = 0,
        companion: Companion | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._revision_condition = threading.Condition(self._lock)
        self._chunk_manager = ChunkManager(seed=seed, chunks=chunks)
        self._actor_manager = ActorManager(
            human=Human(DEFAULT_HUMAN_NAME, int(x), int(y), int(steps)),
            companion=companion,
            terrain=self._chunk_manager,
        )
        self.name = normalize_world_name(
            _seed_world_name(self.seed) if name is None else name
        )
        self.world_id = (
            normalize_world_id(world_id) if world_id is not None else str(uuid.uuid4())
        )
        self.save_path = Path(save_path)
        self.revision = 0
        self.created_at = created_at or _utc_now()
        self.updated_at = updated_at or self.created_at
        self.last_saved_at: float | None = None
        self.last_view_generated = 0

    # -------------------------------------------------------------- managers

    @property
    def chunk_manager(self) -> ChunkManager:
        """The composed terrain manager (read-only facade)."""
        return self._chunk_manager

    @property
    def actor_manager(self) -> ActorManager:
        """The composed actor manager (read-only facade)."""
        return self._actor_manager

    @property
    def chunks(self) -> Mapping[tuple[int, int], Chunk]:
        """A read-only view of the composed chunk manager's mapping."""
        return self._chunk_manager.chunks

    # -------------------------------------------------------------- construction

    @classmethod
    def create(
        cls,
        seed: str | None,
        save_path: str | Path,
        *,
        name: str | None = None,
        world_id: str | None = None,
    ) -> "World":
        seed_text = random_seed() if seed is None else normalize_seed(seed)
        world = cls(seed=seed_text, save_path=save_path, name=name, world_id=world_id)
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
        save_format = payload.get("format")
        if isinstance(save_format, bool) or save_format not in SUPPORTED_SAVE_FORMATS:
            raise SaveError(
                f"不支持的存档格式 {save_format!r}；当前支持 {SUPPORTED_SAVE_FORMATS}。"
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
        raw_name = payload.get("name")
        if raw_name is None:
            world_name = _seed_world_name(seed)
        else:
            try:
                world_name = normalize_world_name(raw_name)
            except ValueError as error:
                raise SaveError(f"存档中的世界名称无效: {error}") from error
        raw_created_at = payload.get("createdAt")
        created_at = raw_created_at if isinstance(raw_created_at, str) else None
        raw_world_id = payload.get("worldId")
        if raw_world_id is None:
            if save_format >= 4:
                raise SaveError("存档缺少 worldId，无法识别这个世界。")
            world_id = _legacy_world_id(path, seed, created_at)
        else:
            try:
                world_id = normalize_world_id(raw_world_id)
            except ValueError as error:
                raise SaveError(f"存档中的 worldId 无效: {error}") from error

        try:
            human = Human.from_dict(payload.get("player"))
        except (TypeError, ValueError) as error:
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

        companion_payload = payload.get("companion")
        companion = None
        if save_format >= 2 and companion_payload is not None:
            try:
                companion = Companion.from_dict(companion_payload)
            except (TypeError, ValueError) as error:
                raise SaveError(f"存档中的 AI 同伴无效: {error}") from error

        updated_at = payload.get("updatedAt")
        return cls(
            seed=seed,
            save_path=path,
            name=world_name,
            world_id=world_id,
            chunks=chunks,
            x=human.x,
            y=human.y,
            steps=human.steps,
            companion=companion,
            created_at=created_at,
            updated_at=updated_at if isinstance(updated_at, str) else None,
        )

    # -------------------------------------------------------------- geometry

    @property
    def seed(self) -> str:
        return self._chunk_manager.seed

    @property
    def seed_int(self) -> int:
        return self._chunk_manager.seed_int

    @property
    def x(self) -> int:
        return self._actor_manager.human.x

    @property
    def y(self) -> int:
        return self._actor_manager.human.y

    @property
    def steps(self) -> int:
        return self._actor_manager.human.steps

    @property
    def companion(self) -> Companion | None:
        return self._actor_manager.companion

    @property
    def chunk_count(self) -> int:
        with self._lock:
            return self._chunk_manager.count

    @property
    def player_chunk(self) -> tuple[int, int]:
        with self._lock:
            return self.x // CHUNK_SIZE, self.y // CHUNK_SIZE

    def view_origin(self, cols: int, rows: int) -> tuple[int, int]:
        """Top-left world coordinate for a viewport centered on the player."""
        if cols < 1 or rows < 1:
            raise ValueError("viewport must have positive width and height")
        with self._lock:
            return self.x - cols // 2, self.y - rows // 2

    # -------------------------------------------------------------- revisions

    def _bump_revision(self, count: int = 1) -> None:
        """Advance the public revision and wake API long-poll waiters.

        Callers must hold ``self._lock``. Every state mutation that changes the
        snapshot must go through this method so observation waiters cannot miss
        it.
        """
        if count <= 0:
            return
        self.revision += count
        self._revision_condition.notify_all()

    def wait_for_revision_change(
        self,
        revision: int,
        timeout: float | None = None,
    ) -> bool:
        """Wait until revision differs from ``revision`` or the timeout expires."""
        with self._lock:
            if self.revision != revision:
                return True
            self._revision_condition.wait(timeout)
            return self.revision != revision

    # -------------------------------------------------------------- chunk access

    def _ensure_chunk(self, cx: int, cy: int, *, save: bool) -> tuple[Chunk, bool]:
        with self._lock:
            chunk, created = self._chunk_manager.ensure_chunk(cx, cy)
            if created:
                self._bump_revision(1)
                if save:
                    self.save()
            return chunk, created

    def ensure_rect(self, x0: int, y0: int, width: int, height: int, *, save: bool = True) -> int:
        """Generate every missing chunk that intersects the given rectangle."""
        with self._lock:
            created = self._chunk_manager.ensure_rect(x0, y0, width, height)
            if created:
                self._bump_revision(created)
                self.last_view_generated = created
                if save:
                    self.save()
            else:
                self.last_view_generated = 0
            return created

    def ensure_view(self, cols: int, rows: int, *, save: bool = True) -> int:
        with self._lock:
            origin_x, origin_y = self.view_origin(cols, rows)
            return self.ensure_rect(origin_x, origin_y, cols, rows, save=save)

    def sync_view(self, cols: int, rows: int) -> int:
        """Refresh the view around the human.

        The in-process world already has its authoritative data, so this is an
        alias used by the UI's periodic sync. The remote client implements the
        same method by fetching a human-centered snapshot from the server.
        """
        return self.ensure_view(cols, rows)

    def tile_code(self, x: int, y: int) -> int:
        with self._lock:
            cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
            chunk, _ = self._ensure_chunk(cx, cy, save=True)
            return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    # -------------------------------------------------------------- actors

    def move_player_result(
        self,
        dx: int,
        dy: int,
        *,
        view: tuple[int, int] | None = None,
    ) -> MoveOutcome:
        """Move the human one step and return the full outcome.

        ``move_player`` keeps the historical boolean return value for callers
        that only care whether a step happened. The HTTP client uses this
        method so it can report the precise block reason.
        """
        with self._lock:
            outcome = self._actor_manager.move_human(dx, dy)
            if outcome.generated:
                self._bump_revision(outcome.generated)
            if not outcome.moved:
                if outcome.generated:
                    self.save()
                return outcome
            self._bump_revision(1)
            if view is not None:
                cols, rows = view
                self.ensure_view(cols, rows, save=False)
            self.save()
            return outcome

    def move_player(self, dx: int, dy: int, *, view: tuple[int, int] | None = None) -> bool:
        """Move the human one grid step if the destination is walkable and free."""
        return self.move_player_result(dx, dy, view=view).moved == 1

    def join_companion(self, name: str | None = None) -> tuple[Companion, bool]:
        """Join or reuse the AI companion, spawning beside the human if needed."""
        with self._lock:
            outcome = self._actor_manager.join_companion(name)
            if outcome.generated:
                self._bump_revision(outcome.generated)
            if outcome.created or outcome.renamed:
                self._bump_revision(1)
                self.save()
            elif outcome.generated:
                self.save()
            return outcome.companion, outcome.created

    def move_companion(self, dx: int, dy: int, steps: int = 1) -> dict[str, Any]:
        """Move the AI companion repeatedly in one unit direction until stopped."""
        with self._lock:
            outcome = self._actor_manager.move_companion(dx, dy, steps)
            if outcome.generated:
                self._bump_revision(outcome.generated)
            if outcome.moved:
                self._bump_revision(1)
                self.save()
            elif outcome.generated:
                self.save()
            return {"moved": outcome.moved, "blocked": outcome.blocked}

    def set_companion_speech(self, text: str, duration: float = 8.0) -> None:
        with self._lock:
            self._actor_manager.set_companion_speech(text, duration)
            self._bump_revision(1)

    def active_companion_speech(self) -> str | None:
        with self._lock:
            return self._actor_manager.active_companion_speech()

    # -------------------------------------------------------------- AI snapshot

    def api_snapshot(self, view_width: int = 21, view_height: int = 11) -> dict[str, Any]:
        """Return the canonical state consumed by the AI companion tools.

        Building the local view may generate and save missing chunks, so this
        is not a strictly read-only operation.
        """
        for label, value in (("view_width", view_width), ("view_height", view_height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{label} must be an integer")
        if view_width < 1 or view_height < 1:
            raise ValueError("view dimensions must be positive")
        if view_width > 61 or view_height > 31:
            raise ValueError("view dimensions are too large")

        with self._lock:
            companion = self._actor_manager.companion
            human_actor = self._actor_manager.human
            if companion is not None:
                center_x, center_y = companion.x, companion.y
            else:
                center_x, center_y = human_actor.x, human_actor.y
            x0 = center_x - view_width // 2
            y0 = center_y - view_height // 2
            tiles = [
                [self.tile_code(x0 + col, y0 + row) for col in range(view_width)]
                for row in range(view_height)
            ]
            walkable = [
                [is_walkable(code) for code in row]
                for row in tiles
            ]

            human = human_actor.to_dict()
            human["chunkX"] = human_actor.x // CHUNK_SIZE
            human["chunkY"] = human_actor.y // CHUNK_SIZE
            companion_payload = None
            human_offset = None
            if companion is not None:
                companion_payload = companion.to_dict()
                companion_payload["chunkX"] = companion.x // CHUNK_SIZE
                companion_payload["chunkY"] = companion.y // CHUNK_SIZE
                human_offset = {"dx": human_actor.x - companion.x, "dy": human_actor.y - companion.y}
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "human": human,
                "companion": companion_payload,
                "humanOffset": human_offset,
                "view": {
                    "x0": x0,
                    "y0": y0,
                    "width": view_width,
                    "height": view_height,
                    "tiles": tiles,
                    "walkable": walkable,
                },
            }

    def observation_snapshot(self, radius: int = 2) -> dict[str, Any]:
        """Return the compact observation used by API v2 watchers.

        Unlike :meth:`api_snapshot`, this omits the full viewport and includes
        only the tiles inside ``radius`` around the companion. The area is
        ``None`` until a companion has joined. Reading it can still generate
        and save nearby chunks.
        """
        if isinstance(radius, bool) or not isinstance(radius, int):
            raise ValueError("radius must be an integer")
        if radius < 1 or radius > 8:
            raise ValueError("radius must be between 1 and 8")

        with self._lock:
            human_actor = self._actor_manager.human
            companion = self._actor_manager.companion
            human_payload = {
                "x": human_actor.x,
                "y": human_actor.y,
                "steps": human_actor.steps,
            }
            companion_payload = None
            human_offset = None
            area = None
            if companion is not None:
                companion_payload = {
                    "name": companion.name,
                    "x": companion.x,
                    "y": companion.y,
                    "steps": companion.steps,
                }
                human_offset = {
                    "dx": human_actor.x - companion.x,
                    "dy": human_actor.y - companion.y,
                }
                width = radius * 2 + 1
                x0 = companion.x - radius
                y0 = companion.y - radius
                tiles = [
                    [self.tile_code(x0 + col, y0 + row) for col in range(width)]
                    for row in range(width)
                ]
                walkable = [
                    [is_walkable(code) for code in row]
                    for row in tiles
                ]
                area = {
                    "x0": x0,
                    "y0": y0,
                    "width": width,
                    "height": width,
                    "tiles": tiles,
                    "walkable": walkable,
                }
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "human": human_payload,
                "companion": companion_payload,
                "humanOffset": human_offset,
                "radius": radius,
                "area": area,
            }

    # -------------------------------------------------------------- desktop client

    def client_snapshot(
        self,
        view_width: int = 33,
        view_height: int = 20,
    ) -> dict[str, Any]:
        """Return the human-centered state rendered by the desktop client.

        The client must fetch the full viewport plus the speech bubble, because
        it does not own the World and may connect over a process boundary. The
        response still carries the same revision counter used by the AI API.
        """
        for label, value in (("view_width", view_width), ("view_height", view_height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{label} must be an integer")
        if view_width < 1 or view_height < 1:
            raise ValueError("view dimensions must be positive")
        if view_width > CLIENT_VIEW_MAX_WIDTH or view_height > CLIENT_VIEW_MAX_HEIGHT:
            raise ValueError("view dimensions are too large")

        with self._lock:
            generated = self.ensure_view(view_width, view_height)
            human_actor = self._actor_manager.human
            companion = self._actor_manager.companion
            x0 = human_actor.x - view_width // 2
            y0 = human_actor.y - view_height // 2
            tiles = [
                [self.tile_code(x0 + col, y0 + row) for col in range(view_width)]
                for row in range(view_height)
            ]
            human = human_actor.to_dict()
            human["chunkX"] = human_actor.x // CHUNK_SIZE
            human["chunkY"] = human_actor.y // CHUNK_SIZE
            companion_payload = None
            human_offset = None
            speech = None
            if companion is not None:
                companion_payload = companion.to_dict()
                companion_payload["chunkX"] = companion.x // CHUNK_SIZE
                companion_payload["chunkY"] = companion.y // CHUNK_SIZE
                human_offset = {
                    "dx": human_actor.x - companion.x,
                    "dy": human_actor.y - companion.y,
                }
                speech = self._actor_manager.active_companion_speech()
            walkable = [
                [is_walkable(code) for code in row]
                for row in tiles
            ]
            return {
                "worldId": self.world_id,
                "name": self.name,
                "worldName": self.name,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "lastViewGenerated": generated,
                "human": human,
                "companion": companion_payload,
                "humanOffset": human_offset,
                "speech": speech,
                "view": {
                    "x0": x0,
                    "y0": y0,
                    "width": view_width,
                    "height": view_height,
                    "tiles": tiles,
                    "walkable": walkable,
                },
                "savePath": str(self.save_path),
                "updatedAt": self.updated_at,
            }

    # -------------------------------------------------------------- persistence

    def save(self) -> None:
        with self._lock:
            self.updated_at = _utc_now()
            human = self._actor_manager.human
            companion = self._actor_manager.companion
            payload = {
                "format": SAVE_FORMAT,
                "worldId": self.world_id,
                "name": self.name,
                "generator": GENERATOR_ID,
                "seed": self.seed,
                "chunkSize": CHUNK_SIZE,
                "player": human.to_dict(),
                "companion": companion.to_dict() if companion is not None else None,
                "chunks": self._chunk_manager.save_payload(),
                "createdAt": self.created_at,
                "updatedAt": self.updated_at,
            }
            temp_path = self.save_path.with_name(self.save_path.name + ".tmp")
            try:
                self.save_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError as error:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise SaveError(f"无法写入存档 {self.save_path}: {error}") from error

            # Windows antivirus/indexers can hold the destination briefly. Retry
            # replacement instead of treating that sharing violation as fatal.
            last_error: OSError | None = None
            for attempt in range(_SAVE_REPLACE_ATTEMPTS):
                try:
                    os.replace(temp_path, self.save_path)
                    self.last_saved_at = time.time()
                    return
                except PermissionError as error:
                    last_error = error
                    if attempt + 1 < _SAVE_REPLACE_ATTEMPTS:
                        time.sleep(_SAVE_REPLACE_DELAY_SECONDS)
                except OSError as error:
                    last_error = error
                    break

            # Keep the completed temporary payload for recovery if replacement
            # still fails, rather than deleting the only newer copy of the world.
            raise SaveError(
                f"无法替换存档 {self.save_path}: {last_error}；"
                f"最新数据暂时保留在 {temp_path}"
            ) from last_error
