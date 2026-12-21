"""The top-level world manager.

``World`` composes a terrain manager and an actor manager. It coordinates their
shared concerns (locking, revision accounting, persistence and snapshots) while
leaving chunk ownership and actor behavior to the managers themselves. Actors
are addressed by stable IDs; there is no special human or AI code path.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .actors import (
    DEFAULT_AI_NAME,
    DEFAULT_HUMAN_NAME,
    Actor,
    ActorManager,
    SpawnOutcome,
    normalize_actor_kind,
)
from .creatures import Creature, CreatureManager
from .entities import (
    HARVEST_ITEM_ID,
    Entity,
    EntityManager,
)
from .errors import SaveError, WorldError
from .seeds import normalize_seed, random_seed
from .terrain import (
    CHUNK_SIZE,
    DEFAULT_GENERATOR_ID,
    Chunk,
    ChunkManager,
    get_generator,
    parse_chunk_key,
)
from .terrain.root.derive import SeedTree

SAVE_FORMAT = 5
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


def _coerce_timestamp(value: Any, label: str = "now") -> float:
    """Validate an explicit wall-clock timestamp used by tick/harvest."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _listener_change_count(result: Any) -> int:
    if result is True:
        return 1
    if result is False or result is None:
        return 0
    if isinstance(result, int) and not isinstance(result, bool):
        return max(0, result)
    return 0


