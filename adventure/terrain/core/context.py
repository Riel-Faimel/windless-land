"""Deterministic generation context and noise primitives."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ...seeds import MASK64, mix64
from .chunk import CHUNK_SIZE

_CHUNK_SAMPLE_OFFSETS = (2, 5, 8, 11, 14)
CHUNK_SAMPLE_POINTS = tuple(
    (x, y) for y in _CHUNK_SAMPLE_OFFSETS for x in _CHUNK_SAMPLE_OFFSETS
)

_NOISE_SALT_STEP = 0x9E3779B97F4A7C15
_RANDOM_X = 0x9E3779B97F4A7C15
_RANDOM_Y = 0xC2B2AE3D27D4EB4F
_RANDOM_SALT = 0xBF58476D1CE4E5B9


def hash_u64(seed_int: int, x: int, y: int, salt: int = 0) -> int:
    """Return a stable 64-bit hash for a seed, coordinate and salt."""
    value = int(seed_int) & MASK64
    value ^= ((int(x) & MASK64) * _RANDOM_X) & MASK64
    value ^= ((int(y) & MASK64) * _RANDOM_Y) & MASK64
    value ^= ((int(salt) & MASK64) * _RANDOM_SALT) & MASK64
    return mix64(value)


def _unit_float(value: int) -> float:
    return (value >> 11) * (1.0 / (1 << 53))


def rand_fraction(seed_int: int, x: int, y: int, salt: int = 0) -> float:
    """Return a deterministic value in ``[0, 1)``."""
    return _unit_float(hash_u64(seed_int, x, y, salt))


def _smoothstep(value: float) -> float:
    return value * value * (3.0 - 2.0 * value)


def value_noise(
    seed_int: int,
    x: float,
    y: float,
    scale: float,
    salt: int = 0,
    *,
    linear: bool = False,
) -> float:
    """Return 2D value noise in ``[0, 1]``.

    Smoothstep interpolation gives soft fields. ``linear=True`` keeps a
    nonzero gradient at lattice points, which is useful for distance-to-contour
    fields such as rivers.
    """
    if scale <= 0:
        raise ValueError("noise scale must be positive")
    grid_x = x / scale
    grid_y = y / scale
    x0 = math.floor(grid_x)
    y0 = math.floor(grid_y)
    raw_x = grid_x - x0
    raw_y = grid_y - y0
    tx = raw_x if linear else _smoothstep(raw_x)
    ty = raw_y if linear else _smoothstep(raw_y)

    def corner(ix: int, iy: int) -> float:
        return _unit_float(hash_u64(seed_int, ix, iy, salt))

    v00 = corner(x0, y0)
    v10 = corner(x0 + 1, y0)
    v01 = corner(x0, y0 + 1)
    v11 = corner(x0 + 1, y0 + 1)
    a = v00 + (v10 - v00) * tx
    b = v01 + (v11 - v01) * tx
    return a + (b - a) * ty


def fractal_noise(
    seed_int: int,
    x: float,
    y: float,
    *,
    scale: float,
    octaves: int = 1,
    persistence: float = 0.5,
    lacunarity: float = 2.0,
    salt: int = 0,
    linear: bool = False,
) -> float:
    """Return normalized fBm value noise in ``[0, 1]``."""
    if isinstance(octaves, bool) or not isinstance(octaves, int) or octaves < 1:
        raise ValueError("octaves must be a positive integer")
    if scale <= 0:
        raise ValueError("noise scale must be positive")
    if persistence <= 0 or lacunarity <= 1:
        raise ValueError("noise persistence must be positive and lacunarity must exceed 1")
    total = 0.0
    weight = 1.0
    total_weight = 0.0
    current_scale = float(scale)
    for octave in range(octaves):
        total += weight * value_noise(
            seed_int,
            x,
            y,
            current_scale,
            salt + octave * _NOISE_SALT_STEP,
            linear=linear,
        )
        total_weight += weight
        weight *= persistence
        current_scale /= lacunarity
    return total / total_weight


@dataclass(frozen=True, slots=True)
class GenerationContext:
    """Everything a terrain module needs for deterministic chunk generation."""

    seed_int: int
    generator_id: str
    chunk_x: int
    chunk_y: int

    @property
    def chunk_origin(self) -> tuple[int, int]:
        return self.chunk_x * CHUNK_SIZE, self.chunk_y * CHUNK_SIZE

    @property
    def chunk_samples(self) -> tuple[tuple[int, int], ...]:
        origin_x, origin_y = self.chunk_origin
        return tuple(
            (origin_x + dx, origin_y + dy) for dx, dy in CHUNK_SAMPLE_POINTS
        )

    def rand(self, x: int, y: int, salt: int = 0) -> float:
        return rand_fraction(self.seed_int, x, y, salt)

    def value_noise(
        self,
        x: float,
        y: float,
        scale: float,
        salt: int = 0,
        *,
        linear: bool = False,
    ) -> float:
        return value_noise(self.seed_int, x, y, scale, salt, linear=linear)

    def fbm(
        self,
        x: float,
        y: float,
        *,
        scale: float,
        octaves: int = 1,
        persistence: float = 0.5,
        lacunarity: float = 2.0,
        salt: int = 0,
        linear: bool = False,
    ) -> float:
        return fractal_noise(
            self.seed_int,
            x,
            y,
            scale=scale,
            octaves=octaves,
            persistence=persistence,
            lacunarity=lacunarity,
            salt=salt,
            linear=linear,
        )
