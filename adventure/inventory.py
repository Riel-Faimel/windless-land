"""Items, stacks and per-actor inventories.

Every actor (human or AI) owns the same inventory: a fixed 9-slot hotbar and a
fixed 27-slot backpack. Inventories are server-authoritative: only the world's
command/helper code mutates them, view/observation snapshots carry the acting
actor's inventory, and the save file persists every actor's inventory.

Stacks are plain JSON objects ``{"item": <item id>, "count": <int>}``; an empty
slot is ``None``. This module is Qt-free and does not know about HTTP.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: Bottom hotbar: always visible in the desktop client.
HOTBAR_SIZE = 9
#: Backpack: opened with Tab or I in the desktop client.
BACKPACK_SIZE = 27
INVENTORY_CONTAINERS = ("hotbar", "backpack")
CONTAINER_SIZES = {"hotbar": HOTBAR_SIZE, "backpack": BACKPACK_SIZE}

#: Default maximum stack size. Each item definition may override it.
MAX_STACK_SIZE = 99
DEFAULT_MAX_STACK_SIZE = MAX_STACK_SIZE

#: Wall-clock seconds a picked flower cluster takes to grow back.
FLOWER_REGROWTH_SECONDS = 60.0

FLOWER_ITEM_ID = "flower_cluster"
RASPBERRY_ITEM_ID = "raspberry"


@dataclass(frozen=True, slots=True)
class ItemDefinition:
    """Display and stacking rules for one collectible item."""

    item_id: str
    name: str
    max_stack: int = MAX_STACK_SIZE


ITEM_DEFINITIONS: dict[str, ItemDefinition] = {
    FLOWER_ITEM_ID: ItemDefinition(FLOWER_ITEM_ID, "花簇", max_stack=MAX_STACK_SIZE),
    RASPBERRY_ITEM_ID: ItemDefinition(RASPBERRY_ITEM_ID, "树莓", max_stack=MAX_STACK_SIZE),
}


# --------------------------------------------------------------------- helpers


def item_name(item_id: Any) -> str:
    """Return the display name for *item_id* (falling back to the raw id)."""
    definition = ITEM_DEFINITIONS.get(item_id) if isinstance(item_id, str) else None
    return definition.name if definition is not None else str(item_id)


def normalize_item_id(item: Any) -> str:
    if not isinstance(item, str) or item not in ITEM_DEFINITIONS:
        raise ValueError(f"unknown item {item!r}")
    return item


def _normalize_count(count: Any, label: str = "count") -> int:
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValueError(f"{label} must be an integer")
    if count < 1:
        raise ValueError(f"{label} must be positive")
    return count


def normalize_container(container: Any) -> str:
    if not isinstance(container, str) or container not in CONTAINER_SIZES:
        raise ValueError(
            f"inventory container must be one of {', '.join(INVENTORY_CONTAINERS)}"
        )
    return container


def validate_slot_index(container: str, index: Any) -> int:
    container = normalize_container(container)
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValueError("inventory slot index must be an integer")
    size = CONTAINER_SIZES[container]
    if index < 0 or index >= size:
        raise ValueError(f"{container} index must be between 0 and {size - 1}")
    return index


def _normalize_stack(stack: Any) -> dict[str, Any] | None:
    if stack is None:
        return None
    if not isinstance(stack, Mapping):
        raise ValueError("inventory stack must be an object or null")
    item = normalize_item_id(stack.get("item"))
    count = _normalize_count(stack.get("count"), f"{item}.count")
    max_stack = ITEM_DEFINITIONS[item].max_stack
    if count > max_stack:
        raise ValueError(f"stack count for {item} must not exceed {max_stack}")
    return {"item": item, "count": count}


def empty_inventory() -> dict[str, list[dict[str, Any] | None]]:
    """Return a fresh, JSON-ready empty inventory."""
    return {
        "hotbar": [None] * HOTBAR_SIZE,
        "backpack": [None] * BACKPACK_SIZE,
    }


def normalize_inventory(payload: Any) -> dict[str, list[dict[str, Any] | None]] | None:
    """Validate an inventory payload; return a canonical copy or ``None``."""
    try:
        return Inventory.from_dict(payload).to_dict()
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------- inventory


class Inventory:
    """One actor's fixed hotbar and backpack slots."""

    __slots__ = ("_slots",)

    def __init__(
        self,
        hotbar: Any = None,
        backpack: Any = None,
    ) -> None:
        self._slots: dict[str, list[dict[str, Any] | None]] = {
            "hotbar": self._normalize_slots("hotbar", hotbar),
            "backpack": self._normalize_slots("backpack", backpack),
        }

    @staticmethod
    def _normalize_slots(container: str, slots: Any) -> list[dict[str, Any] | None]:
        size = CONTAINER_SIZES[container]
        if slots is None:
            return [None] * size
        if not isinstance(slots, (list, tuple)):
            raise ValueError(f"{container} must be a list")
        if len(slots) != size:
            raise ValueError(f"{container} must have exactly {size} slots")
        return [_normalize_stack(stack) for stack in slots]

    def to_dict(self) -> dict[str, list[dict[str, Any] | None]]:
        return {
            container: [
                None if stack is None else dict(stack)
                for stack in self._slots[container]
            ]
            for container in INVENTORY_CONTAINERS
        }

    @classmethod
    def from_dict(cls, payload: Any) -> "Inventory":
        if not isinstance(payload, Mapping):
            raise ValueError("inventory must be an object")
        return cls(payload.get("hotbar"), payload.get("backpack"))

    # -------------------------------------------------------------- queries

    def stack(self, container: str, index: int) -> dict[str, Any] | None:
        container = normalize_container(container)
        index = validate_slot_index(container, index)
        stack = self._slots[container][index]
        return None if stack is None else dict(stack)

    def total(self, item: str) -> int:
        item = normalize_item_id(item)
        return sum(
            stack["count"]
            for container in INVENTORY_CONTAINERS
            for stack in self._slots[container]
            if stack is not None and stack["item"] == item
        )

    def has_space(self) -> bool:
        """Whether at least one more item of any known kind could be stored."""
        for container in INVENTORY_CONTAINERS:
            for stack in self._slots[container]:
                if stack is None:
                    return True
                if stack["count"] < ITEM_DEFINITIONS[stack["item"]].max_stack:
                    return True
        return False

    def can_accept(self, item: str, count: int = 1) -> bool:
        item = normalize_item_id(item)
        count = _normalize_count(count)
        room = 0
        max_stack = ITEM_DEFINITIONS[item].max_stack
        for container in INVENTORY_CONTAINERS:
            for stack in self._slots[container]:
                if stack is None:
                    room += max_stack
                elif stack["item"] == item:
                    room += max_stack - stack["count"]
                if room >= count:
                    return True
        return False

    # -------------------------------------------------------------- mutations

    def add(self, item: str, count: int = 1) -> int:
        """Add up to *count* items; return how many did not fit.

        Existing partial stacks are filled first, then empty slots, scanning
        the hotbar before the backpack.
        """
        item = normalize_item_id(item)
        count = _normalize_count(count)
        max_stack = ITEM_DEFINITIONS[item].max_stack
        remaining = count
        for container in INVENTORY_CONTAINERS:
            for stack in self._slots[container]:
                if remaining <= 0:
                    break
                if stack is not None and stack["item"] == item and stack["count"] < max_stack:
                    added = min(max_stack - stack["count"], remaining)
                    stack["count"] += added
                    remaining -= added
        for container in INVENTORY_CONTAINERS:
            if remaining <= 0:
                break
            slots = self._slots[container]
            for index, stack in enumerate(slots):
                if remaining <= 0:
                    break
                if stack is not None:
                    continue
                added = min(max_stack, remaining)
                slots[index] = {"item": item, "count": added}
                remaining -= added
        return remaining

    def move(
        self,
        from_container: str,
        from_index: int,
        to_container: str,
        to_index: int,
    ) -> bool:
        """Move one whole stack; return whether the inventory changed.

        Moving onto an empty slot transfers the stack. Moving onto the same
        item merges as much as fits (the remainder stays at the source).
        Moving onto a different item swaps the two stacks. An empty source is
        rejected; moving a slot onto itself is a successful no-op.
        """
        from_container = normalize_container(from_container)
        to_container = normalize_container(to_container)
        from_index = validate_slot_index(from_container, from_index)
        to_index = validate_slot_index(to_container, to_index)
        source_slots = self._slots[from_container]
        target_slots = self._slots[to_container]
        source = source_slots[from_index]
        if source is None:
            raise ValueError("source slot is empty")
        if from_container == to_container and from_index == to_index:
            return False
        target = target_slots[to_index]
        if target is None:
            target_slots[to_index] = source
            source_slots[from_index] = None
            return True
        if target["item"] == source["item"]:
            max_stack = ITEM_DEFINITIONS[target["item"]].max_stack
            room = max_stack - target["count"]
            if room <= 0:
                return False
            moved = min(room, source["count"])
            target["count"] += moved
            source["count"] -= moved
            if source["count"] == 0:
                source_slots[from_index] = None
            return True
        target_slots[to_index] = source
        source_slots[from_index] = target
        return True


