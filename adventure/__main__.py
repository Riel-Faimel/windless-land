"""Command-line entry point for the Adventure world manager."""

from __future__ import annotations

import argparse

from .api import DEFAULT_SESSION_FILE
from .world_store import DEFAULT_SAVES_DIR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m adventure",
        description=(
            "冒险世界管理界面：选择存档后启动独立服务端和客户端。"
            "服务端与客户端也可以分别用 python -m adventure.server 和 "
            "python -m adventure.client 启动。"
        ),
    )
    parser.add_argument(
        "--saves-dir",
        type=str,
        default=str(DEFAULT_SAVES_DIR),
        help=f"世界存档根目录（默认：{DEFAULT_SAVES_DIR}）",
    )
    parser.add_argument(
        "--session-file",
        type=str,
        default=str(DEFAULT_SESSION_FILE),
        help=f"服务端会话文件（默认：{DEFAULT_SESSION_FILE}）",
    )
    args = parser.parse_args(argv)

    from .launcher import run_manager  # Import Qt only when the manager starts.

    return run_manager(saves_dir=args.saves_dir, session_file=args.session_file)


if __name__ == "__main__":
    raise SystemExit(main())
