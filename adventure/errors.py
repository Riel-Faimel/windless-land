"""Shared exception types for the adventure core."""

from __future__ import annotations


class WorldError(Exception):
    """Base class for world/save failures."""


class SaveError(WorldError):
    """Raised when a save cannot be read or written."""


class InvalidSeedError(WorldError, ValueError):
    """Raised when an unusable seed is supplied."""
