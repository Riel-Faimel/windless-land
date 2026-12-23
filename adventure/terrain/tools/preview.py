"""ASCII terrain preview for terrain-v2 inspection and calibration."""

from __future__ import annotations

import argparse
import sys

from ...seeds import seed_value
from ..core.chunk import CHUNK_SIZE, Chunk
from ..core.generators import DEFAULT_GENERATOR_ID, get_generator
from ..selection.generator import ChunkGenerator

_SYMBOLS = {
    "grass": ".",
    "river": "R",
    "wetland": "w",
    "stream": "s",
    "great_river": "J",
    "ocean": "~",
    "tundra": "t",
    "snow": "*",
    "riverbank": "b",
}


def render_map(
    seed: str,
    *,
    generator_id: str = DEFAULT_GENERATOR_ID,
    x0: int = 0,
    y0: int = 0,
    width: int = 64,
    height: int = 32,
) -> str:
    if width < 1 or height < 1:
        raise ValueError("width and height must be positive")
    generator = get_generator(generator_id)
    chunk_generator = ChunkGenerator(generator, seed_value(seed))
    registry = generator.registry
    chunks: dict[tuple[int, int], Chunk] = {}
    rows: list[str] = []
    for world_y in range(y0, y0 + height):
        cy, local_y = divmod(world_y, CHUNK_SIZE)
        row: list[str] = []
        for world_x in range(x0, x0 + width):
            cx, local_x = divmod(world_x, CHUNK_SIZE)
            key = (cx, cy)
            chunk = chunks.get(key)
            if chunk is None:
                chunk = chunk_generator.generate_chunk(cx, cy)
                chunks[key] = chunk
            module, _variant = registry.decode(chunk.tile(local_x, local_y))
            row.append(_SYMBOLS.get(module.spec.key, "?"))
        rows.append("".join(row))
    return "\n".join(rows)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", default="terrain-v2-preview")
    parser.add_argument("--generator", default=DEFAULT_GENERATOR_ID)
    parser.add_argument("--x", type=int, default=0)
    parser.add_argument("--y", type=int, default=0)
    parser.add_argument("--width", type=int, default=64)
    parser.add_argument("--height", type=int, default=32)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(
            render_map(
                args.seed,
                generator_id=args.generator,
                x0=args.x,
                y0=args.y,
                width=args.width,
                height=args.height,
            )
        )
    except (TypeError, ValueError) as error:
        print(f"preview failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
