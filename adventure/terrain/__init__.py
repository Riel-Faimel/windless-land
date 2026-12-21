"""Modular terrain generation: chunks, modules, generators and appearance."""

from .appearance import AppearanceError, TerrainAppearance, get_generator_appearance
from .chunk import CHUNK_SIZE, VARIANTS_PER_TERRAIN, Chunk, chunk_key, parse_chunk_key
from .context import CHUNK_SAMPLE_POINTS, GenerationContext, hash_u64, rand_fraction
from .generator import (
    CELL_CHOICE_SALT,
    DEFAULT_K_COMPAT,
    DEFAULT_MIN_SHARE,
    ChunkGenerator,
    GeneratorSpec,
    TerrainGenerationError,
    apply_compatibility,
    apply_integrity,
    normalize_shares,
)
from .generators import DEFAULT_GENERATOR_ID, generator_ids, get_generator
from .grass import GrassTerrain
from .manager import ChunkManager
from .registry import TerrainRegistry
from .river import RiverTerrain
from .spec import TerrainModule, TerrainSpec

__all__ = [
    "AppearanceError",
    "CELL_CHOICE_SALT",
    "CHUNK_SAMPLE_POINTS",
    "CHUNK_SIZE",
    "Chunk",
    "ChunkGenerator",
    "ChunkManager",
    "DEFAULT_GENERATOR_ID",
    "DEFAULT_K_COMPAT",
    "DEFAULT_MIN_SHARE",
    "GenerationContext",
    "GeneratorSpec",
    "GrassTerrain",
    "RiverTerrain",
    "TerrainAppearance",
    "TerrainGenerationError",
    "TerrainModule",
    "TerrainRegistry",
    "TerrainSpec",
    "VARIANTS_PER_TERRAIN",
    "apply_compatibility",
    "apply_integrity",
    "chunk_key",
    "generator_ids",
    "get_generator",
    "get_generator_appearance",
    "hash_u64",
    "normalize_shares",
    "parse_chunk_key",
    "rand_fraction",
]