class _WorldTerrainProbe:
    """ActorManager terrain probe that also enforces blocking entities."""

    __slots__ = ("_world",)

    def __init__(self, world: "World") -> None:
        self._world = world

    def probe_walkable(self, x: int, y: int) -> tuple[bool, bool]:
        return self._world._probe_surface(x, y)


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
        actors: Iterable[Actor] | None = None,
        generator_id: str | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
        entities: Mapping[str, Any] | None = None,
        creatures: Mapping[str, Any] | None = None,
        raspberry_regrow_seconds: float | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._revision_condition = threading.Condition(self._lock)
        self._generator = get_generator(
            DEFAULT_GENERATOR_ID if generator_id is None else generator_id
        )
        self._chunk_manager = ChunkManager(
            seed=seed,
            chunks=chunks,
            generator=self._generator,
        )
        if actors is None:
            spawn = self._chunk_manager.find_initial_walkable()
            if spawn is None:
                raise WorldError("Unable to find a walkable starting cell in the generated world.")
            default_actors = [
                Actor(str(uuid.uuid4()), "human", DEFAULT_HUMAN_NAME, spawn[0], spawn[1], 0)
            ]
        else:
            default_actors = list(actors)
        self._seed_tree = SeedTree(self.seed_int, self.generator_id)
        self._entity_manager = EntityManager(
            self._seed_tree,
            self._chunk_manager,
            state=entities,
            regrow_seconds=raspberry_regrow_seconds,
        )
        self._creature_manager = CreatureManager(
            self._seed_tree,
            self._chunk_manager,
            tree_at=lambda x, y: self._entity_manager.blocking_at(x, y) is not None,
            state=creatures,
        )
        self._actor_manager = ActorManager(
            default_actors, terrain=_WorldTerrainProbe(self)
        )
        self._dirty = False
        self._tick_listeners: list[Callable[[Any, float], Any]] = []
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
    def entity_manager(self) -> EntityManager:
        """The composed entity manager (read-only facade)."""
        return self._entity_manager

    @property
    def creature_manager(self) -> CreatureManager:
        """The composed creature manager (read-only facade)."""
        return self._creature_manager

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
        generator_id: str | None = None,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
        seed_text = random_seed() if seed is None else normalize_seed(seed)
        world = cls(
            seed=seed_text,
            save_path=save_path,
            name=name,
            world_id=world_id,
            generator_id=generator_id,
            raspberry_regrow_seconds=raspberry_regrow_seconds,
        )
        # The spawn chunk is the first "visible" region; its entities and
        # creatures are materialized immediately so a new world already owns
        # their authoritative state.  Other chunks stay lazy.
        with world._lock:
            spawn_actor = world.actors[0]
            world._populate_chunk(
                spawn_actor.x // CHUNK_SIZE,
                spawn_actor.y // CHUNK_SIZE,
            )
        world.save()
        return world

    @classmethod
    def open_or_create(
        cls,
        save_path: str | Path,
        *,
        seed: str | None = None,
        force_new: bool = False,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
        path = Path(save_path)
        if force_new or not path.exists():
            return cls.create(
                seed=seed,
                save_path=path,
                raspberry_regrow_seconds=raspberry_regrow_seconds,
            )
        return cls.load(
            path, raspberry_regrow_seconds=raspberry_regrow_seconds
        )

    @classmethod
    def load(
        cls,
        save_path: str | Path,
        *,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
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
        if isinstance(save_format, bool) or save_format != SAVE_FORMAT:
            raise SaveError(
                f"不支持的存档格式 {save_format!r}；当前需要 format {SAVE_FORMAT}。"
            )
        raw_generator = payload.get("generator")
        try:
            generator = get_generator(raw_generator)
        except ValueError as error:
            raise SaveError(
                f"不支持的生成器 {raw_generator!r}：{error}"
            ) from error
        if payload.get("chunkSize") != CHUNK_SIZE:
            raise SaveError(f"不支持的区块大小；当前需要 {CHUNK_SIZE}。")
        try:
            seed = normalize_seed(payload.get("seed"))
        except WorldError as error:
            raise SaveError(f"存档中的种子无效: {error}") from error
        try:
            world_name = normalize_world_name(payload.get("worldName"))
        except ValueError as error:
            raise SaveError(f"存档中的 worldName 无效: {error}") from error
        try:
            world_id = normalize_world_id(payload.get("worldId"))
        except ValueError as error:
            raise SaveError(f"存档中的 worldId 无效: {error}") from error
        raw_created_at = payload.get("createdAt")
        created_at = raw_created_at if isinstance(raw_created_at, str) else None

        raw_chunks = payload.get("chunks")
        if not isinstance(raw_chunks, dict):
            raise SaveError("存档缺少 chunks 对象。")
        chunks: dict[tuple[int, int], Chunk] = {}
        for key, chunk_payload in raw_chunks.items():
            try:
                cx, cy = parse_chunk_key(key)
                chunk = Chunk.from_dict(cx, cy, chunk_payload)
                generator.registry.validate_chunk(chunk)
                chunks[(cx, cy)] = chunk
            except (TypeError, ValueError) as error:
                raise SaveError(f"存档中的区块 {key!r} 无效: {error}") from error

        raw_actors = payload.get("actors")
        if not isinstance(raw_actors, list) or not raw_actors:
            raise SaveError("存档缺少非空的 actors 列表。")
        actors: list[Actor] = []
        actor_ids: set[str] = set()
        try:
            for actor_payload in raw_actors:
                actor = Actor.from_dict(actor_payload)
                if actor.actor_id in actor_ids:
                    raise ValueError(f"duplicate actorId {actor.actor_id!r}")
                actor_ids.add(actor.actor_id)
                actors.append(actor)
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的角色无效: {error}") from error

        updated_at = payload.get("updatedAt")
        try:
            world = cls(
                seed=seed,
                save_path=path,
                name=world_name,
                world_id=world_id,
                chunks=chunks,
                actors=actors,
                generator_id=generator.id,
                created_at=created_at,
                updated_at=updated_at if isinstance(updated_at, str) else None,
                entities=payload.get("entities"),
                creatures=payload.get("creatures"),
                raspberry_regrow_seconds=raspberry_regrow_seconds,
            )
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的实体或生物数据无效: {error}") from error
        return world

    # -------------------------------------------------------------- geometry

    @property
    def seed(self) -> str:
        return self._chunk_manager.seed

    @property
    def seed_int(self) -> int:
        return self._chunk_manager.seed_int

    @property
    def generator_id(self) -> str:
        return self._generator.id

    @property
    def generator(self):
        return self._generator

    @property
    def actors(self) -> tuple[Actor, ...]:
        return self._actor_manager.actors

    @property
    def actor_count(self) -> int:
        return self._actor_manager.actor_count

    def actor(self, actor_id: str) -> Actor | None:
        return self._actor_manager.get(actor_id)

    def require_actor(self, actor_id: str) -> Actor:
        return self._actor_manager.require(actor_id)

    @property
    def entities(self) -> tuple[Entity, ...]:
        with self._lock:
            return self._entity_manager.entities

    @property
    def creatures(self) -> tuple[Creature, ...]:
        with self._lock:
            return self._creature_manager.creatures

    def entity(self, entity_id: str) -> Entity | None:
        with self._lock:
            return self._entity_manager.get(entity_id)

    def creature(self, creature_id: str) -> Creature | None:
        with self._lock:
            return self._creature_manager.get(creature_id)

    @property
    def raspberry_regrow_seconds(self) -> float:
        return self._entity_manager.regrow_seconds

    @raspberry_regrow_seconds.setter
    def raspberry_regrow_seconds(self, value: Any) -> None:
        with self._lock:
            self._entity_manager.regrow_seconds = value

    @property
    def chunk_count(self) -> int:
        with self._lock:
            return self._chunk_manager.count

    # -------------------------------------------------------------- revisions

    def _bump_revision(self, count: int = 1) -> None:
        if count <= 0:
            return
        self.revision += count
        self._revision_condition.notify_all()

    def wait_for_revision_change(
        self,
        revision: int,
        timeout: float | None = None,
    ) -> bool:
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
        """Generate missing chunks and lazily populate their entities/creatures."""
        with self._lock:
            created = self._chunk_manager.ensure_rect(x0, y0, width, height)
            populated = self._populate_rect(x0, y0, width, height)
            if created:
                self._bump_revision(created)
                self.last_view_generated = created
            else:
                self.last_view_generated = 0
            if (created or populated) and save:
                self.save()
            return created

    def _actor_positions(self) -> set[tuple[int, int]]:
        return {(actor.x, actor.y) for actor in self._actor_manager.actors}

    def _populate_chunk(
        self,
        cx: int,
        cy: int,
        *,
        populate_entities: bool = True,
        populate_creatures: bool = True,
    ) -> bool:
        """Lazily materialize one chunk's population; return whether it changed."""
        with self._lock:
            chunk, created = self._chunk_manager.ensure_chunk(cx, cy)
            if created:
                self._bump_revision(1)
                self._dirty = True
            occupied = self._actor_positions()
            changed = False
            if populate_entities and self._entity_manager.populate_chunk(chunk, occupied):
                changed = True
            if populate_creatures and self._creature_manager.populate_chunk(chunk, occupied):
                changed = True
            if changed:
                self._bump_revision(1)
                self._dirty = True
            return changed

    def _populate_rect(self, x0: int, y0: int, width: int, height: int) -> bool:
        with self._lock:
            cx0, cy0 = x0 // CHUNK_SIZE, y0 // CHUNK_SIZE
            cx1, cy1 = (x0 + width - 1) // CHUNK_SIZE, (y0 + height - 1) // CHUNK_SIZE
            changed = False
            for cy in range(cy0, cy1 + 1):
                for cx in range(cx0, cx1 + 1):
                    if self._populate_chunk(cx, cy):
                        changed = True
            return changed

    def _probe_surface(self, x: int, y: int) -> tuple[bool, bool]:
        """Terrain + tree blocking probe used by actors and ground creatures."""
        with self._lock:
            walkable, created = self._chunk_manager.probe_walkable(x, y)
            if walkable:
                self._populate_chunk(x // CHUNK_SIZE, y // CHUNK_SIZE)
                if self._entity_manager.blocking_at(x, y) is not None:
                    walkable = False
            return walkable, created

    def _probe_creature_surface(self, x: int, y: int) -> tuple[bool, bool]:
        """Ground-creature probe: never spawns more creatures while wandering."""
        with self._lock:
            walkable, created = self._chunk_manager.probe_walkable(x, y)
            if walkable:
                self._populate_chunk(
                    x // CHUNK_SIZE,
                    y // CHUNK_SIZE,
                    populate_creatures=False,
                )
                if self._entity_manager.blocking_at(x, y) is not None:
                    walkable = False
            return walkable, created

    def tile_code(self, x: int, y: int) -> int:
        with self._lock:
            cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
            chunk, _ = self._ensure_chunk(cx, cy, save=True)
            return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    # -------------------------------------------------------------- entities / creatures

    def entities_at(self, x: int, y: int) -> tuple[Entity, ...]:
        """Return entities on one cell, materializing that chunk if needed."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._entity_manager.entities_at(x, y)

    def blocking_entity_at(self, x: int, y: int) -> Entity | None:
        """Return a tree blocking one cell, or None (bushes do not block)."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._entity_manager.blocking_at(x, y)

    def creatures_at(self, x: int, y: int) -> tuple[Creature, ...]:
        """Return creatures currently standing on one cell."""
        with self._lock:
            return self._creature_manager.at(x, y)

    def harvest_for_actor(
        self,
        actor_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Pick the first mature raspberry bush on the actor's cell or a neighbor.

        The return payload is ``{"item": "raspberry", "count": 1, "source": {...}}``
        where ``source`` is the updated bush payload, or ``None`` when no mature
        bush is reachable.  The inventory layer owns what happens to the item.
        """
        current = time.time() if now is None else _coerce_timestamp(now)
        with self._lock:
            actor = self.require_actor(actor_id)
            revision_before = self.revision
            self.ensure_rect(actor.x - 1, actor.y - 1, 3, 3, save=False)
            harvested = self._entity_manager.harvest_near(
                actor.x,
                actor.y,
                current,
                self._entity_manager.regrow_seconds,
            )
            if harvested is None:
                if self.revision != revision_before:
                    self._dirty = True
                    self.save()
                return None
            self._bump_revision(1)
            self._dirty = True
            self.save()
            return {
                "item": HARVEST_ITEM_ID,
                "count": 1,
                "source": harvested.to_dict(),
            }

    def harvest_entity_at(
        self,
        actor_id: str,
        x: int,
        y: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Pick a mature raspberry bush on one exact cell (interaction wiring).

        The inventory layer's interact loop can call this once per candidate
        cell; the return shape matches :meth:`harvest_for_actor`, or ``None``
        when the cell has no mature raspberry bush.  The actor must exist, but
        the cell is not required to be the actor's own or adjacent cell.
        """
        current = time.time() if now is None else _coerce_timestamp(now)
        with self._lock:
            self.require_actor(actor_id)
            revision_before = self.revision
            self.ensure_rect(x, y, 1, 1, save=False)
            harvested = self._entity_manager.harvest_at(
                x,
                y,
                current,
                self._entity_manager.regrow_seconds,
            )
            if harvested is None:
                if self.revision != revision_before:
                    self._dirty = True
                    self.save()
                return None
            self._bump_revision(1)
            self._dirty = True
            self.save()
            return {
                "item": HARVEST_ITEM_ID,
                "count": 1,
                "source": harvested.to_dict(),
            }

    # -------------------------------------------------------------- shared simulation

    @property
    def has_unsaved_changes(self) -> bool:
        with self._lock:
            return self._dirty

    def add_tick_listener(self, listener: Callable[["World", float], Any]) -> Callable:
        """Run *listener(world, now)* on every ``tick``.

        A listener returns the number of state changes it made (or a boolean);
        ``tick`` includes that in its revision bump.  This is the extension
        point for other periodic server systems such as flower regrowth.
        """
        if not callable(listener):
            raise TypeError("tick listener must be callable")
        with self._lock:
            self._tick_listeners.append(listener)
        return listener

    def remove_tick_listener(self, listener: Callable[["World", float], Any]) -> None:
        with self._lock:
            self._tick_listeners.remove(listener)

    def tick(self, now: float | None = None) -> dict[str, Any]:
        """Advance server-authoritative entities and creatures to wall-clock *now*.

        The tick is explicit and never starts a background thread; the server
        process owns the shared :class:`WorldSimulation` loop.  Tick changes do
        not write the save file; the simulation loop saves on its own cadence.
        """
        current = time.time() if now is None else _coerce_timestamp(now)
        with self._lock:
            revision_before = self.revision
            regrown = self._entity_manager.regrow(current)
            outcome = self._creature_manager.advance(
                current, self._probe_creature_surface
            )
            if regrown:
                self._bump_revision(regrown)
            if outcome.changed or outcome.generated:
                self._bump_revision(outcome.changed + outcome.generated)
            if regrown or outcome.changed or outcome.generated:
                self._dirty = True
            listener_changes = 0
            for listener in tuple(self._tick_listeners):
                listener_changes += _listener_change_count(listener(self, current))
            if listener_changes:
                self._bump_revision(listener_changes)
                self._dirty = True
            return {
                "changed": self.revision != revision_before,
                "revision": self.revision,
                "bushesRegrown": regrown,
                "creaturesChanged": outcome.changed,
                "creaturesMoved": outcome.moved,
                "generatedChunks": outcome.generated,
                "listenerChanges": listener_changes,
            }

    # -------------------------------------------------------------- actor operations

    def add_actor(
        self,
        kind: str,
        name: str | None = None,
        *,
        actor_id: str | None = None,
        anchor_actor_id: str | None = None,
    ) -> SpawnOutcome:
        """Spawn a new actor near an existing one and persist it."""
        clean_kind = normalize_actor_kind(kind)
        default_name = DEFAULT_AI_NAME if clean_kind == "ai" else DEFAULT_HUMAN_NAME
        with self._lock:
            outcome = self._actor_manager.spawn(
                clean_kind,
                default_name if name is None else name,
                actor_id=actor_id,
                anchor_actor_id=anchor_actor_id,
            )
            if outcome.generated:
                self._bump_revision(outcome.generated)
            self._bump_revision(1)
            self.save()
            return outcome

    def rename_actor(self, actor_id: str, name: str) -> Actor:
        with self._lock:
            actor = self._actor_manager.rename(actor_id, name)
            self._bump_revision(1)
            self.save()
            return actor

    def apply_command(self, actor_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
        """Apply one generic command to one actor.

        Supported commands are ``move`` (dx/dy, optional steps) and ``say``
        (text, optional duration). The command envelope is the same for every
        actor kind and every controller.
        """
        if not isinstance(command, Mapping):
            raise ValueError("command must be an object")
        action = command.get("action")
        if not isinstance(action, str) or action == "":
            raise ValueError("command.action must be a non-empty string")
        with self._lock:
            if action == "move":
                allowed = {"action", "dx", "dy", "steps"}
                unknown = set(command) - allowed
                if unknown:
                    raise ValueError(f"unknown move fields: {', '.join(sorted(unknown))}")
                outcome = self._actor_manager.move(
                    actor_id,
                    command.get("dx"),
                    command.get("dy"),
                    command.get("steps", 1),
                )
                if outcome.generated:
                    self._bump_revision(outcome.generated)
                if outcome.moved:
                    self._bump_revision(1)
                if outcome.moved or outcome.generated or self._dirty:
                    self.save()
                return {
                    "actorId": outcome.actor.actor_id,
                    "action": "move",
                    "result": {
                        "moved": outcome.moved,
                        "blockedBy": outcome.blocked.to_dict() if outcome.blocked is not None else None,
                        "generated": outcome.generated,
                    },
                    "revision": self.revision,
                    "actor": self._actor_payload(outcome.actor),
                }
            if action == "say":
                allowed = {"action", "text", "duration"}
                unknown = set(command) - allowed
                if unknown:
                    raise ValueError(f"unknown say fields: {', '.join(sorted(unknown))}")
                text = self._actor_manager.set_speech(
                    actor_id,
                    command.get("text"),
                    command.get("duration", 8.0),
                )
                self._bump_revision(1)
                return {
                    "actorId": actor_id,
                    "action": "say",
                    "text": text,
                    "revision": self.revision,
                }
            raise ValueError(f"unknown actor command action {action!r}")

    # -------------------------------------------------------------- snapshots

    def _actor_payload(self, actor: Actor) -> dict[str, Any]:
        payload = actor.to_dict()
        payload["chunkX"] = actor.x // CHUNK_SIZE
        payload["chunkY"] = actor.y // CHUNK_SIZE
        payload["speech"] = self._actor_manager.active_speech(actor.actor_id)
        return payload

    def _actors_payload(self) -> list[dict[str, Any]]:
        return [self._actor_payload(actor) for actor in self._actor_manager.actors]

    def _rect_tiles(self, x0: int, y0: int, width: int, height: int) -> tuple[list[list[int]], list[list[bool]]]:
        tiles = [
            [self._chunk_manager.tile_code(x0 + col, y0 + row) for col in range(width)]
            for row in range(height)
        ]
        walkable = [[self._chunk_manager.is_walkable(code) for code in row] for row in tiles]
        return tiles, walkable

    def world_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "actors": self._actors_payload(),
            }

    def view_snapshot(
        self,
        center_actor_id: str,
        view_width: int = 21,
        view_height: int = 11,
    ) -> dict[str, Any]:
        """Return a full viewport centered on one actor."""
        for label, value in (("view_width", view_width), ("view_height", view_height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{label} must be an integer")
        if view_width < 1 or view_height < 1:
            raise ValueError("view dimensions must be positive")
        if view_width > CLIENT_VIEW_MAX_WIDTH or view_height > CLIENT_VIEW_MAX_HEIGHT:
            raise ValueError("view dimensions are too large")

        with self._lock:
            center = self.require_actor(center_actor_id)
            x0 = center.x - view_width // 2
            y0 = center.y - view_height // 2
            generated = self.ensure_rect(x0, y0, view_width, view_height)
            tiles, walkable = self._rect_tiles(x0, y0, view_width, view_height)
            x1 = x0 + view_width - 1
            y1 = y0 + view_height - 1
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "lastViewGenerated": generated,
                "selfActorId": center.actor_id,
                "self": self._actor_payload(center),
                "actors": self._actors_payload(),
                "entities": [
                    entity.to_dict()
                    for entity in self._entity_manager.in_rect(x0, y0, x1, y1)
                ],
                "creatures": [
                    creature.to_dict()
                    for creature in self._creature_manager.in_rect(x0, y0, x1, y1)
                ],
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

    def observation_snapshot(
        self,
        center_actor_id: str,
        radius: int = 2,
    ) -> dict[str, Any]:
        """Return the compact observation around one actor.

        The world metadata and full actor list are still returned, so a
        controller can detect a world switch even if its actor ID no longer
        exists in the new world.
        """
        if isinstance(radius, bool) or not isinstance(radius, int):
            raise ValueError("radius must be an integer")
        if radius < 1 or radius > 8:
            raise ValueError("radius must be between 1 and 8")

        with self._lock:
            center = self.actor(center_actor_id)
            area = None
            entities_payload: list[dict[str, Any]] = []
            creatures_payload: list[dict[str, Any]] = []
            if center is not None:
                width = radius * 2 + 1
                x0 = center.x - radius
                y0 = center.y - radius
                self.ensure_rect(x0, y0, width, width)
                tiles, walkable = self._rect_tiles(x0, y0, width, width)
                area = {
                    "x0": x0,
                    "y0": y0,
                    "width": width,
                    "height": width,
                    "tiles": tiles,
                    "walkable": walkable,
                }
                x1 = x0 + width - 1
                y1 = y0 + width - 1
                entities_payload = [
                    entity.to_dict()
                    for entity in self._entity_manager.in_rect(x0, y0, x1, y1)
                ]
                creatures_payload = [
                    creature.to_dict()
                    for creature in self._creature_manager.in_rect(x0, y0, x1, y1)
                ]
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "selfActorId": center.actor_id if center is not None else None,
                "self": self._actor_payload(center) if center is not None else None,
                "actors": self._actors_payload(),
                "entities": entities_payload,
                "creatures": creatures_payload,
                "radius": radius,
                "area": area,
            }

    # -------------------------------------------------------------- persistence

    def save(self) -> None:
        with self._lock:
            self.updated_at = _utc_now()
            payload = {
                "format": SAVE_FORMAT,
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "chunkSize": CHUNK_SIZE,
                "actors": [actor.to_dict() for actor in self._actor_manager.actors],
                "entities": self._entity_manager.to_payload(),
                "creatures": self._creature_manager.to_payload(),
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

            last_error: OSError | None = None
            for attempt in range(_SAVE_REPLACE_ATTEMPTS):
                try:
                    os.replace(temp_path, self.save_path)
                    self.last_saved_at = time.time()
                    self._dirty = False
                    return
                except PermissionError as error:
                    last_error = error
                    if attempt + 1 < _SAVE_REPLACE_ATTEMPTS:
                        time.sleep(_SAVE_REPLACE_DELAY_SECONDS)
                except OSError as error:
                    last_error = error
                    break

            raise SaveError(
                f"无法替换存档 {self.save_path}: {last_error}；"
                f"最新数据暂时保留在 {temp_path}"
            ) from last_error
