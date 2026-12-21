"""Discovery and lifecycle for the manager's world list.

The game server owns one world file. The manager scans the legacy single-save
location plus one directory per world under ``saves/worlds``. This module has
no Qt or HTTP dependencies, so it can be tested and reused by other launchers.
"""

from __future__ import annotations

import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .errors import WorldError
from .paths import default_saves_dir
from .seeds import random_seed
from .world import World, normalize_world_name

DEFAULT_SAVES_DIR = default_saves_dir()


@dataclass(frozen=True, slots=True)
class WorldSummary:
    """One row in the management interface's world list."""

    id: str
    world_id: str | None
    name: str
    seed: str
    path: Path
    x: int
    y: int
    steps: int
    chunks: int
    companion_name: str | None
    created_at: str | None
    updated_at: str | None
    modified_at: float
    size_bytes: int
    error: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None


class WorldCatalog:
    """Lists, creates and deletes worlds managed under one saves directory."""

    def __init__(self, saves_dir: str | Path = DEFAULT_SAVES_DIR) -> None:
        self.saves_dir = Path(saves_dir)
        self.worlds_dir = self.saves_dir / "worlds"
        self.legacy_path = self.saves_dir / "adventure.json"

    # -------------------------------------------------------------- list

    def _entries(self) -> list[tuple[str, Path]]:
        entries: list[tuple[str, Path]] = []
        if self.legacy_path.is_file():
            entries.append(("adventure", self.legacy_path))
        if self.worlds_dir.is_dir():
            for child in sorted(self.worlds_dir.iterdir()):
                if not child.is_dir():
                    continue
                path = child / "world.json"
                if path.is_file():
                    entries.append((child.name, path))
        return entries

    def list_worlds(self) -> list[WorldSummary]:
        summaries = [self._read_summary(world_id, path) for world_id, path in self._entries()]
        summaries.sort(
            key=lambda summary: (
                summary.valid,
                summary.modified_at if summary.valid else 0.0,
                summary.name.casefold(),
            ),
            reverse=True,
        )
        return summaries

    def _read_summary(self, world_id: str, path: Path) -> WorldSummary:
        try:
            world = World.load(path)
        except (WorldError, OSError, ValueError) as error:
            try:
                modified_at = path.stat().st_mtime
                size_bytes = path.stat().st_size
            except OSError:
                modified_at = 0.0
                size_bytes = 0
            return WorldSummary(
                id=world_id,
                world_id=None,
                name=f"{world_id}（无法读取）",
                seed="",
                path=path,
                x=0,
                y=0,
                steps=0,
                chunks=0,
                companion_name=None,
                created_at=None,
                updated_at=None,
                modified_at=modified_at,
                size_bytes=size_bytes,
                error=str(error),
            )

        try:
            modified_at = path.stat().st_mtime
            size_bytes = path.stat().st_size
        except OSError:
            modified_at = 0.0
            size_bytes = 0
        return WorldSummary(
            id=world_id,
            world_id=world.world_id,
            name=world.name,
            seed=world.seed,
            path=path,
            x=world.x,
            y=world.y,
            steps=world.steps,
            chunks=world.chunk_count,
            companion_name=world.companion.name if world.companion is not None else None,
            created_at=world.created_at,
            updated_at=world.updated_at,
            modified_at=modified_at,
            size_bytes=size_bytes,
        )

    # -------------------------------------------------------------- create/delete

    def create_world(
        self,
        name: str,
        seed: str | None = None,
    ) -> WorldSummary:
        """Create a world directory and return its list entry.

        ``seed`` None means a random seed. The save file is written before this
        method returns, so the entry can be started immediately.
        """
        clean_name = normalize_world_name(name)
        # World.create performs the seed normalization and save validation.
        self.worlds_dir.mkdir(parents=True, exist_ok=True)
        world_id = self._new_world_id()
        world_dir = self.worlds_dir / world_id
        path = world_dir / "world.json"
        try:
            use_random = seed is None or (isinstance(seed, str) and seed.strip() == "")
            world = World.create(
                seed=random_seed() if use_random else seed,
                save_path=path,
                name=clean_name,
            )
        except BaseException:
            shutil.rmtree(world_dir, ignore_errors=True)
            raise
        return self._summary_from_world(world_id, world, path)

    def _new_world_id(self) -> str:
        for _ in range(20):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            candidate = f"{stamp}-{secrets.token_hex(3)}"
            if not (self.worlds_dir / candidate).exists():
                return candidate
        raise WorldError("无法为这个世界生成唯一目录，请稍后重试。")

    def _summary_from_world(self, world_id: str, world: World, path: Path) -> WorldSummary:
        stat = path.stat()
        return WorldSummary(
            id=world_id,
            world_id=world.world_id,
            name=world.name,
            seed=world.seed,
            path=path,
            x=world.x,
            y=world.y,
            steps=world.steps,
            chunks=world.chunk_count,
            companion_name=world.companion.name if world.companion is not None else None,
            created_at=world.created_at,
            updated_at=world.updated_at,
            modified_at=stat.st_mtime,
            size_bytes=stat.st_size,
        )

    def delete_world(self, summary: WorldSummary) -> None:
        """Delete one world; files outside this catalog are rejected."""
        path = summary.path.resolve()
        legacy = self.legacy_path.resolve()
        worlds_root = self.worlds_dir.resolve()
        if path == legacy:
            path.unlink(missing_ok=True)
            return
        if path.name != "world.json" or worlds_root not in path.parents:
            raise ValueError("这个存档不在当前世界目录中，拒绝删除。")
        shutil.rmtree(path.parent)
