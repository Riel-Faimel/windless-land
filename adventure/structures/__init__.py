"""Independent post-terrain structure layer.

Terrain is generated exactly as before.  Only after a chunk exists does the
structure layer run, with its own block palette, specs, module protocol,
registry, context and manager.  Structure modules never modify terrain and
never participate in terrain arbitration.  This first version is strictly
chunk-local (16x16); cross-chunk structures are not implemented yet.
"""

from .context import StructureContext
from .manager import (
    STRUCTURE_STATE_VERSION,
    StructureBlock,
    StructureManager,
    structure_chunk_roll,
)
from .modules import (
    DEFAULT_RUINED_FOUNDATION_MODULE,
    DEFAULT_STRUCTURE_MODULES,
    RuinedFoundationModule,
)
from .palette import (
    DEFAULT_STRUCTURE_BLOCKS,
    FLOOR_BLOCK,
    FLOOR_KIND,
    PILLAR_BLOCK,
    PILLAR_KIND,
    RUBBLE_BLOCK,
    RUBBLE_KIND,
    WALL_BLOCK,
    WALL_KIND,
)
from .registry import DEFAULT_STRUCTURE_REGISTRY, StructureRegistry
from .specs import (
    BlockPlacement,
    StructureBlockSpec,
    StructureModule,
    StructureSpec,
)

__all__ = [
    "BlockPlacement",
    "DEFAULT_RUINED_FOUNDATION_MODULE",
    "DEFAULT_STRUCTURE_BLOCKS",
    "DEFAULT_STRUCTURE_MODULES",
    "DEFAULT_STRUCTURE_REGISTRY",
    "FLOOR_BLOCK",
    "FLOOR_KIND",
    "PILLAR_BLOCK",
    "PILLAR_KIND",
    "RUBBLE_BLOCK",
    "RUBBLE_KIND",
    "RuinedFoundationModule",
    "STRUCTURE_STATE_VERSION",
    "StructureBlock",
    "StructureBlockSpec",
    "StructureContext",
    "StructureManager",
    "StructureModule",
    "StructureRegistry",
    "StructureSpec",
    "WALL_BLOCK",
    "WALL_KIND",
    "structure_chunk_roll",
]
