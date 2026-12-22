"""Small bridge used by ``ElevationField`` to construct native terrain state."""

from __future__ import annotations

from . import get_backend


def field_for_root(root_key: int):
    """Return a native TerrainField for a SeedTree root, or ``None``."""
    backend = get_backend()
    if backend is None:
        return None
    return backend.TerrainField(root_key & ((1 << 64) - 1))


__all__ = ["field_for_root"]
