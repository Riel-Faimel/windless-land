"""Generic positioned actors and the manager that owns them.

An actor is identified by a stable ``actor_id``. Its ``kind`` is descriptive
metadata (``human`` or ``ai``); movement, collision, speech and spawning are
the same operations for every actor. ``ActorManager`` composes a terrain probe
and owns the actors, while ``World`` handles locking, persistence, revisions
and controller coordination.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .errors import WorldError
from .managed import ManagedObject
from .validation import require_int

ACTOR_KINDS = ("human", "ai")
DEFAULT_HUMAN_NAME = "Human"
DEFAULT_AI_NAME = "DeepSeek"
MAX_ACTOR_NAME_LENGTH = 24
MAX_ACTOR_ID_LENGTH = 128
MAX_ACTOR_MOVE_STEPS = 64
MAX_SPEECH_LENGTH = 160
MAX_SPAWN_RADIUS = 64


def normalize_speech_text(text: Any) -> str:
    """Validate and normalize one speech/chat line with the existing rules."""
    if not isinstance(text, str):
        raise ValueError("speech must be a string")
    message = text.strip()
    if message == "":
        raise ValueError("speech must not be empty")
    if len(message) > MAX_SPEECH_LENGTH:
        raise ValueError(f"speech must be at most {MAX_SPEECH_LENGTH} characters")
    return message


def normalize_actor_name(name: Any, label: str = "actor") -> str:
    if not isinstance(name, str):
        raise ValueError(f"{label} name must be a string")
    value = name.strip()
    if value == "":
        raise ValueError(f"{label} name must not be empty")
    if len(value) > MAX_ACTOR_NAME_LENGTH:
        raise ValueError(f"{label} name must be at most {MAX_ACTOR_NAME_LENGTH} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} name must not contain control characters")
    return value


def normalize_actor_kind(kind: Any) -> str:
    if not isinstance(kind, str) or kind.strip() == "":
        raise ValueError("actor kind must be a non-empty string")
    value = kind.strip().lower()
    if value not in ACTOR_KINDS:
        raise ValueError(f"actor kind must be one of {ACTOR_KINDS}")
    return value


def normalize_actor_id(actor_id: Any) -> str:
    if not isinstance(actor_id, str):
        raise ValueError("actorId must be a string")
    value = actor_id.strip()
    if value == "":
        raise ValueError("actorId must not be empty")
    if len(value) > MAX_ACTOR_ID_LENGTH:
        raise ValueError(f"actorId must be at most {MAX_ACTOR_ID_LENGTH} characters")
    if any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-" for ch in value):
        raise ValueError("actorId may contain only letters, digits, '.', '_', ':' and '-'")
    return value


class TerrainProbe(Protocol):
    """Interface the actor manager needs from the terrain manager."""

    def probe_walkable(self, x: int, y: int) -> tuple[bool, bool]:
        """Return ``(walkable, generated)`` for one world cell."""
        ...


@dataclass(frozen=True, slots=True)
class Actor(ManagedObject):
    """One positioned, movable actor."""

    actor_id: str
    actor_kind: str
    name: str
    x: int
    y: int
    steps: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "actor_id", normalize_actor_id(self.actor_id))
        object.__setattr__(self, "actor_kind", normalize_actor_kind(self.actor_kind))
        object.__setattr__(self, "name", normalize_actor_name(self.name, self.actor_kind))
        require_int(self.x, f"{self.actor_kind}.x")
        require_int(self.y, f"{self.actor_kind}.y")
        steps = require_int(self.steps, f"{self.actor_kind}.steps")
        if steps < 0:
            raise ValueError(f"{self.actor_kind}.steps must not be negative")
        object.__setattr__(self, "steps", steps)

    @property
    def kind(self) -> str:
        return self.actor_kind

    def to_dict(self) -> dict[str, Any]:
        return {
            "actorId": self.actor_id,
            "kind": self.actor_kind,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "steps": self.steps,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> "Actor":
        if not isinstance(payload, dict):
            raise ValueError("actor payload must be an object")
        return cls(
            actor_id=payload.get("actorId"),
            actor_kind=payload.get("kind"),
            name=payload.get("name"),
            x=payload.get("x"),
            y=payload.get("y"),
            steps=payload.get("steps", 0),
        )


@dataclass(frozen=True, slots=True)
class BlockedBy:
    """Machine-readable reason why a movement stopped."""

    kind: str
    actor_id: str | None = None
    actor_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"kind": self.kind}
        if self.actor_id is not None:
            payload["actorId"] = self.actor_id
        if self.actor_name is not None:
            payload["name"] = self.actor_name
        return payload


@dataclass(frozen=True, slots=True)
class MoveOutcome:
    """Result of one actor-movement command."""

    actor: Actor
    moved: int
    blocked: BlockedBy | None = None
    generated: int = 0


@dataclass(frozen=True, slots=True)
class SpawnOutcome:
    """Result of adding a new actor to the world."""

    actor: Actor
    generated: int = 0


class ActorManager:
    """Owns all actors and applies generic actor operations.

    There is no hard-coded human or AI slot. Callers address actors by
    ``actor_id``; movement and speech rules are shared by all kinds.
    """

    def __init__(
        self,
        actors: Iterable[Actor],
        terrain: TerrainProbe | None = None,
    ) -> None:
        if terrain is None:
            raise TypeError("ActorManager requires a terrain probe")
        items = list(actors)
        if not items:
            raise ValueError("ActorManager requires at least one actor")
        self._actors: dict[str, Actor] = {}
        for actor in items:
            if not isinstance(actor, Actor):
                raise TypeError("ActorManager accepts Actor instances")
            if actor.actor_id in self._actors:
                raise ValueError(f"duplicate actorId {actor.actor_id!r}")
            self._actors[actor.actor_id] = actor
        self._hidden: set[str] = set()
        self._terrain = terrain
        self._speech: dict[str, tuple[str, float]] = {}

    # -------------------------------------------------------------- access

    @property
    def actors(self) -> tuple[Actor, ...]:
        return tuple(self._actors.values())

    @property
    def actor_count(self) -> int:
        return len(self._actors)

    @property
    def visible_actors(self) -> tuple[Actor, ...]:
        return tuple(
            actor
            for actor in self._actors.values()
            if actor.actor_id not in self._hidden
        )

    def is_hidden(self, actor_id: str) -> bool:
        return actor_id in self._hidden

    def hide(self, actor_id: str) -> None:
        actor = self.require(actor_id)
        self._hidden.add(actor.actor_id)

    def show_nearest(self, actor_id: str) -> tuple[Actor, int]:
        """Show an actor, relocating to the nearest free walkable cell if needed."""
        actor = self.require(actor_id)
        occupied = {
            (other.x, other.y)
            for other in self._actors.values()
            if other.actor_id != actor.actor_id and other.actor_id not in self._hidden
        }
        generated = 0
        spot: tuple[int, int] | None = None
        if (actor.x, actor.y) not in occupied:
            walkable, created = self._terrain.probe_walkable(actor.x, actor.y)
            generated += int(created)
            if walkable:
                spot = (actor.x, actor.y)
        if spot is None:
            for radius in range(1, MAX_SPAWN_RADIUS + 1):
                for dx, dy in _ring_cells(radius):
                    x, y = actor.x + dx, actor.y + dy
                    if (x, y) in occupied:
                        continue
                    walkable, created = self._terrain.probe_walkable(x, y)
                    generated += int(created)
                    if walkable:
                        spot = (x, y)
                        break
                if spot is not None:
                    break
        if spot is None:
            raise WorldError("No open tile is available to restore the actor.")
        if spot != (actor.x, actor.y):
            actor = replace(actor, x=spot[0], y=spot[1])
            self._actors[actor.actor_id] = actor
        self._hidden.discard(actor.actor_id)
        return actor, generated

    def get(self, actor_id: str) -> Actor | None:
        return self._actors.get(actor_id)

    def require(self, actor_id: str) -> Actor:
        try:
            return self._actors[normalize_actor_id(actor_id)]
        except (KeyError, ValueError) as error:
            raise WorldError(f"Unknown actor {actor_id!r}.") from error

    def __iter__(self) -> Iterator[Actor]:
        return iter(self._actors.values())

    # -------------------------------------------------------------- movement

    def spawn(
        self,
        kind: str,
        name: str,
        *,
        actor_id: str | None = None,
        anchor_actor_id: str | None = None,
    ) -> SpawnOutcome:
        """Add an actor near an existing actor, never on an occupied cell."""
        clean_kind = normalize_actor_kind(kind)
        clean_name = normalize_actor_name(name, clean_kind)
        new_id = normalize_actor_id(str(uuid.uuid4()) if actor_id is None else actor_id)
        if new_id in self._actors:
            raise ValueError(f"duplicate actorId {new_id!r}")
        anchor = (
            self.require(anchor_actor_id)
            if anchor_actor_id is not None
            else next(iter(self._actors.values()))
        )
        occupied = {
            (actor.x, actor.y)
            for actor in self._actors.values()
            if actor.actor_id not in self._hidden
        }
        generated = 0
        spot: tuple[int, int] | None = None
        for radius in range(1, MAX_SPAWN_RADIUS + 1):
            for dx, dy in _ring_cells(radius):
                x, y = anchor.x + dx, anchor.y + dy
                if (x, y) in occupied:
                    continue
                walkable, created = self._terrain.probe_walkable(x, y)
                generated += int(created)
                if walkable:
                    spot = (x, y)
                    break
            if spot is not None:
                break
        if spot is None:
            raise WorldError("No open tile is available for the new actor.")
        actor = Actor(new_id, clean_kind, clean_name, spot[0], spot[1], 0)
        self._actors[new_id] = actor
        return SpawnOutcome(actor=actor, generated=generated)

    @staticmethod
    def _validate_move_offsets(dx: int, dy: int) -> None:
        if isinstance(dx, bool) or isinstance(dy, bool) or not isinstance(dx, int) or not isinstance(dy, int):
            raise ValueError("movement offsets must be integers")
        if dx == 0 and dy == 0:
            raise ValueError("movement must change position")
        if abs(dx) > 1 or abs(dy) > 1:
            raise ValueError("movement is limited to one grid cell at a time")

    def move(self, actor_id: str, dx: int, dy: int, steps: int = 1) -> MoveOutcome:
        """Move any actor up to *steps* cells in one unit direction."""
        actor = self.require(actor_id)
        self._validate_move_offsets(dx, dy)
        steps = require_int(steps, "steps")
        if steps < 1 or steps > MAX_ACTOR_MOVE_STEPS:
            raise ValueError(f"steps must be between 1 and {MAX_ACTOR_MOVE_STEPS}")

        occupied = {
            (other.x, other.y): other
            for other in self._actors.values()
            if other.actor_id != actor.actor_id and other.actor_id not in self._hidden
        }
        x, y = actor.x, actor.y
        moved = 0
        blocked: BlockedBy | None = None
        generated = 0
        for _ in range(steps):
            target_x, target_y = x + dx, y + dy
            occupant = occupied.get((target_x, target_y))
            if occupant is not None:
                blocked = BlockedBy("actor", occupant.actor_id, occupant.name)
                break
            walkable, created = self._terrain.probe_walkable(target_x, target_y)
            generated += int(created)
            if not walkable:
                blocked = BlockedBy("terrain")
                break
            x, y = target_x, target_y
            moved += 1

        if moved > 0:
            actor = replace(actor, x=x, y=y, steps=actor.steps + moved)
            self._actors[actor.actor_id] = actor
        return MoveOutcome(actor=actor, moved=moved, blocked=blocked, generated=generated)

    # -------------------------------------------------------------- speech

    def set_speech(self, actor_id: str, text: str, duration: float = 8.0) -> str:
        self.require(actor_id)
        message = normalize_speech_text(text)
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise ValueError("duration must be a number")
        seconds = float(duration)
        if seconds <= 0 or seconds > 60:
            raise ValueError("duration must be between 0 and 60 seconds")
        self._speech[actor_id] = (message, time.monotonic() + seconds)
        return message

    def active_speech(self, actor_id: str) -> str | None:
        speech = self._speech.get(actor_id)
        if speech is None:
            return None
        text, expires_at = speech
        if time.monotonic() >= expires_at:
            self._speech.pop(actor_id, None)
            return None
        return text

    def rename(self, actor_id: str, name: str) -> Actor:
        actor = self.require(actor_id)
        renamed = replace(actor, name=normalize_actor_name(name, actor.actor_kind))
        self._actors[actor.actor_id] = renamed
        return renamed


def _ring_cells(radius: int) -> Iterator[tuple[int, int]]:
    """Yield cells on one Chebyshev ring, nearest cardinal cells first."""
    if radius == 1:
        yield from ((1, 0), (-1, 0), (0, 1), (0, -1),
                    (1, 1), (-1, 1), (1, -1), (-1, -1))
        return
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if max(abs(dx), abs(dy)) == radius:
                yield dx, dy
