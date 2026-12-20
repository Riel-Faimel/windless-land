"""Command-line entry point for the adventure world-generation prototype."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .world import World, WorldError

DEFAULT_SAVE = Path(__file__).resolve().parents[1] / "saves" / "adventure.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m adventure",
        description="空地世界生成原型：种子按需生成区块，自动保存，方向键移动。",
    )
    parser.add_argument(
        "--save",
        type=Path,
        default=DEFAULT_SAVE,
        help=f"存档 JSON 路径（默认：{DEFAULT_SAVE}）",
    )
    parser.add_argument(
        "--seed",
        help="新世界使用的种子；仅在没有存档或指定 --new 时有效",
    )
    parser.add_argument(
        "--new",
        action="store_true",
        help="忽略已有存档并用给定/随机种子创建新世界（会覆盖当前存档）",
    )
    args = parser.parse_args(argv)

    save_path: Path = args.save
    if args.seed is not None and save_path.exists() and not args.new:
        parser.error("存档已存在；使用 --new 覆盖它，或用 --save 指定另一个存档路径。")

    try:
        world = World.open_or_create(save_path, seed=args.seed, force_new=args.new)
    except (WorldError, OSError) as error:
        print(f"无法打开或创建世界：{error}", file=sys.stderr)
        return 2

    from .ui import run_app  # Import Qt only after a world is available.

    return run_app(world)


if __name__ == "__main__":
    raise SystemExit(main())
