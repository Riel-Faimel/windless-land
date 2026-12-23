"""The top-level world manager.

``World`` composes a terrain manager, an independent post-terrain structure
layer, an entity manager and an actor manager. It coordinates their shared
concerns (locking, revision accounting, persistence and snapshots) while
leaving chunk ownership and actor behavior to the managers themselves. Actors
are addressed by stable IDs; there is no special human or AI code path.

View/observation snapshots include a derived, non-persisted ``solar`` object for
the center actor's column and seeded-layout latitude (see
:mod:`adventure.solar`); there is no global day/night or season state and
nothing about local solar time, latitude or season is written to the save.

Both snapshots also carry the center actor's ``body`` payload (five needs,
conditions and symptoms; see :mod:`adventure.body`).  The hidden health
aggregate is server-side only and is never part of a snapshot.
"""

from __future__ import annotations

import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .actors import (
    DEFAULT_AI_NAME,
    DEFAULT_HUMAN_NAME,
    MAX_ACTOR_MOVE_STEPS,
    Actor,
    ActorManager,
    SpawnOutcome,
    normalize_actor_kind,
)
from .accounts import (
    Account,
    AccountError,
    AccountStore,
    validate_password,
)
from .body import (
    BodyEnvironment,
    BodyStore,
    sleep_minimum_message,
    sleep_quality,
)
from . import chat as chat_module
from .chat import ChatLog, ChatMessage
from .creatures import Creature
from .ecology import (
    EcologyConfig,
    EcologyManager,
    EcologyRegistry,
)
from .entities import (
    HARVEST_ITEM_ID,
    TREE_KIND,
    Entity,
    EntityManager,
    EntityRegistry,
)
from .errors import SaveError, WorldError
from .inventory import (
    FLOWER_ITEM_ID,
    FLOWER_REGROWTH_SECONDS,
    HAND_SIZE,
    ITEM_DEFINITIONS,
    InventoryStore,
    RASPBERRY_ITEM_ID,
    TWIG_ITEM_ID,
    hand_container,
)
from .seeds import normalize_seed, random_seed
from .solar import SolarSnapshot
from .structures import (
    StructureBlock,
    StructureManager,
    StructureRegistry,
)
from .terrain import (
    CHUNK_SIZE,
    DEFAULT_GENERATOR_ID,
    LatitudeLayout,
    Chunk,
    ChunkManager,
    get_generator,
    parse_chunk_key,
)
from .terrain.root.derive import SeedTree
from .wire import WireDecodeError, WireEncodeError, pack_wire, unpack_wire

SAVE_FORMAT = 8
WORLD_SAVE_FILENAME = "world.msgpack"
ACCOUNT_GRACE_SECONDS = 30.0
CHAT_RADIUS = chat_module.CHAT_RADIUS
CHAT_HISTORY_LIMIT = chat_module.CHAT_HISTORY_LIMIT
CHAT_SNAPSHOT_LIMIT = chat_module.CHAT_SNAPSHOT_LIMIT
MAX_WORLD_NAME_LENGTH = 48
MAX_WORLD_ID_LENGTH = 128
CLIENT_VIEW_MAX_WIDTH = 161
CLIENT_VIEW_MAX_HEIGHT = 101
_SAVE_REPLACE_ATTEMPTS = 5
_SAVE_REPLACE_DELAY_SECONDS = 0.08

#: Flowering grass: terrain grass (id 0) with variant 2. Picking a flower turns
#: the tile into variant 1 (plain grass) and schedules the variant 2 regrowth.
FLOWER_TERRAIN_ID = 0
FLOWER_VARIANT = 2
FLOWER_PICKED_VARIANT = 1
#: Deterministic cells checked by ``interact``: the actor's own cell first, then
#: the 8 neighbours. Within one cell a harvestable entity is tried before a flower.
INTERACT_OFFSETS = (
    (0, 0),
    (1, 0),
    (-1, 0),
    (0, 1),
    (0, -1),
    (1, 1),
    (-1, 1),
    (1, -1),
    (-1, -1),
)

#: Terrain keys ``interact`` can drink from: fresh surface water, not ocean.
FRESH_WATER_TERRAIN_KEYS = frozenset({"river", "stream", "great_river"})
#: Any water terrain can never hold a campfire.
_WATER_TERRAIN_KEYS = FRESH_WATER_TERRAIN_KEYS | frozenset({"ocean"})

#: Seconds one tree takes to regrow a stripped twig (per tree entity).
TWIG_COOLDOWN_SECONDS = 120.0
#: Twigs consumed by one campfire built with ``use_item``.
CAMPFIRE_TWIG_COST = 3
#: Wall-clock seconds a lit campfire burns: 8 game hours at 1440 s/day.
CAMPFIRE_BURN_SECONDS = 480.0
#: Chebyshev radius credited as "near" a lit campfire (warmth + rest).
CAMPFIRE_RADIUS = 2
#: Adjacent cells tried for a new campfire, first free one wins: N,E,S,W,NE,NW,SE,SW.
CAMPFIRE_PLACEMENT_OFFSETS = (
    (0, -1),
    (1, 0),
    (0, 1),
    (-1, 0),
    (1, -1),
    (-1, -1),
    (1, 1),
    (-1, 1),
)
#: ``use_item`` need deltas (applied through the body API).
RASPBERRY_NUTRITION = 8.0
RASPBERRY_HYDRATION = 4.0
FLOWER_MORALE = 5.0
FRESH_WATER_HYDRATION = 12.0


@dataclass(frozen=True, slots=True)
class Campfire:
    """One lit, blocking campfire persisted in the world save."""

    campfire_id: str
    x: int
    y: int
    expires_at: float

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.campfire_id,
            "x": self.x,
            "y": self.y,
            "expiresAt": self.expires_at,
        }


