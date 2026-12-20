"""The managed-object interface.

Managers compose objects that implement this interface. It describes identity
and serialization, not ownership or coordination logic; those belong to the
manager that owns the object.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ManagedObject(ABC):
    """Interface for objects that a manager owns and persists."""

    @property
    @abstractmethod
    def kind(self) -> str:
        """Stable kind identifier (for example ``chunk`` or ``human``)."""
        raise NotImplementedError

    @abstractmethod
    def to_dict(self) -> dict[str, Any]:
        """Return the persistence shape owned by the relevant manager."""
        raise NotImplementedError
