"""Concrete structure modules registered by default."""

from .ruined_foundation import (
    DEFAULT_RUINED_FOUNDATION_MODULE,
    RuinedFoundationModule,
)

DEFAULT_STRUCTURE_MODULES = (DEFAULT_RUINED_FOUNDATION_MODULE,)

__all__ = [
    "DEFAULT_RUINED_FOUNDATION_MODULE",
    "DEFAULT_STRUCTURE_MODULES",
    "RuinedFoundationModule",
]
