"""Actor objects and the manager that owns them.

``Actor`` is the shared interface/inheritance branch for things that have a
position and can move. ``Human`` and ``Companion`` only describe their own
state; collision, spawning and speech lifetime are coordinated by
``ActorManager``, which composes the terrain probe it needs.
"""

from __future__ import annotations

import time
from abc import ABC
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .errors import WorldError
from .managed import ManagedObject
from .validation import require_int

MAX_COMPANION_NAME_LENGTH = 24
MAX_COMPANION_STEPS = 64
MAX_SPEECH_LENGTH = 160
DEFAULT_COMPANION_NAME = "DeepSeek"
DEFAULT_HUMAN_NAME = "Human"


def normalize_actor_name(name: Any, label: str = "actor") -> str:
    if not isinstance(name, str):
        raise ValueError(f"{label} name must be a string")
    value = name.strip()
    if value == "":
        raise ValueError(f"{label} name must not be empty")
    if len(value) > MAX_COMPANION_NAME_LENGTH:
        raise ValueError(f"{label} name must be at most {MAX_COMPANION_NAME_LENGTH} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} name must not contain control characters")
    return value


def normalize_companion_name(name: Any) -> str:
    """Companion-specific spelling kept for callers and API compatibility."""
    return normalize_actor_name(name, "companion")


class TerrainProbe(Protocol):
    """Interface the actor manager needs from the terrain manager."""

    def probe_walkable(self, x: int, y: int) -> tuple[bool, bool]:
        """Return ``(walkable, generated)`` for one world cell."""
        ...


@dataclass(frozen=True, slots=True)
class Actor(ManagedObject, ABC):
    """Shared state for positioned, movable actors."""

    name: str
    x: int
    y: int
    steps: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", normalize_actor_name(self.name, self.kind))
        require_int(self.x, f"{self.kind}.x")
        require_int(self.y, f"{self.kind}.y")
        steps = require_int(self.steps, f"{self.kind}.steps")
        if steps < 0:
            raise ValueError(f"{self.kind}.steps must not be negative")
        object.__setattr__(self, "steps", steps)


@dataclass(frozen=True, slots=True)
class Human(Actor):
    """The human-controlled actor."""

    @property
    def kind(self) -> str:
        return "human"

    def to_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "steps": self.steps}

    @classmethod
    def from_dict(cls, payload: Any) -> "Human":
        if not isinstance(payload, dict):
            raise ValueError("player payload must be an object")
        return cls(
            name=DEFAULT_HUMAN_NAME,
            x=payload.get("x"),
            y=payload.get("y"),
            steps=payload.get("steps", 0),
        )


@dataclass(frozen=True, slots=True)
class Companion(Actor):
    """The AI-controlled actor."""

    @property
    def kind(self) -> str:
        return "companion"

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "x": self.x, "y": self.y, "steps": self.steps}

    @classmethod
    def from_dict(cls, payload: Any) -> "Companion":
        if not isinstance(payload, dict):
            raise ValueError("companion payload must be an object")
        return cls(
            name=payload.get("name"),
            x=payload.get("x"),
            y=payload.get("y"),
            steps=payload.get("steps", 0),
        )


@dataclass(frozen=True, slots=True)
class MoveOutcome:
    """Result of one actor-movement request; the World manager persists it."""

    moved: int
    blocked: str | None = None
    generated: int = 0


@dataclass(frozen=True, slots=True)
class JoinOutcome:
    """Result of joining or reusing the companion."""

    companion: Companion
    created: bool
    renamed: bool = False
    generated: int = 0


