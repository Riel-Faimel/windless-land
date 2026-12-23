"""Dedicated local game server process.

Loads one world, publishes its loopback HTTP endpoint in the session file and
waits until a manager requests shutdown or the process is interrupted. The
server is the only process that owns a mutable :class:`~adventure.world.World`.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

from .api import DEFAULT_SESSION_FILE, GameApiServer
from .errors import WorldError
from .simulation import WorldSimulation
from .world import World


def _print_native_diagnostics() -> None:
    if os.environ.get("YAM_NATIVE_DIAGNOSTICS", "").strip().lower() not in {
        "1",
        "true",
        "on",
        "yes",
    }:
        return
    from .native import status

    info = status()
    print(
        f"native acceleration: mode={info['mode']} "
        f"available={info['available']} version={info['version']} "
        f"compiler={info['compiler']} importError={info['importError']}",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m adventure.server",
        description="运行一个冒险世界服务端，等待桌面客户端和 AI 插件连接。",
    )
    parser.add_argument(
        "--save",
        type=Path,
        required=True,
        help="要打开的 world.msgpack 世界存档路径",
    )
    parser.add_argument(
        "--session-file",
        type=Path,
        default=DEFAULT_SESSION_FILE,
        help=f"运行时服务发现文件（默认：{DEFAULT_SESSION_FILE}）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机回环）")
    parser.add_argument("--port", type=int, default=0, help="监听端口，0 表示自动选择")
    parser.add_argument(
        "--join-code",
        default=None,
        help="固定加入码（默认每次启动随机生成并写入会话文件）",
    )
    parser.add_argument(
        "--presence-grace-seconds",
        type=float,
        default=30.0,
        help="账号无心跳后隐藏角色的宽限秒数（默认 30）",
    )
    args = parser.parse_args(argv)
    if args.presence_grace_seconds <= 0.0:
        parser.error("--presence-grace-seconds must be positive")

    save_path = args.save.resolve()
    session_file = args.session_file.resolve()
    try:
        world = World.load(save_path)
    except (WorldError, OSError) as error:
        print(f"无法打开世界：{error}", file=sys.stderr)
        return 2
    _print_native_diagnostics()

    stop_event = threading.Event()

    def request_stop() -> None:
        stop_event.set()

    api = GameApiServer(
        world,
        session_file,
        host=args.host,
        port=args.port,
        shutdown_callback=request_stop,
        join_code=args.join_code,
        presence_grace_seconds=args.presence_grace_seconds,
    )
    # Creature wandering and plant regrowth run on the server-owned shared
    # simulation loop.  Unit tests construct World/GameApiServer directly and
    # stay fully explicit; only this real server process enables the thread.
    simulation = WorldSimulation(world)
    previous_handlers: dict[int, object] = {}
    for signal_name in ("SIGINT", "SIGTERM"):
        number = getattr(signal, signal_name, None)
        if number is None:
            continue
        try:
            previous_handlers[number] = signal.getsignal(number)
            # Signal handlers receive (signum, frame); ignore the arguments
            # here and just wake the main thread.
            signal.signal(number, lambda *_args, wake=request_stop: wake())
        except (ValueError, OSError):
            # Not the main thread or an unsupported signal; the HTTP shutdown
            # route is still available.
            previous_handlers.pop(number, None)

    exit_code = 0
    try:
        api.start()
        simulation.start()
        print(
            f"冒险世界服务端已启动：{world.name} · 种子 {world.seed} · "
            f"http://{api.host}:{api.port}",
            flush=True,
        )
        print(f"存档：{world.save_path}", flush=True)
        print(f"会话文件：{api.session_file}", flush=True)
        stop_event.wait()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, WorldError) as error:
        print(f"无法启动服务端：{error}", file=sys.stderr)
        exit_code = 2
    finally:
        simulation.stop()
        api.stop()
        for number, handler in previous_handlers.items():
            try:
                signal.signal(number, handler)
            except (ValueError, OSError):
                pass
        try:
            world.save()
        except (WorldError, OSError) as error:
            print(f"关闭时保存世界失败：{error}", file=sys.stderr)
            exit_code = 2

    print("冒险世界服务端已停止。", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
