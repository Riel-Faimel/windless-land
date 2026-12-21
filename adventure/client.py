"""Remote game client and the process entry point for the desktop window.

The client process never opens a ``World`` or writes a save file. It discovers
the server through the session file, renders human-centered snapshots and sends
the human's direction keys through the client API. The AI plugin uses the same
session file but the separate AI routes.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

from .api import APP_NAME, CLIENT_PROTOCOL_VERSION, DEFAULT_SESSION_FILE
from .errors import WorldError
from .world import CHUNK_SIZE

DEFAULT_TIMEOUT_SECONDS = 3.0
# Paint can ask for one extra row/column while the camera is fractional. Ask
# the server for a small margin so the client-side tile cache has those cells.
VIEW_MARGIN = 2


class RemoteWorldError(WorldError):
    """A connection or protocol failure while talking to the game server."""


@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_file: Path
    host: str
    port: int
    token: str
    save_path: str
    world_id: str
    name: str
    seed: str


def read_session(session_file: str | Path = DEFAULT_SESSION_FILE) -> SessionInfo:
    """Read and validate the server discovery file written by the server."""
    path = Path(session_file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise RemoteWorldError(
            f"没有找到运行中的冒险世界服务端（会话文件 {path}）。"
            "请先在管理界面启动世界，或运行 python -m adventure.server。"
        ) from error
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise RemoteWorldError(f"服务端会话文件不是有效的 JSON：{path}") from error
    if not isinstance(payload, dict) or payload.get("app") != APP_NAME:
        raise RemoteWorldError(f"会话文件不属于冒险世界服务端：{path}")
    if payload.get("apiVersion") != 2:
        raise RemoteWorldError(
            f"服务端 API 版本不受支持：{payload.get('apiVersion')!r}（客户端需要 2）。"
        )
    client_version = payload.get("clientApiVersion")
    if client_version != CLIENT_PROTOCOL_VERSION:
        raise RemoteWorldError(
            f"服务端客户端协议版本不受支持：{client_version!r}"
            f"（客户端需要 {CLIENT_PROTOCOL_VERSION}）。"
        )
    host = payload.get("host")
    port = payload.get("port")
    token = payload.get("token")
    if not isinstance(host, str) or not host:
        raise RemoteWorldError("服务端会话文件缺少 host。")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RemoteWorldError("服务端会话文件中的 port 无效。")
    if not isinstance(token, str) or token == "":
        raise RemoteWorldError("服务端会话文件缺少 token。")
    save_path = payload.get("savePath")
    seed = payload.get("seed")
    world_id = payload.get("worldId")
    name = payload.get("name") or seed or path.stem
    return SessionInfo(
        session_file=path,
        host=host,
        port=port,
        token=token,
        save_path=save_path if isinstance(save_path, str) else "",
        world_id=world_id if isinstance(world_id, str) else "",
        name=name if isinstance(name, str) else path.stem,
        seed=seed if isinstance(seed, str) else "",
    )


class RemoteWorld:
    """Client-side view of a world owned by another process.

    It exposes the small interface the PySide6 window needs (positions, speech,
    cached tiles, ``ensure_view`` and ``move_player``). Network calls are
    synchronous for now; the server is local, so the key press and the 120 ms
    UI poll remain lightweight.
    """

    def __init__(
        self,
        session_file: str | Path = DEFAULT_SESSION_FILE,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.session_file = Path(session_file)
        self.timeout = timeout
        self._session = read_session(self.session_file)
        host = self._session.host
        if host in ("0.0.0.0", "::", "[::]"):
            host = "127.0.0.1"
        self.base_url = f"http://{host}:{self._session.port}"
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        self.name = self._session.name
        self.world_id = self._session.world_id
        self.seed = self._session.seed
        self.save_path = Path(self._session.save_path)
        self.revision = -1
        self.chunk_count = 0
        self.last_view_generated = 0
        self.x = 0
        self.y = 0
        self.steps = 0
        self.human = SimpleNamespace(x=0, y=0, steps=0)
        self.companion = None
        self.updated_at: str | None = None
        self._speech: str | None = None
        self._view: dict[str, Any] | None = None

    # -------------------------------------------------------------- protocol

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._session.token}",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            message = f"服务端返回 HTTP {error.code}。"
            try:
                payload = json.loads(error.read().decode("utf-8"))
                message = payload.get("error", {}).get("message") or message
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                pass
            raise RemoteWorldError(message) from error
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise RemoteWorldError(
                f"无法连接冒险世界服务端 {self.base_url}：{error}"
            ) from error
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RemoteWorldError("服务端返回了无效的 JSON。") from error
        if not isinstance(payload, dict):
            raise RemoteWorldError("服务端返回了无效的响应。")
        if payload.get("ok") is not True:
            info = payload.get("error")
            message = info.get("message") if isinstance(info, dict) else None
            raise RemoteWorldError(message or "服务端拒绝了请求。")
        return payload

    def _apply_state(self, state: Any) -> None:
        if not isinstance(state, dict) or not isinstance(state.get("view"), dict):
            raise RemoteWorldError("服务端返回了无效的世界状态。")
        try:
            human = state["human"]
            view = state["view"]
            tiles = view["tiles"]
            self.name = str(state["name"])
            self.world_id = str(state.get("worldId") or self.world_id)
            self.seed = str(state["seed"])
            self.revision = int(state["revision"])
            self.chunk_count = int(state["generatedChunks"])
            self.last_view_generated = int(state.get("lastViewGenerated", 0))
            self.save_path = Path(state.get("savePath") or self._session.save_path)
            self.x = int(human["x"])
            self.y = int(human["y"])
            self.steps = int(human.get("steps", 0))
            self.human = SimpleNamespace(x=self.x, y=self.y, steps=self.steps)
            self.updated_at = state.get("updatedAt")
            self._speech = state.get("speech")
            companion = state.get("companion")
            if companion is None:
                self.companion = None
            else:
                self.companion = SimpleNamespace(
                    name=str(companion["name"]),
                    x=int(companion["x"]),
                    y=int(companion["y"]),
                    steps=int(companion.get("steps", 0)),
                )
            self._view = {
                "x0": int(view["x0"]),
                "y0": int(view["y0"]),
                "width": int(view["width"]),
                "height": int(view["height"]),
                "tiles": tiles,
            }
            if len(tiles) != self._view["height"] or any(
                len(row) != self._view["width"] for row in tiles
            ):
                raise ValueError("view dimensions do not match its tiles")
        except (KeyError, TypeError, ValueError) as error:
            raise RemoteWorldError(f"服务端返回了不完整的世界状态：{error}") from error

    def _view_size(self, cols: int, rows: int) -> tuple[int, int]:
        if isinstance(cols, bool) or isinstance(rows, bool) or cols < 1 or rows < 1:
            raise ValueError("viewport must have positive integer dimensions")
        return cols + VIEW_MARGIN * 2, rows + VIEW_MARGIN * 2

    # -------------------------------------------------------------- UI interface

    @property
    def player_chunk(self) -> tuple[int, int]:
        return self.x // CHUNK_SIZE, self.y // CHUNK_SIZE

    def active_companion_speech(self) -> str | None:
        return self._speech

    def ensure_view(self, cols: int, rows: int) -> int:
        width, height = self._view_size(cols, rows)
        query = urlencode({"width": width, "height": height})
        payload = self._request("GET", f"/api/client/state?{query}")
        self._apply_state(payload.get("state"))
        return self.last_view_generated

    def sync_view(self, cols: int, rows: int) -> int:
        return self.ensure_view(cols, rows)

    def move_player(
        self,
        dx: int,
        dy: int,
        *,
        view: tuple[int, int] | None = None,
    ) -> bool:
        cols, rows = view if view is not None else (33, 20)
        width, height = self._view_size(cols, rows)
        payload = self._request(
            "POST",
            "/api/client/move",
            {"dx": dx, "dy": dy, "width": width, "height": height},
        )
        self._apply_state(payload.get("state"))
        return payload.get("moved") == 1

    def tile_code(self, x: int, y: int) -> int:
        view = self._view
        if view is None:
            return 0
        col = x - view["x0"]
        row = y - view["y0"]
        if 0 <= row < view["height"] and 0 <= col < view["width"]:
            return int(view["tiles"][row][col])
        return 0


def request_server_shutdown(
    session_file: str | Path = DEFAULT_SESSION_FILE,
    *,
    timeout: float = 2.0,
) -> bool:
    """Ask a local server to exit cleanly. Returns False if it is already gone."""
    try:
        session = read_session(session_file)
    except RemoteWorldError:
        return False
    host = session.host
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    request = urllib.request.Request(
        f"http://{host}:{session.port}/api/shutdown",
        data=b"{}",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {session.token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout):
            return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def run_client(
    world: RemoteWorld,
    *,
    stop_server_on_exit: bool = False,
) -> int:
    """Run the PySide6 window against a remote world."""
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .ui import MainWindow, apply_dark_theme

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)

    try:
        world.sync_view(33, 20)
    except (WorldError, OSError) as error:
        print(f"[adventure] 无法连接服务端：{error}", file=sys.stderr)
        QMessageBox.critical(None, "无法连接世界", str(error))
        return 2

    window = MainWindow(world, persist_on_close=False)

    def on_connection_lost(message: str) -> None:
        QMessageBox.critical(
            window,
            "连接已断开",
            f"与冒险世界服务端的连接已断开：\n{message}",
        )
        window.close()

    window.connectionLost.connect(on_connection_lost)
    window.show()
    window.raise_()
    window.activateWindow()
    window.canvas.setFocus()
    try:
        return app.exec()
    finally:
        if stop_server_on_exit:
            request_server_shutdown(world.session_file)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m adventure.client",
        description="连接到运行中的冒险世界服务端并打开桌面客户端窗口。",
    )
    parser.add_argument(
        "--session",
        type=Path,
        default=DEFAULT_SESSION_FILE,
        help=f"服务端会话文件（默认：{DEFAULT_SESSION_FILE}）",
    )
    parser.add_argument(
        "--stop-server-on-exit",
        action="store_true",
        help="客户端退出时请求该服务端正常关闭（管理界面启动客户端时会传入）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"单次 HTTP 请求超时秒数（默认：{DEFAULT_TIMEOUT_SECONDS}）",
    )
    args = parser.parse_args(argv)

    try:
        world = RemoteWorld(args.session, timeout=args.timeout)
    except (WorldError, OSError) as error:
        print(f"[adventure] {error}", file=sys.stderr)
        return 2
    return run_client(world, stop_server_on_exit=args.stop_server_on_exit)


if __name__ == "__main__":
    raise SystemExit(main())