def _normalize_campfire_payload(payload: Any) -> Campfire:
    """Validate one persisted/public campfire object."""
    if not isinstance(payload, Mapping):
        raise ValueError("campfire must be an object")
    if set(payload) != {"id", "x", "y", "expiresAt"}:
        raise ValueError(
            "campfire must contain exactly id, x, y and expiresAt"
        )
    campfire_id = payload["id"]
    if (
        not isinstance(campfire_id, str)
        or campfire_id.strip() == ""
        or len(campfire_id) > 128
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in campfire_id)
    ):
        raise ValueError("campfire id must be a non-empty printable string")
    x = payload["x"]
    y = payload["y"]
    for label, value in (("campfire.x", x), ("campfire.y", y)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{label} must be an integer")
    expires_at = payload["expiresAt"]
    if (
        isinstance(expires_at, bool)
        or not isinstance(expires_at, (int, float))
        or not math.isfinite(float(expires_at))
    ):
        raise ValueError("campfire.expiresAt must be a finite number")
    return Campfire(campfire_id, x, y, float(expires_at))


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
        inventories: InventoryStore | None = None,
        bodies: BodyStore | Mapping[str, Any] | None = None,
        chat: ChatLog | None = None,
        flower_regrowth: Mapping[tuple[int, int], float] | None = None,
        flower_regrowth_seconds: float | None = None,
        twig_cooldowns: Mapping[str, float] | None = None,
        campfires: Iterable[Mapping[str, Any]] | None = None,
        resting: Iterable[str] | None = None,
        entities: Mapping[str, Any] | None = None,
        entity_registry: EntityRegistry | None = None,
        structures: Mapping[str, Any] | None = None,
        structure_registry: StructureRegistry | None = None,
        ecology: Mapping[str, Any] | None = None,
        ecology_config: EcologyConfig | Mapping[str, Any] | None = None,
        ecology_clock: Callable[[], float] | None = None,
        ecology_registry: EcologyRegistry | None = None,
        interest_ttl_seconds: float | None = None,
        max_active_local_regions: int | None = None,
        raspberry_regrow_seconds: float | None = None,
        accounts: AccountStore | Mapping[str, Any] | None = None,
        account_grace_seconds: float = ACCOUNT_GRACE_SECONDS,
        account_clock: Callable[[], float] | None = None,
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
        # P9 hot-path cache: elevation-only land proxy for cells whose chunk is
        # still absent.  Existing chunks always take the exact terrain path;
        # a later view/entity chunk generation therefore bypasses stale data.
        self._creature_land_cache: dict[tuple[int, int], bool] = {}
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
        # The independent structure layer runs after terrain generation.  It
        # reads finalized terrain keys and pure field samples and never edits
        # chunks or participates in terrain arbitration.  World itself clears
        # flower state under materialized blocks in _populate_chunk.
        self._structure_manager = StructureManager(
            self._seed_tree,
            registry=structure_registry,
            terrain_key_for_code=self._terrain_key_for_code,
            field_sampler=self._field_sample_at,
            state=structures,
        )
        self._entity_manager = EntityManager(
            self._seed_tree,
            self._chunk_manager,
            state=entities,
            regrow_seconds=raspberry_regrow_seconds,
            registry=entity_registry,
            field_sampler=self._field_sample_at,
        )
        self._actor_manager = ActorManager(
            default_actors, terrain=_WorldTerrainProbe(self)
        )
        # Every actor owns one independent body.  A save carries the complete
        # body map; fresh worlds and newly spawned actors lazily get defaults.
        if bodies is None:
            self._bodies = BodyStore(self.seed)
        elif isinstance(bodies, BodyStore):
            self._bodies = bodies
        elif isinstance(bodies, Mapping):
            self._bodies = BodyStore.from_payload(
                bodies,
                [actor.actor_id for actor in self._actor_manager.actors],
                seed=self.seed,
            )
        else:
            raise TypeError("bodies must be a BodyStore, mapping or None")
        self._bodies.ensure(actor.actor_id for actor in self._actor_manager.actors)
        if accounts is None:
            resolved_accounts = AccountStore()
        elif isinstance(accounts, AccountStore):
            resolved_accounts = accounts
        elif isinstance(accounts, Mapping):
            resolved_accounts = AccountStore.from_payload(accounts)
        else:
            raise TypeError("accounts must be an AccountStore, mapping or None")
        self._accounts = resolved_accounts
        if (
            isinstance(account_grace_seconds, bool)
            or not isinstance(account_grace_seconds, (int, float))
            or not math.isfinite(float(account_grace_seconds))
            or float(account_grace_seconds) <= 0.0
        ):
            raise ValueError("account_grace_seconds must be a positive finite number")
        self.account_grace_seconds = float(account_grace_seconds)
        if account_clock is not None and not callable(account_clock):
            raise TypeError("account clock must be callable")
        self._account_clock = account_clock or time.monotonic
        for account in self._accounts:
            actor = self._actor_manager.get(account.actor_id)
            if actor is None or actor.actor_kind != account.kind:
                raise ValueError(
                    f"account {account.name!r} has no matching actor {account.actor_id!r}"
                )
            self._actor_manager.hide(account.actor_id)
            self._bodies.pause(account.actor_id)
        if ecology_config is None:
            resolved_config = EcologyConfig()
        elif isinstance(ecology_config, EcologyConfig):
            resolved_config = ecology_config
        elif isinstance(ecology_config, Mapping):
            resolved_config = EcologyConfig(**dict(ecology_config))
        else:
            raise TypeError("ecology_config must be an EcologyConfig, mapping or None")
        if interest_ttl_seconds is not None:
            resolved_config.interest_ttl_seconds = interest_ttl_seconds
        if max_active_local_regions is not None:
            resolved_config.max_active_local_regions = max_active_local_regions
        self._ecology = EcologyManager(
            self,
            registry=ecology_registry,
            config=resolved_config,
            clock=ecology_clock,
            state=ecology,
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
        # Newly spawned actors start with empty inventories; new saves always
        # write the inventories and flower_regrowth maps.
        self._inventories = (
            inventories if inventories is not None else InventoryStore()
        )
        if chat is not None and not isinstance(chat, ChatLog):
            raise TypeError("chat must be a ChatLog or None")
        self._chat = chat if chat is not None else ChatLog()
        seconds = (
            FLOWER_REGROWTH_SECONDS
            if flower_regrowth_seconds is None
            else flower_regrowth_seconds
        )
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, (int, float))
            or not math.isfinite(float(seconds))
            or float(seconds) <= 0
        ):
            raise ValueError("flower_regrowth_seconds must be a positive finite number")
        #: Wall-clock seconds until a picked flower cluster grows back.
        self.flower_regrowth_seconds = float(seconds)
        self._flower_regrowth: dict[tuple[int, int], float] = {}
        if flower_regrowth is not None:
            for cell, when in flower_regrowth.items():
                if (
                    not isinstance(cell, tuple)
                    or len(cell) != 2
                    or any(
                        isinstance(part, bool) or not isinstance(part, int)
                        for part in cell
                    )
                ):
                    raise ValueError(f"invalid flower regrowth cell {cell!r}")
                if (
                    isinstance(when, bool)
                    or not isinstance(when, (int, float))
                    or not math.isfinite(float(when))
                ):
                    raise ValueError(f"invalid flower regrowth time {when!r}")
                self._flower_regrowth[cell] = float(when)
        # --- survival hands state: campfires, twig cooldowns, resting ---------
        self._campfires: dict[str, Campfire] = {}
        if campfires is not None:
            if isinstance(campfires, (str, bytes, Mapping)):
                raise ValueError("campfires must be an iterable of campfire objects")
            seen_cells: set[tuple[int, int]] = set()
            for raw_campfire in campfires:
                campfire = _normalize_campfire_payload(raw_campfire)
                if campfire.campfire_id in self._campfires:
                    raise ValueError(f"duplicate campfire id {campfire.campfire_id!r}")
                cell = (campfire.x, campfire.y)
                if cell in seen_cells:
                    raise ValueError(f"duplicate campfire cell {cell!r}")
                seen_cells.add(cell)
                self._campfires[campfire.campfire_id] = campfire
        self._next_campfire_id = 1
        for campfire in self._campfires.values():
            prefix, _sep, suffix = campfire.campfire_id.rpartition(":")
            if prefix == "campfire" and suffix.isdigit():
                self._next_campfire_id = max(
                    self._next_campfire_id, int(suffix) + 1
                )
        self._twig_cooldowns: dict[str, float] = {}
        if twig_cooldowns is not None:
            if not isinstance(twig_cooldowns, Mapping):
                raise ValueError("twig cooldowns must be an object")
            for entity_id, when in twig_cooldowns.items():
                if not isinstance(entity_id, str) or entity_id.strip() == "":
                    raise ValueError("twig cooldown tree id must be a non-empty string")
                if (
                    isinstance(when, bool)
                    or not isinstance(when, (int, float))
                    or not math.isfinite(float(when))
                ):
                    raise ValueError("twig cooldown time must be a finite number")
                self._twig_cooldowns[entity_id] = float(when)
        self._resting: set[str] = set()
        if resting is not None:
            if isinstance(resting, (str, bytes)):
                raise ValueError("resting must be an iterable of actor ids")
            known_actor_ids = {
                actor.actor_id for actor in self._actor_manager.actors
            }
            for actor_id in resting:
                if not isinstance(actor_id, str) or actor_id not in known_actor_ids:
                    raise ValueError(f"invalid resting actor id {actor_id!r}")
                if actor_id in self._resting:
                    raise ValueError(f"duplicate resting actor id {actor_id!r}")
                self._resting.add(actor_id)
        # Flower regrowth participates in the same explicit tick as the
        # entity/regional ecology simulation.
        self._tick_listeners.append(self._on_tick_flower_regrowth)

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
    def entity_registry(self) -> EntityRegistry:
        """The entity module registry used for placement and dispatch."""
        return self._entity_manager.registry

    @property
    def structure_manager(self) -> StructureManager:
        """The independent post-terrain structure layer."""
        return self._structure_manager

    @property
    def structure_registry(self) -> StructureRegistry:
        """The structure module/block registry used for placement."""
        return self._structure_manager.registry

    @property
    def creature_manager(self) -> EcologyManager:
        """Compatibility facade: region ecology now owns individual creatures."""
        return self._ecology

    @property
    def ecology(self) -> EcologyManager:
        """The composed regional ecology manager (P2)."""
        return self._ecology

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
        ecology_config: EcologyConfig | Mapping[str, Any] | None = None,
        ecology_clock: Callable[[], float] | None = None,
        ecology_registry: EcologyRegistry | None = None,
        entity_registry: EntityRegistry | None = None,
        structure_registry: StructureRegistry | None = None,
        interest_ttl_seconds: float | None = None,
        max_active_local_regions: int | None = None,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
        seed_text = random_seed() if seed is None else normalize_seed(seed)
        world = cls(
            seed=seed_text,
            save_path=save_path,
            name=name,
            world_id=world_id,
            generator_id=generator_id,
            ecology_config=ecology_config,
            ecology_clock=ecology_clock,
            ecology_registry=ecology_registry,
            entity_registry=entity_registry,
            structure_registry=structure_registry,
            interest_ttl_seconds=interest_ttl_seconds,
            max_active_local_regions=max_active_local_regions,
            raspberry_regrow_seconds=raspberry_regrow_seconds,
        )
        # The spawn chunk is the first "visible" region; its structures and
        # static entities are materialized immediately.  Regional creature
        # populations are created lazily when the region becomes an active
        # view/observe interest.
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
        ecology_config: EcologyConfig | Mapping[str, Any] | None = None,
        ecology_clock: Callable[[], float] | None = None,
        ecology_registry: EcologyRegistry | None = None,
        entity_registry: EntityRegistry | None = None,
        structure_registry: StructureRegistry | None = None,
        interest_ttl_seconds: float | None = None,
        max_active_local_regions: int | None = None,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
        path = Path(save_path)
        if force_new or not path.exists():
            return cls.create(
                seed=seed,
                save_path=path,
                ecology_config=ecology_config,
                ecology_clock=ecology_clock,
                ecology_registry=ecology_registry,
                entity_registry=entity_registry,
                structure_registry=structure_registry,
                interest_ttl_seconds=interest_ttl_seconds,
                max_active_local_regions=max_active_local_regions,
                raspberry_regrow_seconds=raspberry_regrow_seconds,
            )
        return cls.load(
            path,
            ecology_config=ecology_config,
            ecology_clock=ecology_clock,
            ecology_registry=ecology_registry,
            entity_registry=entity_registry,
            structure_registry=structure_registry,
            interest_ttl_seconds=interest_ttl_seconds,
            max_active_local_regions=max_active_local_regions,
            raspberry_regrow_seconds=raspberry_regrow_seconds,
        )

    @classmethod
    def load(
        cls,
        save_path: str | Path,
        *,
        ecology_config: EcologyConfig | Mapping[str, Any] | None = None,
        ecology_clock: Callable[[], float] | None = None,
        ecology_registry: EcologyRegistry | None = None,
        entity_registry: EntityRegistry | None = None,
        structure_registry: StructureRegistry | None = None,
        interest_ttl_seconds: float | None = None,
        max_active_local_regions: int | None = None,
        raspberry_regrow_seconds: float | None = None,
    ) -> "World":
        path = Path(save_path)
        try:
            raw = path.read_bytes()
        except OSError as error:
            raise SaveError(f"无法读取存档 {path}: {error}") from error
        try:
            payload = unpack_wire(raw)
        except WireDecodeError as error:
            raise SaveError(f"存档不是有效的 MessagePack（{path}）: {error}") from error
        if not isinstance(payload, dict):
            raise SaveError("存档顶层必须是一个对象。")
        save_format = payload.get("format")
        if isinstance(save_format, bool) or save_format != SAVE_FORMAT:
            raise SaveError(
                f"不支持的存档格式 {save_format!r}；当前需要 format {SAVE_FORMAT}。"
            )
        required_keys = {
            "format",
            "worldId",
            "worldName",
            "generator",
            "seed",
            "chunkSize",
            "actors",
            "chat",
            "entities",
            "structures",
            "ecology",
            "chunks",
            "inventories",
            "bodies",
            "flower_regrowth",
            "campfires",
            "twig_cooldowns",
            "resting",
            "accounts",
            "createdAt",
            "updatedAt",
        }
        missing_keys = sorted(required_keys - set(payload))
        if missing_keys:
            raise SaveError(
                f"存档缺少必需字段: {', '.join(missing_keys)}"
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
        created_at = payload.get("createdAt")
        if not isinstance(created_at, str) or not created_at:
            raise SaveError("存档中的 createdAt 必须是非空字符串。")
        updated_at = payload.get("updatedAt")
        if not isinstance(updated_at, str) or not updated_at:
            raise SaveError("存档中的 updatedAt 必须是非空字符串。")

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

        try:
            inventories = InventoryStore.from_payload(
                payload["inventories"], actor_ids
            )
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的物品栏无效: {error}") from error
        try:
            chat = ChatLog.from_payload(payload["chat"])
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的聊天记录无效: {error}") from error
        raw_regrowth = payload["flower_regrowth"]
        if not isinstance(raw_regrowth, dict):
            raise SaveError("存档中的 flower_regrowth 必须是一个对象。")
        flower_regrowth: dict[tuple[int, int], float] = {}
        for key, when in raw_regrowth.items():
            try:
                cell = parse_chunk_key(key)
            except (TypeError, ValueError) as error:
                raise SaveError(
                    f"存档中的花丛再生位置 {key!r} 无效: {error}"
                ) from error
            if (
                isinstance(when, bool)
                or not isinstance(when, (int, float))
                or not math.isfinite(float(when))
            ):
                raise SaveError(f"存档中的花丛再生时间 {key!r} 无效: {when!r}")
            flower_regrowth[cell] = float(when)
        try:
            accounts = AccountStore.from_payload(payload["accounts"])
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的账号无效: {error}") from error
        try:
            bodies = BodyStore.from_payload(
                payload["bodies"], actor_ids, seed=seed
            )
        except (TypeError, ValueError) as error:
            raise SaveError(f"存档中的身体状态无效: {error}") from error

        # ``None`` is the in-memory "fresh manager" default, so the persisted
        # structures object must be checked for object-ness before it is
        # passed to the constructor (a null structures value is not a fresh
        # world, it is a malformed save).
        raw_structures = payload["structures"]
        if not isinstance(raw_structures, Mapping):
            raise SaveError("存档中的 structures 必须是一个对象。")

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
                updated_at=updated_at,
                inventories=inventories,
                bodies=bodies,
                chat=chat,
                flower_regrowth=flower_regrowth,
                twig_cooldowns=payload["twig_cooldowns"],
                campfires=payload["campfires"],
                resting=payload["resting"],
                entities=payload["entities"],
                entity_registry=entity_registry,
                structures=raw_structures,
                structure_registry=structure_registry,
                ecology=payload["ecology"],
                ecology_config=ecology_config,
                ecology_clock=ecology_clock,
                ecology_registry=ecology_registry,
                interest_ttl_seconds=interest_ttl_seconds,
                max_active_local_regions=max_active_local_regions,
                raspberry_regrow_seconds=raspberry_regrow_seconds,
                accounts=accounts,
            )
        except (TypeError, ValueError) as error:
            raise SaveError(
                f"存档中的实体、结构、生态或账号数据无效: {error}"
            ) from error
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
    def latitude_layout(self) -> LatitudeLayout:
        """Seeded five-band latitude layout shared with the terrain model."""
        return self._chunk_manager.field_model.latitude_layout

    def latitude_degrees_at(self, y: float) -> float:
        """Return signed latitude (north positive) for world row ``y``."""
        return self.latitude_layout.latitude_degrees_at(y)

    def _solar_snapshot(self, epoch: float, x: float, y: float) -> SolarSnapshot:
        """Derive a solar snapshot from the world clock, column and row."""
        return SolarSnapshot.sample(
            epoch, x, latitude_degrees=self.latitude_degrees_at(y)
        )

    @property
    def actors(self) -> tuple[Actor, ...]:
        return self._actor_manager.actors

    @property
    def actor_count(self) -> int:
        return self._actor_manager.actor_count

    def actor(self, actor_id: str) -> Actor | None:
        return self._actor_manager.get(actor_id)

    def visible_actor(self, actor_id: str) -> Actor | None:
        actor = self._actor_manager.get(actor_id)
        if actor is None or self._actor_manager.is_hidden(actor.actor_id):
            return None
        return actor

    @property
    def visible_actors(self) -> tuple[Actor, ...]:
        return self._actor_manager.visible_actors

    def is_account_actor(self, actor_id: str) -> bool:
        return self._accounts.by_actor(actor_id) is not None

    def is_actor_hidden(self, actor_id: str) -> bool:
        return self._actor_manager.is_hidden(actor_id)

    def is_actor_visible(self, actor_id: str) -> bool:
        return self.visible_actor(actor_id) is not None

    @property
    def accounts(self) -> tuple[Account, ...]:
        return self._accounts.accounts

    def account_for_actor(self, actor_id: str) -> Account | None:
        return self._accounts.by_actor(actor_id)

    def _account_now(self) -> float:
        return float(self._account_clock())

    def touch_account_presence(
        self, actor_id: str, *, now: float | None = None
    ) -> bool:
        account = self._accounts.by_actor(actor_id)
        if account is None or self._actor_manager.is_hidden(actor_id):
            return False
        account.last_seen = self._account_now() if now is None else float(now)
        return True

    def expire_account_presence(self, *, now: float | None = None) -> int:
        with self._lock:
            current = self._account_now() if now is None else float(now)
            expired: list[str] = []
            for account in self._accounts:
                if self._actor_manager.is_hidden(account.actor_id):
                    continue
                last_seen = account.last_seen
                if last_seen is None or current - last_seen >= self.account_grace_seconds:
                    self._actor_manager.hide(account.actor_id)
                    self._bodies.pause(account.actor_id)
                    account.last_seen = None
                    expired.append(account.actor_id)
            if expired:
                self._bump_revision(len(expired))
            return len(expired)

    def _activate_account(
        self, account: Account, *, now: float
    ) -> tuple[Actor, bool, int]:
        was_hidden = self._actor_manager.is_hidden(account.actor_id)
        actor = self._actor_manager.require(account.actor_id)
        generated = 0
        if was_hidden:
            actor, generated = self._actor_manager.show_nearest(account.actor_id)
            # Reappearance never catches up the hidden interval.
            self._bodies.resume(account.actor_id)
            self._bump_revision(1 + generated)
            self._dirty = True
        account.last_seen = now
        return actor, was_hidden, generated

    def register_account(
        self, name: str, password: str, kind: str
    ) -> tuple[Account, str, Actor]:
        validate_password(password)
        with self._lock:
            if self._accounts.by_name(name) is not None:
                raise AccountError(
                    409,
                    "ACCOUNT_EXISTS",
                    f"Account {str(name).strip()!r} already exists.",
                )
            spawn = self._actor_manager.spawn(kind, name)
            actor = spawn.actor
            self._bodies.ensure([actor.actor_id])
            account, resume_token = self._accounts.register(
                actor.name, password, actor.actor_kind, actor.actor_id
            )
            self._actor_manager.hide(actor.actor_id)
            self._bodies.pause(actor.actor_id)
            self._bump_revision(1 + spawn.generated)
            self._dirty = True
            self.save()
            return account, resume_token, actor

    def login_account(
        self, name: str, password: str
    ) -> tuple[Account, str, Actor, bool]:
        with self._lock:
            account = self._accounts.verify_credentials(name, password)
            actor, restored, _generated = self._activate_account(
                account, now=self._account_now()
            )
            resume_token = self._accounts.rotate_resume_token(account)
            self._dirty = True
            self.save()
            return account, resume_token, actor, restored

    def resume_account(
        self, resume_token: str
    ) -> tuple[Account, str, Actor, bool]:
        account = self._accounts.find_by_resume_token(resume_token)
        if account is None:
            raise AccountError(
                401,
                "INVALID_RESUME_TOKEN",
                "Resume token is invalid or has been revoked.",
            )
        with self._lock:
            actor, restored, generated = self._activate_account(
                account, now=self._account_now()
            )
            if restored or generated:
                self._dirty = True
                self.save()
            return account, resume_token, actor, restored

    def logout_account(self, actor_id: str) -> Account:
        account = self._accounts.by_actor(actor_id)
        if account is None:
            raise AccountError(
                403, "ACCOUNT_REQUIRED", "A controller for an account actor is required."
            )
        with self._lock:
            was_visible = not self._actor_manager.is_hidden(actor_id)
            self._actor_manager.hide(actor_id)
            self._bodies.pause(actor_id)
            account.last_seen = None
            self._accounts.revoke_resume_token(account)
            if was_visible:
                self._bump_revision(1)
            self._dirty = True
            self.save()
            return account

    def heartbeat_account(
        self, actor_id: str
    ) -> tuple[Account, Actor, bool, int]:
        account = self._accounts.by_actor(actor_id)
        if account is None:
            raise AccountError(
                403, "ACCOUNT_REQUIRED", "A controller for an account actor is required."
            )
        with self._lock:
            actor, restored, generated = self._activate_account(
                account, now=self._account_now()
            )
            if restored or generated:
                self._dirty = True
                self.save()
            return account, actor, restored, generated

    @property
    def chat(self) -> tuple[ChatMessage, ...]:
        """Read-only ordered view of the world's bounded chat history."""
        with self._lock:
            return self._chat.messages

    def require_actor(self, actor_id: str) -> Actor:
        return self._actor_manager.require(actor_id)

    @property
    def entities(self) -> tuple[Entity, ...]:
        with self._lock:
            return self._entity_manager.entities

    @property
    def structures(self) -> tuple[StructureBlock, ...]:
        """All materialized structure blocks, ordered by ``(y, x)``."""
        with self._lock:
            return self._structure_manager.blocks

    @property
    def creatures(self) -> tuple[Creature, ...]:
        with self._lock:
            return self._ecology.creatures

    def entity(self, entity_id: str) -> Entity | None:
        with self._lock:
            return self._entity_manager.get(entity_id)

    def creature(self, creature_id: str) -> Creature | None:
        with self._lock:
            return self._ecology.get(creature_id)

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
        """Generate missing chunks and lazily populate their static entities."""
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
        return {(actor.x, actor.y) for actor in self._actor_manager.visible_actors}

    def _terrain_key_for_code(self, code: int) -> str:
        """Read-only terrain key lookup for the structure layer."""
        module, _variant = self._chunk_manager.registry.decode(code)
        return module.spec.key

    def _field_sample_at(self, x: int, y: int):
        """Pure finalized field sample lookup for the structure layer."""
        return self._chunk_manager.field_model.sample(x, y)

    def _populate_chunk(
        self,
        cx: int,
        cy: int,
        *,
        populate_entities: bool = True,
    ) -> bool:
        """Lazily materialize one chunk's structures and static entities.

        Creatures are regional-ecology state in P2 and are not spawned per
        chunk.  Terrain is generated first (unchanged); only afterwards does
        the independent structure layer run.  Entity placement then skips
        every cell occupied by an actor or by any structure block.  Flowering
        grass and pending regrowth under structure blocks are cleared before
        entity placement.  Returns whether this call changed structures,
        entities or flower state.
        """
        with self._lock:
            chunk, created = self._chunk_manager.ensure_chunk(cx, cy)
            if created:
                self._bump_revision(1)
                self._dirty = True
            actor_cells = self._actor_positions()
            campfire_cells = {
                (campfire.x, campfire.y)
                for campfire in self._campfires.values()
            }
            changed = False
            # Structure layer first, reading finalized terrain and actor cells.
            if self._structure_manager.populate_chunk(
                chunk, actor_cells | campfire_cells
            ):
                changed = True
            structure_cells = self._structure_manager.cells_in_chunk(cx, cy)
            # Structure cells hide terrain resources: clear any flower or
            # pending regrowth there before entity placement sees the chunk.
            chunk, cleared = self._clear_flowers_under_structures(
                chunk, structure_cells
            )
            if cleared:
                changed = True
            if populate_entities and self._entity_manager.populate_chunk(
                chunk, actor_cells | structure_cells | campfire_cells
            ):
                changed = True
            if changed:
                self._bump_revision(1)
                self._dirty = True
            return changed

    def _clear_flowers_under_structures(
        self,
        chunk: Chunk,
        structure_cells: frozenset[tuple[int, int]],
    ) -> tuple[Chunk, bool]:
        """Clear flower state on cells occupied by structure blocks.

        This is a post-terrain cell update, not terrain generation: flowering
        grass becomes the existing plain (picked) grass variant and any
        pending ``_flower_regrowth`` entry for the cell is dropped.  It is
        idempotent and runs on every populate pass, including chunks whose
        structures came from a save.  Returns the updated chunk and whether
        anything changed; the caller holds ``self._lock`` and owns
        revision/save accounting.
        """
        if not structure_cells:
            return chunk, False
        registry = self._generator.registry
        flower_code = registry.encode(FLOWER_TERRAIN_ID, FLOWER_VARIANT)
        plain_code = registry.encode(FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT)
        changed = False
        tiles: list[list[int]] | None = None
        for x, y in structure_cells:
            if self._flower_regrowth.pop((x, y), None) is not None:
                changed = True
            local_x, local_y = x % CHUNK_SIZE, y % CHUNK_SIZE
            if chunk.tile(local_x, local_y) != flower_code:
                continue
            if tiles is None:
                tiles = [list(row) for row in chunk.tiles]
            tiles[local_y][local_x] = plain_code
            changed = True
        if tiles is not None:
            chunk = Chunk(chunk.cx, chunk.cy, tuple(tuple(row) for row in tiles))
            self._chunk_manager.put_chunk(chunk)
        return chunk, changed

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
        """Terrain + structure + entity blocking probe for actors."""
        with self._lock:
            walkable, created = self._chunk_manager.probe_walkable(x, y)
            if walkable:
                self._populate_chunk(x // CHUNK_SIZE, y // CHUNK_SIZE)
                if (
                    self._structure_manager.blocking_at(x, y) is not None
                    or self._entity_manager.blocking_at(x, y) is not None
                    or self._campfire_at(x, y) is not None
                ):
                    walkable = False
            return walkable, created

    def _probe_creature_surface(self, x: int, y: int) -> tuple[bool, bool]:
        """Cheap ground-agent probe that never materializes terrain chunks.

        Already-generated chunks keep exact terrain/structure/entity checks.
        Outside them the elevation-only land proxy is used, so a tick cannot
        trigger expensive chunk generation for agents scattered across a
        region.
        """
        with self._lock:
            cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
            chunk = self._chunk_manager.chunks.get((cx, cy))
            if chunk is not None:
                walkable = self._chunk_manager.is_walkable(
                    chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)
                )
                if walkable:
                    if (
                        not self._structure_manager.is_populated(cx, cy)
                        or not self._entity_manager.is_populated(cx, cy)
                    ):
                        self._populate_chunk(cx, cy)
                    if (
                        self._structure_manager.blocking_at(x, y) is not None
                        or self._entity_manager.blocking_at(x, y) is not None
                        or self._campfire_at(x, y) is not None
                    ):
                        walkable = False
                return walkable, False
            key = (x, y)
            cached = self._creature_land_cache.get(key)
            if cached is not None:
                return cached, False
            try:
                elevation = self._chunk_manager.field_model.elevation.elevation(x, y)
            except Exception:  # noqa: BLE001 - fall back to blocked if proxy fails
                return False, False
            walkable = float(elevation) > 0.0
            if len(self._creature_land_cache) >= 16384:
                # Cache only affects speed, never world state; bounded reset.
                self._creature_land_cache.clear()
            self._creature_land_cache[key] = walkable
            return walkable, False

    def tile_code(self, x: int, y: int) -> int:
        with self._lock:
            cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
            chunk, _ = self._ensure_chunk(cx, cy, save=True)
            return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    def _replace_tile_code(self, x: int, y: int, code: int) -> tuple[bool, int]:
        """Replace one tile in its (possibly new) chunk.

        Returns ``(changed, generated)``. The caller owns revision/save so a
        multi-tile operation can persist once. Callers hold ``self._lock``.
        """
        self._generator.registry.validate_code(code)
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, created = self._chunk_manager.ensure_chunk(cx, cy)
        local_x, local_y = x % CHUNK_SIZE, y % CHUNK_SIZE
        if chunk.tile(local_x, local_y) == code:
            return False, int(created)
        rows = [list(row) for row in chunk.tiles]
        rows[local_y][local_x] = code
        self._chunk_manager.put_chunk(
            Chunk(cx, cy, tuple(tuple(row) for row in rows))
        )
        return True, int(created)

    def set_tile_code(self, x: int, y: int, code: int) -> bool:
        """Safely change one tile of a loaded (or lazily generated) chunk.

        Validates the tile code, bumps revision and saves when the tile
        changes, so later views/observations and the saved world see it.
        """
        with self._lock:
            changed, generated = self._replace_tile_code(x, y, code)
            if generated:
                self._bump_revision(generated)
            if changed:
                self._bump_revision(1)
            if changed or generated:
                self.save()
            return changed

    # -------------------------------------------------------------- flower regrowth

    def flower_regrowth_pending(self) -> dict[tuple[int, int], float]:
        """Return ``{(x, y): regrows_at_epoch_seconds}`` for picked flowers."""
        with self._lock:
            return dict(self._flower_regrowth)

    def tick_flower_regrowth(self, now: float | None = None) -> list[tuple[int, int]]:
        """Restore picked flowers whose wall-clock regrowth time is due.

        ``World.tick`` calls this through its registered tick listener with
        the world wall clock. This method never starts a thread of its own. A
        flower regrows once ``now >= regrowsAt``; explicit *now* is accepted so
        tests can check the exact boundary. Returns the cells restored to variant 2.
        """
        current = time.time() if now is None else now
        if (
            isinstance(current, bool)
            or not isinstance(current, (int, float))
            or not math.isfinite(float(current))
        ):
            raise ValueError("now must be a finite number")
        with self._lock:
            due = sorted(
                (when, x, y)
                for (x, y), when in self._flower_regrowth.items()
                if when <= current
            )
            if not due:
                return []
            flower_code = self._generator.registry.encode(
                FLOWER_TERRAIN_ID, FLOWER_VARIANT
            )
            picked_code = self._generator.registry.encode(
                FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT
            )
            regrown: list[tuple[int, int]] = []
            generated = 0
            for _when, x, y in due:
                code = self.tile_code(x, y)
                if code == picked_code:
                    changed, created = self._replace_tile_code(x, y, flower_code)
                    generated += created
                    if changed:
                        regrown.append((x, y))
                # Any timer for a tile that is no longer picked grass is stale.
                self._flower_regrowth.pop((x, y), None)
            if generated:
                self._bump_revision(generated)
            if regrown:
                self._bump_revision(1)
            self.save()
            return regrown

    def _on_tick_flower_regrowth(self, _world: "World", now: float) -> int:
        """Shared-tick listener: restore flowers and report the change count."""
        return len(self.tick_flower_regrowth(now))

    # -------------------------------------------------------------- campfires / twigs

    @property
    def campfires(self) -> tuple[Campfire, ...]:
        """Lit campfires, ordered deterministically by cell then id."""
        with self._lock:
            return tuple(
                sorted(
                    self._campfires.values(),
                    key=lambda campfire: (campfire.y, campfire.x, campfire.campfire_id),
                )
            )

    def _campfire_at(self, x: int, y: int) -> Campfire | None:
        """Return the campfire on one cell (callers hold ``self._lock``)."""
        for campfire in self._campfires.values():
            if campfire.x == x and campfire.y == y:
                return campfire
        return None

    def _campfire_near(
        self, x: int, y: int, radius: int = CAMPFIRE_RADIUS
    ) -> Campfire | None:
        """Return a lit campfire within *radius* Chebyshev cells of ``(x, y)``."""
        nearest: Campfire | None = None
        nearest_distance = radius + 1
        for campfire in self._campfires.values():
            distance = max(abs(campfire.x - x), abs(campfire.y - y))
            if distance <= radius and distance < nearest_distance:
                nearest = campfire
                nearest_distance = distance
        return nearest

    def _campfires_payload(
        self, x0: int, y0: int, x1: int, y1: int
    ) -> list[dict[str, Any]]:
        return [
            campfire.to_payload()
            for campfire in self.campfires
            if x0 <= campfire.x <= x1 and y0 <= campfire.y <= y1
        ]

    def twig_cooldowns(self) -> dict[str, float]:
        """Return ``{tree entity id: next twig available at epoch seconds}``."""
        with self._lock:
            return dict(self._twig_cooldowns)

    def _allocate_campfire_id(self) -> str:
        while True:
            campfire_id = f"campfire:{self._next_campfire_id}"
            self._next_campfire_id += 1
            if campfire_id not in self._campfires:
                return campfire_id

    def _expire_campfires(self, now: float) -> list[Campfire]:
        """Remove campfires whose burn time has elapsed; callers hold the lock."""
        expired = [
            campfire
            for campfire in self._campfires.values()
            if campfire.expires_at <= now
        ]
        for campfire in expired:
            del self._campfires[campfire.campfire_id]
        expired.sort(key=lambda campfire: (campfire.y, campfire.x, campfire.campfire_id))
        return expired

    # -------------------------------------------------------------- inventory / harvesting

    def inventory_snapshot(self, actor_id: str) -> dict[str, Any]:
        """Return the actor's authoritative inventory (hands + backpack)."""
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            return self._inventories.snapshot(actor.actor_id)

    def inventory_can_accept(self, actor_id: str, item: str, count: int = 1) -> bool:
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            return self._inventories.can_accept(actor.actor_id, item, count)

    def add_inventory_item(
        self, actor_id: str, item: str, count: int = 1
    ) -> dict[str, Any]:
        """Add items to an actor's inventory from server-side code.

        Returns ``{"added", "leftover", "inventory"}``; revision/save change
        only when at least one item was added. This is a helper for server
        systems and tests; normal clients use the ``interact``/``inventory_move``
        commands.
        """
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            leftover = self._inventories.add_item(actor.actor_id, item, count)
            added = count - leftover
            if added > 0:
                self._bump_revision(1)
                self.save()
            return {
                "added": added,
                "leftover": leftover,
                "inventory": self._inventories.snapshot(actor.actor_id),
            }

    def _normalize_entity_harvest(
        self, payload: Any, x: int, y: int
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ValueError("harvest_entity_at must return an object or None")
        item = payload.get("item")
        if not isinstance(item, str) or item not in ITEM_DEFINITIONS:
            raise ValueError(f"harvest_entity_at returned unknown item {item!r}")
        count = payload.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("harvest_entity_at count must be a positive integer")
        source = payload.get("source")
        if source is None:
            source = {}
        if not isinstance(source, Mapping):
            raise ValueError("harvest_entity_at source must be an object")
        normalized_source = dict(source)
        source_kind = normalized_source.get("kind")
        if (
            isinstance(source_kind, str)
            and source_kind in self._entity_manager.registry
        ):
            normalized_source["type"] = source_kind
            normalized_source["kind"] = "entity"
        else:
            normalized_source.setdefault("kind", "entity")
        normalized_source["x"] = int(x)
        normalized_source["y"] = int(y)
        return {"item": item, "count": count, "source": normalized_source}

    def _harvest_twig(self, actor: Actor) -> dict[str, Any] | None:
        """Strip one twig from the first eligible tree in the 8 neighbours.

        Each tree entity has its own cooldown (``TWIG_COOLDOWN_SECONDS``) kept
        on the world clock. The tree entity itself is never changed, damaged or
        removed. Callers hold ``self._lock``.
        """
        if not self._inventories.can_accept(actor.actor_id, TWIG_ITEM_ID, 1):
            return None
        self.ensure_rect(actor.x - 1, actor.y - 1, 3, 3, save=False)
        now = float(self._ecology.now())
        for dx, dy in INTERACT_OFFSETS:
            if dx == 0 and dy == 0:
                continue
            x, y = actor.x + dx, actor.y + dy
            entity = self._entity_manager.at(x, y)
            if entity is None or entity.entity_kind != TREE_KIND:
                continue
            ready_at = self._twig_cooldowns.get(entity.entity_id)
            if ready_at is not None and now < ready_at:
                continue
            if self._inventories.add_item(actor.actor_id, TWIG_ITEM_ID, 1):
                continue
            cooldown_until = now + TWIG_COOLDOWN_SECONDS
            self._twig_cooldowns[entity.entity_id] = cooldown_until
            return {
                "item": TWIG_ITEM_ID,
                "count": 1,
                "source": {
                    "kind": TREE_KIND,
                    "x": x,
                    "y": y,
                    "entityId": entity.entity_id,
                    "cooldownUntil": cooldown_until,
                },
            }
        return None

    def _drink_fresh_water(self, actor: Actor) -> dict[str, Any] | None:
        """Drink from the first fresh-water cell in interact range.

        Handled only after harvestable entities, flowers and twigs failed.
        Drinking needs no container item and only goes through the body API
        (``BodyStore.apply_effects``); the flu rules stay body-owned.
        """
        for dx, dy in INTERACT_OFFSETS:
            x, y = actor.x + dx, actor.y + dy
            terrain_key = self._terrain_key_for_code(self.tile_code(x, y))
            if terrain_key not in FRESH_WATER_TERRAIN_KEYS:
                continue
            changed = self._bodies.apply_effects(
                actor.actor_id, hydration=FRESH_WATER_HYDRATION
            )
            return {
                "source": {
                    "kind": "fresh_water",
                    "terrain": terrain_key,
                    "x": x,
                    "y": y,
                },
                "hydration": FRESH_WATER_HYDRATION,
                "changed": changed,
            }
        return None

    def _interact_command(self, actor_id: str) -> dict[str, Any]:
        actor = self._actor_manager.require(actor_id)
        revision_before = self.revision
        flower_code = self._generator.registry.encode(
            FLOWER_TERRAIN_ID, FLOWER_VARIANT
        )
        picked_code = self._generator.registry.encode(
            FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT
        )
        collected: dict[str, Any] | None = None
        reason: str | None = None
        changed = False
        generated = 0
        for dx, dy in INTERACT_OFFSETS:
            x, y = actor.x + dx, actor.y + dy
            # Entities sit on top of terrain, so their hook is tried first.
            if self._inventories.can_accept(actor.actor_id, HARVEST_ITEM_ID):
                entity = self.harvest_entity_at(actor.actor_id, x, y)
                if entity is not None:
                    normalized = self._normalize_entity_harvest(entity, x, y)
                    leftover = self._inventories.add_item(
                        actor.actor_id, normalized["item"], normalized["count"]
                    )
                    added = normalized["count"] - leftover
                    if added > 0:
                        collected = {
                            "item": normalized["item"],
                            "count": added,
                            "source": normalized["source"],
                        }
                        changed = True
                        break
            code = self.tile_code(x, y)
            if code != flower_code:
                continue
            if not self._inventories.can_accept(actor.actor_id, FLOWER_ITEM_ID):
                reason = "inventory_full"
                continue
            now = time.time()
            regrows_at = now + self.flower_regrowth_seconds
            tile_changed, created = self._replace_tile_code(x, y, picked_code)
            generated += created
            if not tile_changed:
                continue
            if self._inventories.add_item(actor.actor_id, FLOWER_ITEM_ID, 1):
                # Unreachable after the capacity check above; restore the
                # flower instead of leaving a picked tile without an item.
                self._replace_tile_code(x, y, flower_code)
                continue
            self._flower_regrowth[(x, y)] = regrows_at
            collected = {
                "item": FLOWER_ITEM_ID,
                "count": 1,
                "source": {
                    "kind": "flower",
                    "x": x,
                    "y": y,
                    "regrowsAt": regrows_at,
                },
            }
            changed = True
            break
        # Twig and fresh-water fallbacks only run when no harvest/flower was
        # picked by the existing pass above, in that order.
        if collected is None:
            twig = self._harvest_twig(actor)
            if twig is not None:
                collected = twig
                changed = True
        drink: dict[str, Any] | None = None
        if collected is None:
            water = self._drink_fresh_water(actor)
            if water is not None:
                changed = changed or bool(water["changed"])
                drink = {
                    "source": water["source"],
                    "hydration": water["hydration"],
                }
        if generated:
            self._bump_revision(generated)
        if changed:
            self._bump_revision(1)
            self.save()
        elif self.revision != revision_before:
            # Lazy materialization while looking for a target is persistent.
            self.save()
        result: dict[str, Any] = {"collected": collected}
        if collected is None and drink is None and reason is not None:
            result["reason"] = reason
        if drink is not None:
            result["drink"] = drink
        return {
            "actorId": actor.actor_id,
            "action": "interact",
            "result": result,
            "revision": self.revision,
            "inventory": self._inventories.snapshot(actor.actor_id),
        }

    def _campfire_site_for(self, actor: Actor) -> tuple[int, int] | None:
        """Return the first valid adjacent campfire cell for *actor*.

        Order is :data:`CAMPFIRE_PLACEMENT_OFFSETS` (N, E, S, W, NE, NW, SE,
        SW). A valid cell is walkable, not water, and has no actor, campfire,
        structure block or entity on it. The 3x3 area is materialized first so
        lazily generated entities/structures are taken into account.
        """
        self.ensure_rect(actor.x - 1, actor.y - 1, 3, 3, save=False)
        occupied = {(other.x, other.y) for other in self._actor_manager.actors}
        for dx, dy in CAMPFIRE_PLACEMENT_OFFSETS:
            x, y = actor.x + dx, actor.y + dy
            if (x, y) in occupied or self._campfire_at(x, y) is not None:
                continue
            code = self.tile_code(x, y)
            if not self._chunk_manager.is_walkable(code):
                continue
            if self._terrain_key_for_code(code) in _WATER_TERRAIN_KEYS:
                continue
            if self._structure_manager.structures_at(x, y):
                continue
            if self._entity_manager.at(x, y) is not None:
                continue
            return x, y
        return None

    def _place_campfire(self, x: int, y: int, now: float) -> Campfire:
        campfire = Campfire(
            self._allocate_campfire_id(),
            x,
            y,
            float(now) + CAMPFIRE_BURN_SECONDS,
        )
        self._campfires[campfire.campfire_id] = campfire
        return campfire

    def _use_item_result(
        self, actor: Actor, result: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "actorId": actor.actor_id,
            "action": "use_item",
            "result": result,
            "revision": self.revision,
            "inventory": self._inventories.snapshot(actor.actor_id),
        }

    def _use_item_command(
        self, actor_id: str, command: Mapping[str, Any]
    ) -> dict[str, Any]:
        allowed = {"action", "hand", "slot"}
        unknown = set(command) - allowed
        if unknown:
            raise ValueError(
                f"unknown use_item fields: {', '.join(sorted(unknown))}"
            )
        missing = [
            name for name in ("hand", "slot") if name not in command
        ]
        if missing:
            raise ValueError(f"use_item missing fields: {', '.join(missing)}")
        hand = command["hand"]
        if hand not in ("left", "right"):
            raise ValueError("use_item.hand must be 'left' or 'right'")
        slot = command["slot"]
        if isinstance(slot, bool) or not isinstance(slot, int):
            raise ValueError("use_item.slot must be an integer")
        if slot < 0 or slot >= HAND_SIZE:
            raise ValueError(
                f"use_item.slot must be between 0 and {HAND_SIZE - 1}"
            )
        actor = self._actor_manager.require(actor_id)
        container = hand_container(hand)
        revision_before = self.revision
        stack = self._inventories.stack(actor.actor_id, container, slot)
        if stack is None:
            return self._use_item_result(
                actor, {"used": False, "reason": "empty_slot"}
            )
        item = stack["item"]
        if item == TWIG_ITEM_ID:
            if self._inventories.total(actor.actor_id, TWIG_ITEM_ID) < CAMPFIRE_TWIG_COST:
                return self._use_item_result(
                    actor,
                    {
                        "used": False,
                        "item": TWIG_ITEM_ID,
                        "reason": "not_enough_twigs",
                    },
                )
            site = self._campfire_site_for(actor)
            if site is None:
                if self.revision != revision_before:
                    self.save()
                return self._use_item_result(
                    actor,
                    {
                        "used": False,
                        "item": TWIG_ITEM_ID,
                        "reason": "no_campfire_site",
                    },
                )
            if not self._inventories.consume(
                actor.actor_id,
                TWIG_ITEM_ID,
                CAMPFIRE_TWIG_COST,
                prefer_container=container,
            ):
                # Unreachable under the lock after the total check above.
                return self._use_item_result(
                    actor,
                    {
                        "used": False,
                        "item": TWIG_ITEM_ID,
                        "reason": "not_enough_twigs",
                    },
                )
            campfire = self._place_campfire(
                site[0], site[1], float(self._ecology.now())
            )
            # A successful use ends resting; a failed one leaves it alone.
            self._resting.discard(actor.actor_id)
            self._bump_revision(1)
            self.save()
            return self._use_item_result(
                actor,
                {
                    "used": True,
                    "item": TWIG_ITEM_ID,
                    "consumed": CAMPFIRE_TWIG_COST,
                    "campfire": campfire.to_payload(),
                },
            )
        effects = {
            RASPBERRY_ITEM_ID: {
                "nutrition": RASPBERRY_NUTRITION,
                "hydration": RASPBERRY_HYDRATION,
            },
            FLOWER_ITEM_ID: {"morale": FLOWER_MORALE},
        }.get(item)
        if effects is None:
            return self._use_item_result(
                actor,
                {"used": False, "item": item, "reason": "not_usable"},
            )
        if not self._inventories.remove(actor.actor_id, container, slot, 1):
            return self._use_item_result(
                actor, {"used": False, "reason": "empty_slot"}
            )
        self._bodies.apply_effects(actor.actor_id, **effects)
        self._resting.discard(actor.actor_id)
        self._bump_revision(1)
        self.save()
        return self._use_item_result(
            actor,
            {
                "used": True,
                "item": item,
                "consumed": 1,
                "effects": dict(effects),
            },
        )

    def _rest_command(
        self, actor_id: str, command: Mapping[str, Any]
    ) -> dict[str, Any]:
        allowed = {"action", "resting"}
        unknown = set(command) - allowed
        if unknown:
            raise ValueError(
                f"unknown rest fields: {', '.join(sorted(unknown))}"
            )
        if "resting" not in command:
            raise ValueError("rest missing fields: resting")
        resting = command["resting"]
        if not isinstance(resting, bool):
            raise ValueError("rest.resting must be a boolean")
        actor = self._actor_manager.require(actor_id)
        if resting:
            campfire = self._campfire_near(actor.x, actor.y, CAMPFIRE_RADIUS)
            if campfire is None:
                return {
                    "actorId": actor.actor_id,
                    "action": "rest",
                    "result": {
                        "resting": False,
                        "reason": "campfire_required",
                    },
                    "revision": self.revision,
                }
            if actor.actor_id not in self._resting:
                self._resting.add(actor.actor_id)
                self._bump_revision(1)
                self.save()
            result = {"resting": True, "campfireId": campfire.campfire_id}
        else:
            if actor.actor_id in self._resting:
                self._resting.discard(actor.actor_id)
                self._bump_revision(1)
                self.save()
            result = {"resting": False}
        return {
            "actorId": actor.actor_id,
            "action": "rest",
            "result": result,
            "revision": self.revision,
        }

    def _sleep_command(
        self, actor_id: str, command: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Handle ``{"action": "sleep", "sleeping": true|false}``.

        Anyone not downed may sleep anywhere: no campfire is required.  The
        sleeping flag and ``sleepElapsed`` live in the persistent body state.
        Starting to sleep clears ``resting`` (the two are mutually exclusive)
        and resets ``sleepElapsed``; sleeping while already asleep is
        idempotent and keeps the elapsed time.  Waking requires at least
        ``SLEEP_MIN_GAME_HOURS`` slept, then resets ``sleepElapsed`` and never
        changes the campfire ``resting`` flag.  An early wake request fails
        with ``WorldError`` and leaves the actor asleep.
        """
        allowed = {"action", "sleeping"}
        unknown = set(command) - allowed
        if unknown:
            raise ValueError(
                f"unknown sleep fields: {', '.join(sorted(unknown))}"
            )
        if "sleeping" not in command:
            raise ValueError("sleep missing fields: sleeping")
        sleeping = command["sleeping"]
        if not isinstance(sleeping, bool):
            raise ValueError("sleep.sleeping must be a boolean")
        actor = self._actor_manager.require(actor_id)
        body = self._bodies.require(actor.actor_id)
        changed = False
        if sleeping:
            if actor.actor_id in self._resting:
                self._resting.discard(actor.actor_id)
                changed = True
            if not body.sleeping:
                body.sleeping = True
                body.sleep_elapsed = 0.0
                changed = True
        elif body.sleeping:
            if not body.sleep_can_wake:
                raise WorldError(sleep_minimum_message(body))
            body.sleeping = False
            body.sleep_elapsed = 0.0
            changed = True
        if changed:
            self._bump_revision(1)
            self._dirty = True
            self.save()
        result: dict[str, Any] = {
            "sleeping": body.sleeping,
            "sleepElapsed": (
                round(body.sleep_elapsed, 2) if body.sleeping else 0.0
            ),
            "sleepCanWake": body.sleep_can_wake,
        }
        if body.sleeping:
            result["sleepQuality"] = round(
                self._sleep_quality_for(actor), 3
            )
        return {
            "actorId": actor.actor_id,
            "action": "sleep",
            "result": result,
            "revision": self.revision,
        }

    # -------------------------------------------------------------- entities / creatures

    def entities_at(self, x: int, y: int) -> tuple[Entity, ...]:
        """Return entities on one cell, materializing that chunk if needed."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._entity_manager.entities_at(x, y)

    def blocking_entity_at(self, x: int, y: int) -> Entity | None:
        """Return a blocking entity on one cell, or None."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._entity_manager.blocking_at(x, y)

    def structures_at(self, x: int, y: int) -> tuple[StructureBlock, ...]:
        """Return structure blocks on one cell, materializing the chunk if needed."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._structure_manager.structures_at(x, y)

    def blocking_structure_at(self, x: int, y: int) -> StructureBlock | None:
        """Return a blocking structure block on one cell, or None."""
        with self._lock:
            self.ensure_rect(x, y, 1, 1, save=False)
            return self._structure_manager.blocking_at(x, y)

    def creatures_at(self, x: int, y: int) -> tuple[Creature, ...]:
        """Return creatures currently standing on one cell."""
        with self._lock:
            return self._ecology.at(x, y)

    def harvest_for_actor(
        self,
        actor_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Pick the first mature harvestable entity on the actor's cell or a neighbor.

        The return payload is ``{"item": "raspberry", "count": 1, "source": {...}}``
        where ``source`` is the updated entity payload, or ``None`` when no
        mature harvestable entity is reachable or the actor's inventory cannot
        store its item.  The inventory layer owns adding the returned item.
        """
        current = time.time() if now is None else _coerce_timestamp(now)
        with self._lock:
            actor = self.require_actor(actor_id)
            if not self._inventories.can_accept(actor_id, HARVEST_ITEM_ID, 1):
                return None
            revision_before = self.revision
            self.ensure_rect(actor.x - 1, actor.y - 1, 3, 3, save=False)
            harvested = self._entity_manager.harvest_near(
                actor.x,
                actor.y,
                current,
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
                "item": harvested.spec.harvest_item or HARVEST_ITEM_ID,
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
        """Pick a mature harvestable entity on one exact cell (interaction wiring).

        The inventory layer's interact loop can call this once per candidate
        cell; the return shape matches :meth:`harvest_for_actor`, or ``None``
        when the cell has no mature harvestable entity.  The actor must exist,
        but the cell is not required to be the actor's own or adjacent cell.
        """
        current = time.time() if now is None else _coerce_timestamp(now)
        with self._lock:
            self.require_actor(actor_id)
            if not self._inventories.can_accept(actor_id, HARVEST_ITEM_ID, 1):
                return None
            revision_before = self.revision
            self.ensure_rect(x, y, 1, 1, save=False)
            harvested = self._entity_manager.harvest_at(
                x,
                y,
                current,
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
                "item": harvested.spec.harvest_item or HARVEST_ITEM_ID,
                "count": 1,
                "source": harvested.to_dict(),
            }

    # -------------------------------------------------------------- regional ecology (P2)

    def active_local_regions(self, *, now: float | None = None) -> tuple[Any, ...]:
        """Return currently active local regions after TTL pruning."""
        with self._lock:
            return self._ecology.active_local_regions(now)

    def register_interest_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        now: float | None = None,
    ) -> tuple[Any, ...]:
        """Register a cell rectangle as active interest (view/observe use this)."""
        with self._lock:
            return self._ecology.register_interest_rect(
                x0, y0, x1, y1, now=now
            )

    def consume_forage(
        self,
        region: Any,
        forage_key: str,
        amount: float,
        *,
        now: float | None = None,
    ) -> float:
        """Consume regional forage biomass (P5 feeding hook); return taken."""
        with self._lock:
            consumed = self._ecology.consume_forage(
                region, forage_key, amount, now=now
            )
            if consumed > 0.0:
                self._dirty = True
            return consumed

    # -------------------------------------------------------------- shared simulation

    # -------------------------------------------------------------- body

    def _body_environment(self, actor: Actor) -> BodyEnvironment:
        """Exposure at *actor*'s current cell (terrain key, no climate field)."""
        # Read the already-materialized chunk only: a body tick must never
        # create chunks, save, or bump the revision as a side effect.
        chunk = self._chunk_manager.chunks.get(
            (actor.x // CHUNK_SIZE, actor.y // CHUNK_SIZE)
        )
        if chunk is None:
            return BodyEnvironment()
        return BodyEnvironment.from_terrain_key(
            self._terrain_key_for_code(
                chunk.tile(actor.x % CHUNK_SIZE, actor.y % CHUNK_SIZE)
            )
        )

    def _sleep_quality_for(self, actor: Actor) -> float:
        """Current environmental sleep quality for *actor* (lock held)."""
        environment = self._body_environment(actor)
        if self._campfire_near(actor.x, actor.y, CAMPFIRE_RADIUS) is not None:
            environment = replace(environment, warm=True)
        return sleep_quality(environment)

    def _wake_actor(self, actor_id: str) -> bool:
        """Clear a sleeping body (lock held); bump revision when it changed."""
        body = self._bodies.get(actor_id)
        if body is None or not body.sleeping:
            return False
        body.sleeping = False
        body.sleep_elapsed = 0.0
        self._bump_revision(1)
        self._dirty = True
        return True

    def body_snapshot(self, actor_id: str) -> dict[str, Any]:
        """Player-safe body payload for one actor (no hidden ``health``)."""
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            return self._bodies.public_snapshot(actor.actor_id)

    def body_status(self, actor_id: str) -> dict[str, Any]:
        """Server-side body read helper, including the hidden health aggregate."""
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            return self._bodies.status(actor.actor_id)

    def apply_body_effect(
        self,
        actor_id: str,
        *,
        hydration: float = 0.0,
        nutrition: float = 0.0,
        morale: float = 0.0,
        energy: float = 0.0,
        temperature_delta: float = 0.0,
    ) -> dict[str, Any]:
        """Apply clamped need deltas from server-side code (food, water, items).

        Every keyword is a *delta* added to the current value;
        ``temperature_delta`` adds degrees Celsius to ``bodyTemperatureC``.
        Returns the public body payload (never the hidden health aggregate,
        which follows sustained deficits and flu burden instead).
        """
        numbers: dict[str, float] = {}
        for label, value in (
            ("hydration", hydration),
            ("nutrition", nutrition),
            ("morale", morale),
            ("energy", energy),
            ("temperature_delta", temperature_delta),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{label} must be a number")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError(f"{label} must be finite")
            numbers[label] = number
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            changed = self._bodies.apply_effects(actor.actor_id, **numbers)
            if changed:
                self._bump_revision(1)
                self.save()
            return self._bodies.public_snapshot(actor.actor_id)

    def force_flu(
        self,
        actor_id: str,
        *,
        incubation_seconds: float | None = None,
        symptomatic_seconds: float | None = None,
        recovering_seconds: float | None = None,
        febrile: bool | None = None,
    ) -> bool:
        """Start the flu condition deterministically (server/testing helper).

        *febrile* defaults to the typical-fever path (what old saves imply);
        pass False to force the mild / non-febrile path.
        """
        with self._lock:
            actor = self._actor_manager.require(actor_id)
            changed = self._bodies.force_flu(
                actor.actor_id,
                incubation_seconds=incubation_seconds,
                symptomatic_seconds=symptomatic_seconds,
                recovering_seconds=recovering_seconds,
                febrile=febrile,
            )
            if changed:
                self._bump_revision(1)
                self.save()
            return changed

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
        """Advance bodies, entities and active regional ecology to *now*.

        Only local regions with unexpired view/observe interest get the full
        individual simulation.  P8 inactive regions advance lazily and coarsely
        when reactivated (or probed as a macro-fox host), using their saved
        updatedAt.  Visible actors' bodies advance on the same explicit clock;
        hidden actors' bodies are frozen (see :meth:`BodyStore.advance`).
        The tick is explicit and never starts a
        background thread; the server process owns the shared
        :class:`WorldSimulation` loop.  Core entity/creature changes are saved
        by the simulation loop's cadence; a tick listener may persist its own
        changes (flower regrowth does).  Regional forage can also change
        without a revision bump because it is not part of the creature
        projection; it still marks the world dirty for the save cadence.
        """
        current = self._ecology.now() if now is None else _coerce_timestamp(now)
        with self._lock:
            revision_before = self.revision
            self.expire_account_presence()
            regrown = self._entity_manager.regrow(current)
            outcome = self._ecology.advance(
                current, self._probe_creature_surface
            )
            if regrown:
                self._bump_revision(regrown)
            if outcome.creatures_changed or outcome.generated_chunks:
                self._bump_revision(
                    outcome.creatures_changed + outcome.generated_chunks
                )
            # Campfires burn out on the same explicit world clock. Resting is
            # only valid while a lit campfire is in range, so clear it when the
            # last nearby fire has expired (or the actor moved/was placed away).
            expired_campfires = self._expire_campfires(current)
            if expired_campfires:
                self._bump_revision(len(expired_campfires))
            cleared_resting = 0
            for resting_actor_id in sorted(self._resting):
                resting_actor = self._actor_manager.get(resting_actor_id)
                if (
                    resting_actor is None
                    or self._campfire_near(
                        resting_actor.x, resting_actor.y, CAMPFIRE_RADIUS
                    )
                    is None
                ):
                    self._resting.discard(resting_actor_id)
                    cleared_resting += 1
            if cleared_resting:
                self._bump_revision(cleared_resting)
            visible_actors = self._actor_manager.visible_actors
            environments: dict[str, BodyEnvironment] = {}
            for actor in visible_actors:
                environment = self._body_environment(actor)
                if self._campfire_near(actor.x, actor.y, CAMPFIRE_RADIUS) is not None:
                    environment = replace(environment, warm=True)
                if actor.actor_id in self._resting:
                    environment = replace(environment, resting=True)
                environments[actor.actor_id] = environment
            body_changes = self._bodies.advance(
                current,
                (actor.actor_id for actor in visible_actors),
                environments,
            )
            if body_changes:
                self._bump_revision(body_changes)
            # A downed (terminal) actor cannot keep sleeping: the next tick
            # clears the persistent flag and sleepElapsed.  Sleeping itself
            # never pauses the body tick above and never auto-wakes.
            sleeping_cleared = 0
            for actor in visible_actors:
                body = self._bodies.get(actor.actor_id)
                if body is not None and body.sleeping and body.downed:
                    body.sleeping = False
                    body.sleep_elapsed = 0.0
                    sleeping_cleared += 1
            if sleeping_cleared:
                self._bump_revision(sleeping_cleared)
            if (
                regrown
                or outcome.creatures_changed
                or outcome.generated_chunks
                or outcome.forage_changed
                or outcome.state_changed
                or body_changes
                or expired_campfires
                or cleared_resting
                or sleeping_cleared
            ):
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
                "creaturesChanged": outcome.creatures_changed,
                "creaturesMoved": outcome.creatures_moved,
                "creaturesBorn": outcome.creatures_born,
                "creaturesDied": outcome.creatures_died,
                "predationKills": outcome.predation_kills,
                "generatedChunks": outcome.generated_chunks,
                "listenerChanges": listener_changes,
                "bodyChanges": body_changes,
                "campfiresExpired": len(expired_campfires),
                "restingCleared": cleared_resting,
                "sleepingCleared": sleeping_cleared,
                "activeRegions": outcome.active_regions,
                "ecologyRegionsAdvanced": outcome.regions_advanced,
                "forageChanged": outcome.forage_changed,
                "offlineRegionsAdvanced": outcome.offline_regions_advanced,
                "offlineAgentSteps": outcome.offline_agent_steps,
                "offlineBirths": outcome.offline_births,
                "offlineDeaths": outcome.offline_deaths,
                "offlinePredationKills": outcome.offline_predation_kills,
                "predatorMigrations": outcome.predator_migrations,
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
            self._bodies.ensure([outcome.actor.actor_id])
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

        Supported commands are ``move`` (dx/dy, optional steps), ``say``
        (text, optional duration), ``interact`` (harvest/drink one nearby
        target), ``use_item`` (hand/slot), ``rest`` (resting at a campfire),
        ``sleep`` (sleeping=true|false, anywhere), ``inventory``
        (read the actor's inventory) and ``inventory_move``
        (from/fromIndex/to/toIndex). The command envelope is the same for every
        actor kind and every controller.

        Sleeping blocks physical actions (``move``, ``interact``,
        ``use_item`` and ``rest``) until the minimum sleep duration has been
        reached; early attempts raise ``WorldError`` and leave the actor
        asleep.  After that minimum these actions first wake the actor
        (clearing the persistent sleeping flag and elapsed time) and then
        execute normally.  ``say``, ``inventory`` and ``inventory_move``
        leave the sleeping flag untouched.  A downed actor may not act at all
        (the usual downed guard below).
        """
        if not isinstance(command, Mapping):
            raise ValueError("command must be an object")
        action = command.get("action")
        if not isinstance(action, str) or action == "":
            raise ValueError("command.action must be a non-empty string")
        with self._lock:
            self.expire_account_presence()
            if not self.is_actor_visible(actor_id):
                raise WorldError(f"Actor {actor_id!r} is not visible.")
            if self._bodies.is_downed(actor_id):
                raise WorldError(
                    f"Actor {actor_id!r} is downed and cannot act."
                )
            # Do not auto-wake for physical actions before the minimum sleep
            # duration has elapsed; the actor stays asleep and unchanged.
            sleeping_body = self._bodies.get(actor_id)
            if (
                action in ("move", "interact", "use_item", "rest")
                and sleeping_body is not None
                and sleeping_body.sleeping
                and not sleeping_body.sleep_can_wake
            ):
                raise WorldError(sleep_minimum_message(sleeping_body))
            # Ordinary physical actions wake a sleeping actor before they run.
            if action in ("move", "interact", "use_item", "rest"):
                if self._wake_actor(actor_id):
                    self.save()
            if action == "move":
                allowed = {"action", "dx", "dy", "steps"}
                unknown = set(command) - allowed
                if unknown:
                    raise ValueError(f"unknown move fields: {', '.join(sorted(unknown))}")
                requested_steps = command.get("steps", 1)
                if isinstance(requested_steps, bool) or not isinstance(
                    requested_steps, int
                ):
                    raise ValueError("steps must be an integer")
                if requested_steps < 1 or requested_steps > MAX_ACTOR_MOVE_STEPS:
                    raise ValueError(
                        f"steps must be between 1 and {MAX_ACTOR_MOVE_STEPS}"
                    )
                # Low hidden health shortens the effective move; the reported
                # "moved" count still reflects what really happened.
                allowed_steps = self._bodies.effective_move_steps(
                    actor_id, requested_steps
                )
                outcome = self._actor_manager.move(
                    actor_id,
                    command.get("dx"),
                    command.get("dy"),
                    allowed_steps,
                )
                if outcome.generated:
                    self._bump_revision(outcome.generated)
                if outcome.moved:
                    self._bump_revision(1)
                    # Fatigue: low health multiplies the energy cost per step.
                    if self._bodies.apply_move_effort(actor_id, outcome.moved):
                        self._bump_revision(1)
                    # Any successful move ends resting (a blocked move does not).
                    if actor_id in self._resting:
                        self._resting.discard(actor_id)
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
                actor = self._actor_manager.require(actor_id)
                audience = tuple(
                    other.actor_id
                    for other in self._actor_manager.visible_actors
                    if max(abs(other.x - actor.x), abs(other.y - actor.y))
                    <= CHAT_RADIUS
                )
                self._chat.append(actor, text, time.time(), audience)
                self._bump_revision(1)
                self._dirty = True
                self.save()
                return {
                    "actorId": actor_id,
                    "action": "say",
                    "text": text,
                    "revision": self.revision,
                }
            if action == "interact":
                unknown = set(command) - {"action"}
                if unknown:
                    raise ValueError(f"unknown interact fields: {', '.join(sorted(unknown))}")
                return self._interact_command(actor_id)
            if action == "use_item":
                return self._use_item_command(actor_id, command)
            if action == "rest":
                return self._rest_command(actor_id, command)
            if action == "sleep":
                return self._sleep_command(actor_id, command)
            if action == "inventory":
                unknown = set(command) - {"action"}
                if unknown:
                    raise ValueError(f"unknown inventory fields: {', '.join(sorted(unknown))}")
                actor = self._actor_manager.require(actor_id)
                return {
                    "actorId": actor.actor_id,
                    "action": "inventory",
                    "inventory": self._inventories.snapshot(actor.actor_id),
                    "revision": self.revision,
                }
            if action == "inventory_move":
                allowed = {"action", "from", "fromIndex", "to", "toIndex"}
                unknown = set(command) - allowed
                if unknown:
                    raise ValueError(
                        f"unknown inventory_move fields: {', '.join(sorted(unknown))}"
                    )
                missing = [
                    name
                    for name in ("from", "fromIndex", "to", "toIndex")
                    if name not in command
                ]
                if missing:
                    raise ValueError(
                        f"inventory_move missing fields: {', '.join(missing)}"
                    )
                actor = self._actor_manager.require(actor_id)
                changed = self._inventories.move(
                    actor.actor_id,
                    command["from"],
                    command["fromIndex"],
                    command["to"],
                    command["toIndex"],
                )
                if changed:
                    self._bump_revision(1)
                    self.save()
                return {
                    "actorId": actor.actor_id,
                    "action": "inventory_move",
                    "result": {"moved": changed},
                    "revision": self.revision,
                    "inventory": self._inventories.snapshot(actor.actor_id),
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
        return [
            self._actor_payload(actor)
            for actor in self._actor_manager.visible_actors
        ]

    def _chat_payload(self, actor_id: str | None) -> list[dict[str, Any]]:
        if actor_id is None:
            return []
        return [
            message.to_public_payload()
            for message in self._chat.visible_to(actor_id)
        ]

    def _rect_tiles(self, x0: int, y0: int, width: int, height: int) -> tuple[list[list[int]], list[list[bool]]]:
        tiles = [
            [self._chunk_manager.tile_code(x0 + col, y0 + row) for col in range(width)]
            for row in range(height)
        ]
        walkable = [[self._chunk_manager.is_walkable(code) for code in row] for row in tiles]
        return tiles, walkable

    def _structures_payload(
        self, x0: int, y0: int, x1: int, y1: int
    ) -> list[dict[str, Any]]:
        return [
            block.to_dict()
            for block in self._structure_manager.blocks_in_rect(x0, y0, x1, y1)
        ]

    def world_snapshot(self) -> dict[str, Any]:
        with self._lock:
            self.expire_account_presence()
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
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return a full viewport centered on one actor.

        The viewport rectangle registers local-region interest (with the
        ecology clock, or explicit *now*) so only viewed regions stay active.
        """
        for label, value in (("view_width", view_width), ("view_height", view_height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{label} must be an integer")
        if view_width < 1 or view_height < 1:
            raise ValueError("view dimensions must be positive")
        if view_width > CLIENT_VIEW_MAX_WIDTH or view_height > CLIENT_VIEW_MAX_HEIGHT:
            raise ValueError("view dimensions are too large")
        registration_now = (
            self._ecology.now() if now is None else _coerce_timestamp(now)
        )

        with self._lock:
            self.expire_account_presence()
            center = self.visible_actor(center_actor_id)
            if center is None:
                raise WorldError(f"Unknown visible actor {center_actor_id!r}.")
            x0 = center.x - view_width // 2
            y0 = center.y - view_height // 2
            generated = self.ensure_rect(x0, y0, view_width, view_height)
            x1 = x0 + view_width - 1
            y1 = y0 + view_height - 1
            if self._ecology.note_interest_rect(
                x0, y0, x1, y1, now=registration_now
            ):
                self._bump_revision(1)
                self._dirty = True
                self.save()
            tiles, walkable = self._rect_tiles(x0, y0, view_width, view_height)
            center_body = self._bodies.require(center.actor_id)
            sleeping = bool(center_body.sleeping)
            sleep_elapsed = (
                round(center_body.sleep_elapsed, 2) if sleeping else 0.0
            )
            sleep_quality_value = (
                round(self._sleep_quality_for(center), 3) if sleeping else None
            )
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "lastViewGenerated": generated,
                "selfActorId": center.actor_id,
                "solar": self._solar_snapshot(
                    registration_now, center.x, center.y
                ).to_payload(),
                "self": self._actor_payload(center),
                "actors": self._actors_payload(),
                "chat": self._chat_payload(center.actor_id),
                "inventory": self._inventories.snapshot(center.actor_id),
                "body": self._bodies.public_snapshot(center.actor_id),
                "resting": center.actor_id in self._resting,
                "sleeping": sleeping,
                "sleepElapsed": sleep_elapsed,
                "sleepCanWake": center_body.sleep_can_wake,
                "sleepQuality": sleep_quality_value,
                "campfires": self._campfires_payload(x0, y0, x1, y1),
                "entities": [
                    entity.to_dict()
                    for entity in self._entity_manager.in_rect(x0, y0, x1, y1)
                ],
                "structures": self._structures_payload(x0, y0, x1, y1),
                "creatures": [
                    creature.to_dict()
                    for creature in self._ecology.creatures_in_rect(
                        x0, y0, x1, y1
                    )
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
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return the compact observation around one actor.

        The world metadata and full actor list are still returned, so a
        controller can detect a world switch even if its actor ID no longer
        exists in the new world.  A present actor registers observation-area
        interest for the active-region TTL.
        """
        if isinstance(radius, bool) or not isinstance(radius, int):
            raise ValueError("radius must be an integer")
        if radius < 1 or radius > 8:
            raise ValueError("radius must be between 1 and 8")
        registration_now = (
            self._ecology.now() if now is None else _coerce_timestamp(now)
        )

        with self._lock:
            self.expire_account_presence()
            center = self.visible_actor(center_actor_id)
            area = None
            entities_payload: list[dict[str, Any]] = []
            structures_payload: list[dict[str, Any]] = []
            creatures_payload: list[dict[str, Any]] = []
            campfires_payload: list[dict[str, Any]] = []
            resting = False
            sleeping = False
            sleep_elapsed = 0.0
            sleep_can_wake = False
            sleep_quality_value: float | None = None
            if center is not None:
                width = radius * 2 + 1
                x0 = center.x - radius
                y0 = center.y - radius
                self.ensure_rect(x0, y0, width, width)
                x1 = x0 + width - 1
                y1 = y0 + width - 1
                if self._ecology.note_interest_rect(
                    x0, y0, x1, y1, now=registration_now
                ):
                    self._bump_revision(1)
                    self._dirty = True
                    self.save()
                tiles, walkable = self._rect_tiles(x0, y0, width, width)
                area = {
                    "x0": x0,
                    "y0": y0,
                    "width": width,
                    "height": width,
                    "tiles": tiles,
                    "walkable": walkable,
                }
                entities_payload = [
                    entity.to_dict()
                    for entity in self._entity_manager.in_rect(x0, y0, x1, y1)
                ]
                structures_payload = self._structures_payload(x0, y0, x1, y1)
                creatures_payload = [
                    creature.to_dict()
                    for creature in self._ecology.creatures_in_rect(
                        x0, y0, x1, y1
                    )
                ]
                campfires_payload = self._campfires_payload(x0, y0, x1, y1)
                resting = center.actor_id in self._resting
                center_body = self._bodies.get(center.actor_id)
                sleeping = bool(center_body is not None and center_body.sleeping)
                if center_body is not None:
                    sleep_can_wake = center_body.sleep_can_wake
                    if sleeping:
                        sleep_elapsed = round(center_body.sleep_elapsed, 2)
                if sleeping:
                    sleep_quality_value = round(
                        self._sleep_quality_for(center), 3
                    )
            return {
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "revision": self.revision,
                "generatedChunks": self._chunk_manager.count,
                "selfActorId": center.actor_id if center is not None else None,
                "solar": (
                    self._solar_snapshot(
                        registration_now, center.x, center.y
                    ).to_payload()
                    if center is not None
                    else None
                ),
                "self": self._actor_payload(center) if center is not None else None,
                "actors": self._actors_payload(),
                "chat": self._chat_payload(
                    center.actor_id if center is not None else None
                ),
                "inventory": (
                    self._inventories.snapshot(center.actor_id)
                    if center is not None
                    else None
                ),
                "body": (
                    self._bodies.public_snapshot(center.actor_id)
                    if center is not None
                    else None
                ),
                "resting": (
                    resting if center is not None else None
                ),
                "sleeping": sleeping,
                "sleepElapsed": sleep_elapsed,
                "sleepCanWake": sleep_can_wake,
                "sleepQuality": sleep_quality_value,
                "campfires": campfires_payload,
                "entities": entities_payload,
                "structures": structures_payload,
                "creatures": creatures_payload,
                "radius": radius,
                "area": area,
            }

    # -------------------------------------------------------------- persistence

    def save(self) -> None:
        with self._lock:
            self.updated_at = _utc_now()
            actor_ids = [actor.actor_id for actor in self._actor_manager.actors]
            payload = {
                "format": SAVE_FORMAT,
                "worldId": self.world_id,
                "worldName": self.name,
                "generator": self.generator_id,
                "seed": self.seed,
                "chunkSize": CHUNK_SIZE,
                "actors": [actor.to_dict() for actor in self._actor_manager.actors],
                "chat": self._chat.to_payload(),
                "entities": self._entity_manager.to_payload(),
                "structures": self._structure_manager.to_payload(),
                "ecology": self._ecology.to_payload(),
                "chunks": self._chunk_manager.save_payload(),
                "inventories": self._inventories.to_payload(actor_ids),
                "bodies": self._bodies.to_payload(actor_ids),
                "campfires": [
                    campfire.to_payload()
                    for campfire in sorted(
                        self._campfires.values(),
                        key=lambda campfire: (
                            campfire.y,
                            campfire.x,
                            campfire.campfire_id,
                        ),
                    )
                ],
                "twig_cooldowns": {
                    entity_id: self._twig_cooldowns[entity_id]
                    for entity_id in sorted(self._twig_cooldowns)
                },
                "resting": sorted(self._resting),
                "flower_regrowth": {
                    f"{x},{y}": when
                    for (x, y), when in sorted(self._flower_regrowth.items())
                },
                "accounts": self._accounts.to_payload(),
                "createdAt": self.created_at,
                "updatedAt": self.updated_at,
            }
            temp_path = self.save_path.with_name(self.save_path.name + ".tmp")
            try:
                self.save_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path.write_bytes(pack_wire(payload))
            except (OSError, WireEncodeError) as error:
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