class ActorManager:
    """Owns the human and companion and coordinates their movement.

    The manager composes a :class:`TerrainProbe` instead of inheriting terrain
    or save logic. Revision accounting and persistence remain the World
    manager's responsibility.
    """

    def __init__(
        self,
        human: Human,
        companion: Companion | None = None,
        terrain: TerrainProbe | None = None,
    ) -> None:
        if not isinstance(human, Human):
            raise TypeError("human must be a Human actor")
        if companion is not None and not isinstance(companion, Companion):
            raise TypeError("companion must be a Companion or None")
        if terrain is None:
            raise TypeError("ActorManager requires a terrain probe")
        self._human = human
        self._companion = companion
        self._terrain = terrain
        self._speech: tuple[str, float] | None = None

    @property
    def human(self) -> Human:
        return self._human

    @property
    def companion(self) -> Companion | None:
        return self._companion

    @staticmethod
    def _validate_move_offsets(dx: int, dy: int) -> None:
        if isinstance(dx, bool) or isinstance(dy, bool) or not isinstance(dx, int) or not isinstance(dy, int):
            raise ValueError("movement offsets must be integers")
        if dx == 0 and dy == 0:
            raise ValueError("movement must change position")
        if abs(dx) > 1 or abs(dy) > 1:
            raise ValueError("movement is limited to one grid cell at a time")

    def move_human(self, dx: int, dy: int) -> MoveOutcome:
        """Move the human one step unless the companion or terrain blocks it."""
        self._validate_move_offsets(dx, dy)
        target_x, target_y = self._human.x + dx, self._human.y + dy
        if self._companion is not None and (target_x, target_y) == (self._companion.x, self._companion.y):
            return MoveOutcome(moved=0, blocked="companion")
        walkable, generated = self._terrain.probe_walkable(target_x, target_y)
        if not walkable:
            return MoveOutcome(moved=0, blocked="terrain", generated=int(generated))
        self._human = replace(
            self._human,
            x=target_x,
            y=target_y,
            steps=self._human.steps + 1,
        )
        return MoveOutcome(moved=1, generated=int(generated))

    def join_companion(self, name: str | None = None) -> JoinOutcome:
        """Join or reuse the companion, spawning beside the human if needed."""
        clean = normalize_companion_name(name) if name is not None else None
        if self._companion is not None:
            if clean is not None and self._companion.name != clean:
                self._companion = replace(self._companion, name=clean)
                return JoinOutcome(companion=self._companion, created=False, renamed=True)
            return JoinOutcome(companion=self._companion, created=False)

        candidates = (
            (1, 0), (-1, 0), (0, 1), (0, -1),
            (1, 1), (-1, 1), (1, -1), (-1, -1),
        )
        spawn: tuple[int, int] | None = None
        generated = 0
        for dx, dy in candidates:
            x, y = self._human.x + dx, self._human.y + dy
            walkable, created = self._terrain.probe_walkable(x, y)
            generated += int(created)
            if walkable:
                spawn = (x, y)
                break
        if spawn is None:
            raise WorldError("No open adjacent tile is available for the AI companion.")
        self._companion = Companion(
            clean or DEFAULT_COMPANION_NAME,
            spawn[0],
            spawn[1],
            0,
        )
        return JoinOutcome(companion=self._companion, created=True, generated=generated)

    def move_companion(self, dx: int, dy: int, steps: int = 1) -> MoveOutcome:
        """Move the companion up to *steps* cells in one direction."""
        self._validate_move_offsets(dx, dy)
        steps = require_int(steps, "steps")
        if steps < 1 or steps > MAX_COMPANION_STEPS:
            raise ValueError(f"steps must be between 1 and {MAX_COMPANION_STEPS}")
        if self._companion is None:
            raise WorldError("The AI companion has not joined yet.")

        x, y = self._companion.x, self._companion.y
        moved = 0
        blocked: str | None = None
        generated = 0
        for _ in range(steps):
            target_x, target_y = x + dx, y + dy
            if (target_x, target_y) == (self._human.x, self._human.y):
                blocked = "human"
                break
            walkable, created = self._terrain.probe_walkable(target_x, target_y)
            generated += int(created)
            if not walkable:
                blocked = "terrain"
                break
            x, y = target_x, target_y
            moved += 1

        if moved > 0:
            self._companion = replace(
                self._companion,
                x=x,
                y=y,
                steps=self._companion.steps + moved,
            )
        return MoveOutcome(moved=moved, blocked=blocked, generated=generated)

    def set_companion_speech(self, text: str, duration: float = 8.0) -> None:
        if self._companion is None:
            raise WorldError("The AI companion has not joined yet.")
        if not isinstance(text, str):
            raise ValueError("speech must be a string")
        message = text.strip()
        if message == "":
            raise ValueError("speech must not be empty")
        if len(message) > MAX_SPEECH_LENGTH:
            raise ValueError(f"speech must be at most {MAX_SPEECH_LENGTH} characters")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise ValueError("duration must be a number")
        seconds = float(duration)
        if seconds <= 0 or seconds > 60:
            raise ValueError("duration must be between 0 and 60 seconds")
        self._speech = (message, time.monotonic() + seconds)

    def active_companion_speech(self) -> str | None:
        speech = self._speech
        if speech is None:
            return None
        text, expires_at = speech
        if time.monotonic() >= expires_at:
            return None
        return text
