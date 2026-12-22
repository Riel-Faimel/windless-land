"""Nearby public chat history: immutable messages and bounded persistence."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .actors import (
    Actor,
    normalize_actor_id,
    normalize_actor_kind,
    normalize_actor_name,
    normalize_speech_text,
)
from .validation import require_int

#: Chebyshev distance (in cells) used to snapshot the audience at send time.
#: Seven cells gives the approved 15x15 nearby-chat square.
CHAT_RADIUS = 7
#: Maximum persisted messages per world; appending drops the oldest.
CHAT_HISTORY_LIMIT = 200
#: Maximum recent visible messages returned by view/observe snapshots.
CHAT_SNAPSHOT_LIMIT = 50


def _finite_timestamp(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("chat message at must be a finite number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError("chat message at must be a finite non-negative number")
    return number


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """One immutable chat message with its send-time actor snapshot."""

    id: int
    at: float
    actor_id: str
    name: str
    kind: str
    text: str
    x: int
    y: int
    audience: tuple[str, ...]

    def __post_init__(self) -> None:
        message_id = require_int(self.id, "chat message id")
        if message_id < 1:
            raise ValueError("chat message id must be positive")
        at = _finite_timestamp(self.at)
        actor_id = normalize_actor_id(self.actor_id)
        kind = normalize_actor_kind(self.kind)
        name = normalize_actor_name(self.name, kind)
        text = normalize_speech_text(self.text)
        x = require_int(self.x, "chat message x")
        y = require_int(self.y, "chat message y")
        if isinstance(self.audience, (str, bytes)) or not isinstance(
            self.audience, Sequence
        ):
            raise TypeError("chat message audience must be a sequence of actor ids")
        audience: list[str] = []
        for value in self.audience:
            audience.append(normalize_actor_id(value))
        if len(set(audience)) != len(audience):
            raise ValueError("chat message audience must not contain duplicates")
        if actor_id not in audience:
            raise ValueError("chat message audience must include the speaker")
        object.__setattr__(self, "id", message_id)
        object.__setattr__(self, "at", at)
        object.__setattr__(self, "actor_id", actor_id)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)
        object.__setattr__(self, "audience", tuple(sorted(audience)))

    def to_public_payload(self) -> dict[str, Any]:
        """Return the public fields visible to clients."""
        return {
            "id": self.id,
            "at": self.at,
            "actorId": self.actor_id,
            "name": self.name,
            "kind": self.kind,
            "text": self.text,
            "x": self.x,
            "y": self.y,
        }

    def to_storage_payload(self) -> dict[str, Any]:
        """Return the persisted record, including the send-time audience."""
        payload = self.to_public_payload()
        payload["audience"] = list(self.audience)
        return payload

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ChatMessage":
        required = (
            "id",
            "at",
            "actorId",
            "name",
            "kind",
            "text",
            "x",
            "y",
        )
        missing = [key for key in required if key not in payload]
        if missing:
            raise ValueError(f"chat message is missing fields: {', '.join(missing)}")
        audience = payload.get("audience")
        if "audience" not in payload:
            # New saves always carry audience.  A hand-written/legacy record
            # without it is kept private to the speaker rather than broadcast.
            audience = (payload["actorId"],)
        return cls(
            id=payload["id"],
            at=payload["at"],
            actor_id=payload["actorId"],
            name=payload["name"],
            kind=payload["kind"],
            text=payload["text"],
            x=payload["x"],
            y=payload["y"],
            audience=audience,
        )


class ChatLog:
    """Bounded, ID-ordered world chat history."""

    __slots__ = ("_messages", "_next_id")

    def __init__(self, messages: Iterable[ChatMessage] = ()) -> None:
        if isinstance(messages, (str, bytes)):
            raise TypeError("chat messages must be an iterable of ChatMessage")
        try:
            items = list(messages)
        except TypeError as error:
            raise TypeError(
                "chat messages must be an iterable of ChatMessage"
            ) from error
        for message in items:
            if not isinstance(message, ChatMessage):
                raise TypeError("chat messages must contain ChatMessage instances")
        items.sort(key=lambda message: message.id)
        for previous, current in zip(items, items[1:]):
            if previous.id == current.id:
                raise ValueError(f"duplicate chat message id {current.id}")
        self._next_id = max((message.id for message in items), default=0) + 1
        self._messages = items[-CHAT_HISTORY_LIMIT:]

    @property
    def messages(self) -> tuple[ChatMessage, ...]:
        return tuple(self._messages)

    @property
    def next_id(self) -> int:
        return self._next_id

    def __len__(self) -> int:
        return len(self._messages)

    def append(
        self,
        actor: Actor,
        text: str,
        at: float,
        audience: Sequence[str],
    ) -> ChatMessage:
        if not isinstance(actor, Actor):
            raise TypeError("chat actor must be an Actor")
        message = ChatMessage(
            id=self._next_id,
            at=at,
            actor_id=actor.actor_id,
            name=actor.name,
            kind=actor.kind,
            text=text,
            x=actor.x,
            y=actor.y,
            audience=audience,
        )
        self._messages.append(message)
        self._next_id += 1
        if len(self._messages) > CHAT_HISTORY_LIMIT:
            del self._messages[: len(self._messages) - CHAT_HISTORY_LIMIT]
        return message

    def visible_to(self, actor_id: str) -> tuple[ChatMessage, ...]:
        """Return recent messages addressed to one actor, ascending by time/id."""
        actor_id = normalize_actor_id(actor_id)
        visible = [
            message for message in self._messages if actor_id in message.audience
        ]
        visible.sort(key=lambda message: (message.at, message.id))
        return tuple(visible[-CHAT_SNAPSHOT_LIMIT:])

    def to_payload(self) -> list[dict[str, Any]]:
        return [message.to_storage_payload() for message in self._messages]

    @classmethod
    def from_payload(cls, payload: object) -> "ChatLog":
        if isinstance(payload, (str, bytes)) or not isinstance(payload, Sequence):
            raise TypeError("chat payload must be a list of message objects")
        messages: list[ChatMessage] = []
        for index, entry in enumerate(payload):
            if not isinstance(entry, Mapping):
                raise TypeError(f"chat message {index} must be an object")
            try:
                messages.append(ChatMessage.from_payload(entry))
            except (TypeError, ValueError) as error:
                raise type(error)(f"chat message {index}: {error}") from error
        return cls(messages)


__all__ = [
    "CHAT_HISTORY_LIMIT",
    "CHAT_RADIUS",
    "CHAT_SNAPSHOT_LIMIT",
    "ChatLog",
    "ChatMessage",
]
