"""Runtime controller identities and actor claims.

A controller is a local process or agent that has been granted authority over
one actor. The server keeps controllers only for the lifetime of the process;
the actor itself is persisted in the world. A controller token is the
credential used for actor-scoped reads and commands. The session's host token
can create controllers and perform world-level reads and shutdowns.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from .actors import Actor, normalize_actor_kind
from .world import World

DEFAULT_CONTROLLER_TTL_SECONDS = 20.0


class ControllerError(Exception):
    """A controller claim or release was rejected."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class Controller:
    controller_id: str
    token: str
    actor_id: str
    kind: str
    created_at: float
    last_seen: float


@dataclass(frozen=True, slots=True)
class ClaimOutcome:
    controller: Controller
    actor: Actor
    created: bool
    reclaimed: bool


class ControllerManager:
    """Thread-safe registry of controller tokens and actor claims.

    Controllers are runtime resources; actors are owned by the world. A claim
    either attaches to an existing actor (explicitly, or by reusing the first
    available actor of the requested kind) or creates a new actor.
    """

    def __init__(
        self,
        world_provider: Callable[[], World],
        *,
        ttl_seconds: float = DEFAULT_CONTROLLER_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._world_provider = world_provider
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self._controllers: dict[str, Controller] = {}
        self._tokens: dict[str, str] = {}
        self._claims: dict[str, str] = {}

    # -------------------------------------------------------------- lookup

    def resolve(self, token: str) -> Controller | None:
        """Return the controller for a bearer token and refresh its lease."""
        with self._lock:
            controller_id = self._tokens.get(token)
            if controller_id is None:
                return None
            controller = self._controllers.get(controller_id)
            if controller is None:
                return None
            controller.last_seen = self._clock()
            return controller

    def release(self, token: str) -> bool:
        with self._lock:
            controller_id = self._tokens.get(token)
            if controller_id is None:
                return False
            self._revoke_locked(controller_id)
            return True

    def release_actor(self, actor_id: str) -> int:
        """Revoke every controller currently assigned to one actor."""
        with self._lock:
            controller_ids = [
                controller.controller_id
                for controller in self._controllers.values()
                if controller.actor_id == actor_id
            ]
            for controller_id in controller_ids:
                self._revoke_locked(controller_id)
            return len(controller_ids)

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._controllers)

    def _revoke_locked(self, controller_id: str) -> None:
        controller = self._controllers.pop(controller_id, None)
        if controller is None:
            return
        self._tokens.pop(controller.token, None)
        if self._claims.get(controller.actor_id) == controller_id:
            self._claims.pop(controller.actor_id, None)

    def _available_locked(self, actor_id: str, now: float) -> bool:
        controller_id = self._claims.get(actor_id)
        if controller_id is None:
            return True
        controller = self._controllers.get(controller_id)
        if controller is None:
            self._claims.pop(actor_id, None)
            return True
        return now - controller.last_seen >= self.ttl_seconds

    # -------------------------------------------------------------- claim

    def claim(
        self,
        kind: str,
        *,
        name: str | None = None,
        actor_id: str | None = None,
        reuse: bool = False,
        spawn_near_actor_id: str | None = None,
        rename: bool = False,
        force: bool = False,
    ) -> ClaimOutcome:
        """Grant a controller for one actor.

        With ``actorId`` the claim targets that actor. With ``reuse`` it takes
        the first unclaimed actor of the requested kind, and only creates one if
        none is available. Otherwise a new actor is created. Human clients pass
        ``reuse=True``; the AI plugin creates an actor once and thereafter claims
        its bound actor by id.
        """
        clean_kind = normalize_actor_kind(kind)
        if reuse and actor_id is not None:
            raise ValueError("actorId and reuse cannot be combined")
        if rename and actor_id is None:
            raise ValueError("rename requires an explicit actorId")

        world = self._world_provider()
        with self._lock:
            now = self._clock()
            created = False
            reclaimed = False
            target: Actor | None = None
            if actor_id is not None:
                target = world.actor(actor_id)
                if target is None:
                    raise ControllerError(404, "ACTOR_NOT_FOUND", f"Unknown actor {actor_id!r}.")
                if world.is_account_actor(target.actor_id):
                    raise ControllerError(
                        403,
                        "ACCOUNT_REQUIRED",
                        "Account actors must use account login.",
                    )
                if target.actor_kind != clean_kind:
                    raise ControllerError(
                        409,
                        "ACTOR_KIND_MISMATCH",
                        f"Actor {actor_id!r} is a {target.actor_kind}, not a {clean_kind}.",
                    )
                available = self._available_locked(actor_id, now)
                if not available and not force:
                    raise ControllerError(
                        409,
                        "ACTOR_CLAIMED",
                        f"Actor {actor_id!r} is already controlled by another controller.",
                    )
            elif reuse:
                target = next(
                    (
                        actor for actor in world.actors
                        if actor.actor_kind == clean_kind
                        and not world.is_account_actor(actor.actor_id)
                        and not world.is_actor_hidden(actor.actor_id)
                        and self._available_locked(actor.actor_id, now)
                    ),
                    None,
                )
            if target is None and actor_id is None:
                target = world.add_actor(
                    clean_kind,
                    name,
                    anchor_actor_id=spawn_near_actor_id,
                ).actor
                created = True

            assert target is not None
            if rename and name is not None:
                target = world.rename_actor(target.actor_id, name)

            previous_controller_id = self._claims.get(target.actor_id)
            if previous_controller_id is not None:
                self._revoke_locked(previous_controller_id)
                reclaimed = True
            controller = Controller(
                controller_id=f"ctrl-{uuid.uuid4()}",
                token=secrets.token_urlsafe(32),
                actor_id=target.actor_id,
                kind=clean_kind,
                created_at=now,
                last_seen=now,
            )
            self._controllers[controller.controller_id] = controller
            self._tokens[controller.token] = controller.controller_id
            self._claims[target.actor_id] = controller.controller_id
            return ClaimOutcome(
                controller=controller,
                actor=target,
                created=created,
                reclaimed=reclaimed,
            )

    def claim_account(self, actor_id: str, kind: str) -> ClaimOutcome:
        """Give an account login a fresh controller, always revoking the old one."""
        clean_kind = normalize_actor_kind(kind)
        world = self._world_provider()
        with self._lock:
            target = world.actor(actor_id)
            if target is None:
                raise ControllerError(404, "ACTOR_NOT_FOUND", f"Unknown actor {actor_id!r}.")
            if target.actor_kind != clean_kind:
                raise ControllerError(
                    409,
                    "ACTOR_KIND_MISMATCH",
                    f"Actor {actor_id!r} is a {target.actor_kind}, not a {clean_kind}.",
                )
            now = self._clock()
            previous_controller_id = self._claims.get(target.actor_id)
            reclaimed = False
            if previous_controller_id is not None:
                self._revoke_locked(previous_controller_id)
                reclaimed = True
            controller = Controller(
                controller_id=f"ctrl-{uuid.uuid4()}",
                token=secrets.token_urlsafe(32),
                actor_id=target.actor_id,
                kind=clean_kind,
                created_at=now,
                last_seen=now,
            )
            self._controllers[controller.controller_id] = controller
            self._tokens[controller.token] = controller.controller_id
            self._claims[target.actor_id] = controller.controller_id
            return ClaimOutcome(
                controller=controller,
                actor=target,
                created=False,
                reclaimed=reclaimed,
            )