# --------------------------------------------------------------------- store


class InventoryStore:
    """Inventories for every actor, keyed by stable actor ID.

    Missing actors lazily receive an empty inventory, so newly spawned actors
    (and old saves without an ``inventories`` key) need no special setup.
    """

    def __init__(self, inventories: Mapping[str, Inventory] | None = None) -> None:
        self._inventories: dict[str, Inventory] = {}
        if inventories:
            for actor_id, inventory in inventories.items():
                if not isinstance(actor_id, str) or not isinstance(inventory, Inventory):
                    raise TypeError("inventories must map actor IDs to Inventory objects")
                self._inventories[actor_id] = inventory

    def _inventory(self, actor_id: str) -> Inventory:
        inventory = self._inventories.get(actor_id)
        if inventory is None:
            inventory = Inventory()
            self._inventories[actor_id] = inventory
        return inventory

    def has(self, actor_id: str) -> bool:
        return actor_id in self._inventories

    def snapshot(self, actor_id: str) -> dict[str, list[dict[str, Any] | None]]:
        return self._inventory(actor_id).to_dict()

    def add_item(self, actor_id: str, item: str, count: int = 1) -> int:
        return self._inventory(actor_id).add(item, count)

    def total(self, actor_id: str, item: str) -> int:
        return self._inventory(actor_id).total(item)

    def has_space(self, actor_id: str) -> bool:
        return self._inventory(actor_id).has_space()

    def can_accept(self, actor_id: str, item: str, count: int = 1) -> bool:
        return self._inventory(actor_id).can_accept(item, count)

    def move(
        self,
        actor_id: str,
        from_container: str,
        from_index: int,
        to_container: str,
        to_index: int,
    ) -> bool:
        return self._inventory(actor_id).move(
            from_container, from_index, to_container, to_index
        )

    def to_payload(self, actor_ids: Iterable[str]) -> dict[str, Any]:
        return {
            actor_id: self._inventory(actor_id).to_dict()
            for actor_id in actor_ids
        }

    @classmethod
    def from_payload(
        cls,
        payload: Any,
        actor_ids: Iterable[str],
    ) -> "InventoryStore":
        """Load the optional ``inventories`` save key.

        ``None``/missing means an old save: every actor starts with an empty
        inventory. Entries for unknown actor IDs are ignored; malformed entries
        for a known actor raise ``ValueError``.
        """
        store = cls()
        ids = list(actor_ids)
        if payload is None:
            for actor_id in ids:
                store._inventory(actor_id)
            return store
        if not isinstance(payload, Mapping):
            raise ValueError("inventories must be an object")
        for actor_id in ids:
            entry = payload.get(actor_id)
            if entry is None:
                store._inventory(actor_id)
            else:
                store._inventories[actor_id] = Inventory.from_dict(entry)
        return store


__all__ = [
    "BACKPACK_SIZE",
    "CONTAINER_SIZES",
    "DEFAULT_MAX_STACK_SIZE",
    "FLOWER_ITEM_ID",
    "FLOWER_REGROWTH_SECONDS",
    "HOTBAR_SIZE",
    "INVENTORY_CONTAINERS",
    "ITEM_DEFINITIONS",
    "ItemDefinition",
    "MAX_STACK_SIZE",
    "RASPBERRY_ITEM_ID",
    "Inventory",
    "InventoryStore",
    "empty_inventory",
    "item_name",
    "normalize_container",
    "normalize_inventory",
    "normalize_item_id",
    "validate_slot_index",
]
