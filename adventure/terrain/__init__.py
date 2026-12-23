"""Terrain generation: pure fields, terrain modules and per-cell selection.

The public facade intentionally exports only the stable layer boundaries.
Field internals and plate derivation live in their own subpackages.
"""

from .core.chunk import (
    CHUNK_SIZE,
    VARIANTS_PER_TERRAIN,
    Chunk,
    chunk_key,
    parse_chunk_key,
)
from .core.context import (
    CHUNK_SAMPLE_POINTS,
    GenerationContext,
    hash_u64,
    rand_fraction,
)
from .core.generators import (
    DEFAULT_GENERATOR_ID,
    TERRAIN_V2,
    GeneratorSpec,
    generator_ids,
    get_generator,
)
from .core.manager import ChunkManager
from .core.registry import TerrainRegistry
from .display.appearance import (
    AppearanceError,
    TerrainAppearance,
    get_generator_appearance,
)
from .fields.latitude import (
    BAND_KEYS,
    BAND_NAMES,
    BAND_WIDTH_JITTER,
    BASE_BAND_WIDTH,
    PLATEAU_TEMPERATURES,
    TRANSITION_FRACTION,
    LatitudeBand,
    LatitudeLayout,
)
from .modules import (
    GrassTerrain,
    GreatRiverTerrain,
    OceanTerrain,
    RiverbankTerrain,
    RiverTerrain,
    SnowTerrain,
    StreamTerrain,
    TundraTerrain,
    WetlandTerrain,
)
from .modules.spec import (
    COMPATIBILITY_HIGH,
    COMPATIBILITY_LOW,
    COMPATIBILITY_MEDIUM,
    FieldBand,
    TerrainModule,
    TerrainSpec,
)
from .selection.generator import ChunkGenerator, TerrainGenerationError

__all__ = [
    "AppearanceError",
    "BAND_KEYS",
    "BAND_NAMES",
    "BAND_WIDTH_JITTER",
    "BASE_BAND_WIDTH",
    "CHUNK_SAMPLE_POINTS",
    "CHUNK_SIZE",
    "Chunk",
    "ChunkGenerator",
    "ChunkManager",
    "COMPATIBILITY_HIGH",
    "COMPATIBILITY_LOW",
    "COMPATIBILITY_MEDIUM",
    "DEFAULT_GENERATOR_ID",
    "FieldBand",
    "GenerationContext",
    "GeneratorSpec",
    "GrassTerrain",
    "GreatRiverTerrain",
    "LatitudeBand",
    "LatitudeLayout",
    "OceanTerrain",
    "PLATEAU_TEMPERATURES",
    "RiverTerrain",
    "RiverbankTerrain",
    "SnowTerrain",
    "StreamTerrain",
    "TERRAIN_V2",
    "TerrainAppearance",
    "TerrainGenerationError",
    "TerrainModule",
    "TerrainRegistry",
    "TerrainSpec",
    "TRANSITION_FRACTION",
    "TundraTerrain",
    "VARIANTS_PER_TERRAIN",
    "WetlandTerrain",
    "chunk_key",
    "generator_ids",
    "get_generator",
    "get_generator_appearance",
    "hash_u64",
    "parse_chunk_key",
    "rand_fraction",
]
