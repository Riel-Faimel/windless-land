"""One-time migration of terrain-v1 worlds to terrain-v2.

The new terrain model recomputes elevation, climate and hydrology from plates;
chunks produced by terrain-v1 cannot be stitched onto it.  This tool backs up
each legacy world, clears its chunks, switches the generator, and relocates
actors to the nearest walkable cells under the new generator.  World ID,
name, seed and actor identity are retained.

Usage:
    python -m adventure.terrain.tools.migrate_worlds
    python -m adventure.terrain.tools.migrate_worlds --saves-dir saves --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from ...paths import default_saves_dir
from ...seeds import normalize_seed
from ...world import SAVE_FORMAT, World
from ..core.chunk import CHUNK_SIZE
from ..core.generators import get_generator
from ..core.manager import ChunkManager

LEGACY_GENERATOR = "terrain-v1"
TARGET_GENERATOR = "terrain-v2"
BACKUP_SUFFIX = ".terrain-v1.bak"


class MigrationError(RuntimeError):
    """A world could not be migrated safely."""


def _read_world(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MigrationError(f"无法读取存档 {path}: {error}") from error
    if not isinstance(payload, dict):
        raise MigrationError("存档顶层必须是一个对象。")
    return payload


def _migrated_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    generator_id = payload.get("generator")
    if generator_id == TARGET_GENERATOR:
        return None
    if generator_id != LEGACY_GENERATOR:
        raise MigrationError(f"不支持的生成器 {generator_id!r}")
    if payload.get("format") != SAVE_FORMAT:
        raise MigrationError(f"不支持的存档格式 {payload.get('format')!r}")
    if payload.get("chunkSize") != CHUNK_SIZE:
        raise MigrationError(f"不支持的区块大小 {payload.get('chunkSize')!r}")

    seed = normalize_seed(payload.get("seed"))
    raw_actors = payload.get("actors")
    if not isinstance(raw_actors, list) or not raw_actors:
        raise MigrationError("存档缺少非空的 actors 列表。")
    generator = get_generator(TARGET_GENERATOR)
    manager = ChunkManager(seed, generator=generator)
    occupied: set[tuple[int, int]] = set()
    relocated: list[dict[str, Any]] = []
    for raw_actor in raw_actors:
        if not isinstance(raw_actor, dict):
            raise MigrationError("角色项必须是对象。")
        old_x = raw_actor.get("x")
        old_y = raw_actor.get("y")
        if isinstance(old_x, bool) or not isinstance(old_x, int):
            raise MigrationError("角色缺少整数 x。")
        if isinstance(old_y, bool) or not isinstance(old_y, int):
            raise MigrationError("角色缺少整数 y。")
        spawn = manager.find_walkable_near(
            old_x, old_y, max_radius=32, occupied=occupied
        )
        if spawn is None:
            spawn = manager.find_initial_walkable(occupied=occupied)
        if spawn is None:
            raise MigrationError("找不到可用的陆地出生点。")
        occupied.add(spawn)
        updated = dict(raw_actor)
        updated["x"], updated["y"] = spawn
        relocated.append(updated)

    upgraded = dict(payload)
    upgraded["generator"] = TARGET_GENERATOR
    upgraded["actors"] = relocated
    upgraded["chunks"] = {}
    return upgraded


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def migrate_world_file(path: Path, *, dry_run: bool = False) -> str:
    """Migrate one world file; return a short status line."""
    path = Path(path)
    payload = _read_world(path)
    upgraded = _migrated_payload(payload)
    if upgraded is None:
        return f"skip (already {TARGET_GENERATOR}): {path}"
    if dry_run:
        return f"would migrate: {path}"

    temp_path = path.with_name(path.name + ".terrain-v2.tmp")
    backup_path = path.with_name(path.name + BACKUP_SUFFIX)
    try:
        _write_json(temp_path, upgraded)
        # Let the normal loader validate the migrated payload before touching
        # the original file or its backup.
        World.load(temp_path)
        shutil.copy2(path, backup_path)
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return f"migrated: {path} (backup {backup_path.name})"


def _default_world_paths(saves_dir: Path) -> list[Path]:
    return sorted((saves_dir / "worlds").glob("*/world.json"))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="world.json files; defaults to worlds under --saves-dir",
    )
    parser.add_argument(
        "--saves-dir",
        type=Path,
        default=default_saves_dir(),
        help="root saves directory (default: application data directory)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report migrations without changing files",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    paths = list(args.paths) if args.paths else _default_world_paths(args.saves_dir)
    if not paths:
        print(f"no terrain-v1 worlds found under {args.saves_dir}", file=sys.stderr)
        return 1
    had_error = False
    for path in paths:
        try:
            print(migrate_world_file(path, dry_run=args.dry_run))
        except Exception as error:
            had_error = True
            print(f"error: {path}: {error}", file=sys.stderr)
    return 1 if had_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
