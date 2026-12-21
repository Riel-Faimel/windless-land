"""Single-file executable entry point and mode dispatcher.

PyInstaller starts this module with no package context. A mode argument lets
the same executable act as the manager, server and client:

    YamAdventure.exe                 manager
    YamAdventure.exe server ...      dedicated server
    YamAdventure.exe client ...      desktop client

Source checkouts continue to use ``python -m adventure``,
``python -m adventure.server`` and ``python -m adventure.client``.
"""

from __future__ import annotations

import os
import sys


def _configure_frozen_stdio() -> None:
    """Route packaged child logs to the file chosen by the manager.

    Windowed PyInstaller executables may not expose usable sys.stdout/sys.stderr
    even when the parent redirected the OS handles. LocalGameSession passes the
    log path explicitly, so server startup errors remain diagnosable.
    """
    if not getattr(sys, "frozen", False):
        return
    log_path = os.environ.get("YAM_ADVENTURE_STDIO_LOG")
    if not log_path:
        return
    try:
        stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            return
    sys.stdout = stream
    sys.stderr = stream


def main(argv: list[str] | None = None) -> int:
    _configure_frozen_stdio()
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in {"server", "client"}:
        mode = arguments.pop(0)
        if mode == "server":
            from .server import main as run_server

            return run_server(arguments)
        from .client import main as run_client_process

        return run_client_process(arguments)
    if arguments and arguments[0] == "manager":
        arguments.pop(0)
    from .__main__ import main as run_manager

    return run_manager(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
