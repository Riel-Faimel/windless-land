"""Process supervisor for a managed server/client pair.

The manager keeps the lifecycle rules here and out of Qt code: opening a world
starts a server subprocess, waits for its discovery file, then starts a client
subprocess. The client is launched with ``--stop-server-on-exit`` so closing the
game window also ends the local server.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .api import APP_NAME, DEFAULT_SESSION_FILE
from .client import request_server_shutdown
from .paths import application_root, default_log_dir

START_TIMEOUT_SECONDS = 20.0
LOG_TAIL_LIMIT = 6000


class GameSessionError(RuntimeError):
    """The managed server/client pair could not be started."""


@dataclass(frozen=True, slots=True)
class SessionState:
    server_running: bool
    client_running: bool
    server_exit_code: int | None
    client_exit_code: int | None


class LocalGameSession:
    """Owns one managed server subprocess and one client subprocess."""

    def __init__(
        self,
        world_path: str | Path,
        *,
        session_file: str | Path = DEFAULT_SESSION_FILE,
        root: str | Path | None = None,
        log_dir: str | Path | None = None,
        python: str | None = None,
        start_timeout: float = START_TIMEOUT_SECONDS,
    ) -> None:
        self.world_path = Path(world_path).resolve()
        self.root = Path(root).resolve() if root is not None else application_root()
        self.session_file = Path(session_file).resolve()
        if log_dir is None:
            self.log_dir = default_log_dir()
        else:
            self.log_dir = Path(log_dir).resolve()
        self.python = python or sys.executable
        self.start_timeout = start_timeout
        self.server_log_path = self.log_dir / "server.log"
        self.client_log_path = self.log_dir / "client.log"
        self._server: subprocess.Popen[bytes] | None = None
        self._client: subprocess.Popen[bytes] | None = None
        self._server_log = None
        self._client_log = None

    # -------------------------------------------------------------- state

    @property
    def active(self) -> bool:
        return self._server is not None or self._client is not None

    @property
    def server_pid(self) -> int | None:
        return self._server.pid if self._server is not None else None

    def poll(self) -> SessionState:
        server_code = self._server.poll() if self._server is not None else None
        client_code = self._client.poll() if self._client is not None else None
        return SessionState(
            server_running=self._server is not None and server_code is None,
            client_running=self._client is not None and client_code is None,
            server_exit_code=server_code,
            client_exit_code=client_code,
        )

    def read_log(self, which: str = "server", *, limit: int = LOG_TAIL_LIMIT) -> str:
        path = self.server_log_path if which == "server" else self.client_log_path
        try:
            data = path.read_bytes()
        except OSError:
            return ""
        if len(data) > limit:
            data = data[-limit:]
        return data.decode("utf-8", errors="replace").strip()

    # -------------------------------------------------------------- start

    def start(self) -> None:
        if self.active:
            raise GameSessionError("当前会话已经启动。")
        self._clear_stale_session()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        base_kwargs = {
            "cwd": str(self.root),
            "env": environment,
            "stdin": subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "creationflags": creationflags,
        }

        try:
            server_kwargs = {
                **base_kwargs,
                "env": {**environment, "YAM_ADVENTURE_STDIO_LOG": str(self.server_log_path)},
            }
            self._server_log = open(self.server_log_path, "wb")
            self._server = subprocess.Popen(
                self._mode_command(
                    "server",
                    "--save",
                    str(self.world_path),
                    "--session-file",
                    str(self.session_file),
                ),
                stdout=self._server_log,
                **server_kwargs,
            )
            self._wait_for_server()
            client_kwargs = {
                **base_kwargs,
                "env": {**environment, "YAM_ADVENTURE_STDIO_LOG": str(self.client_log_path)},
            }
            self._client_log = open(self.client_log_path, "wb")
            self._client = subprocess.Popen(
                self._mode_command(
                    "client",
                    "--session",
                    str(self.session_file),
                    "--stop-server-on-exit",
                ),
                stdout=self._client_log,
                **client_kwargs,
            )
        except BaseException:
            self._cleanup_after_failed_start()
            raise

    def _mode_command(self, mode: str, *arguments: str) -> list[str]:
        """Build a child command for a checkout or a frozen single-file build."""
        if getattr(sys, "frozen", False):
            return [sys.executable, mode, *arguments]
        return [self.python, "-m", f"adventure.{mode}", *arguments]

    def _wait_for_server(self) -> None:
        assert self._server is not None
        deadline = time.monotonic() + self.start_timeout
        while time.monotonic() < deadline:
            code = self._server.poll()
            if code is not None:
                self._close_logs()
                raise GameSessionError(
                    "服务端启动失败"
                    f"（退出码 {code}）。\n{self.read_log('server')}"
                )
            try:
                payload = json.loads(self.session_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                time.sleep(0.05)
                continue
            same_process = payload.get("app") == APP_NAME and payload.get("pid") == self._server.pid
            try:
                same_world = Path(str(payload.get("savePath"))).resolve() == self.world_path
            except OSError:
                same_world = False
            if same_process and same_world and payload.get("port") and payload.get("token"):
                return
            time.sleep(0.05)
        self._close_logs()
        raise GameSessionError(
            f"服务端在 {self.start_timeout:.0f} 秒内没有写出会话文件 {self.session_file}。\n"
            f"{self.read_log('server')}"
        )

    def _clear_stale_session(self) -> None:
        """Refuse to fight a live server; remove a session left by a crash."""
        if not self.session_file.exists():
            return
        try:
            payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict) and payload.get("app") != APP_NAME:
            raise GameSessionError(
                f"会话文件被另一个程序占用：{self.session_file}"
            )
        responding = self._server_responding(payload)
        if responding is True:
            raise GameSessionError(
                "已经有一个冒险世界服务端在运行。请先通过它启动的客户端或管理界面停止它。"
            )
        if responding is None:
            raise GameSessionError(
                "会话文件对应的服务端没有及时响应；为避免覆盖正在运行的世界，没有启动新的服务端。"
            )
        try:
            self.session_file.unlink(missing_ok=True)
        except OSError as error:
            raise GameSessionError(f"无法清理过期会话文件 {self.session_file}：{error}") from error

    @staticmethod
    def _server_responding(payload: object) -> bool | None:
        """Return True/False, or None when a live server may just be busy."""
        if not isinstance(payload, dict):
            return False
        port = payload.get("port")
        token = payload.get("token")
        if isinstance(port, bool) or not isinstance(port, int) or not isinstance(token, str):
            return False
        host = payload.get("host") if isinstance(payload.get("host"), str) else "127.0.0.1"
        if host in ("0.0.0.0", "::", "[::]"):
            host = "127.0.0.1"
        request = urllib.request.Request(
            f"http://{host}:{port}/api/state",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=0.5):
                # Any HTTP status returned by /api/state means a server is
                # listening there; an explicit 200 is not required.
                return True
        except urllib.error.HTTPError:
            return True
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError) or "timed out" in str(error.reason).lower():
                return None
            return False
        except TimeoutError:
            return None
        except OSError:
            return False

    # -------------------------------------------------------------- stop

    def stop(self) -> None:
        """Terminate the client, ask the server to save and exit, then wait."""
        client = self._client
        server = self._server
        if client is not None:
            if client.poll() is None:
                self._terminate_process(client, 2.0)
        if server is not None:
            if server.poll() is None:
                request_server_shutdown(self.session_file)
                try:
                    server.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self._terminate_process(server, 2.0)
            self._remove_owned_session(server.pid)
        self._client = None
        self._server = None
        self._close_logs()

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes], timeout: float) -> None:
        """Stop a child process, including a frozen PyInstaller process tree.

        One-file executables are a bootloader process that launches a second
        process of the same executable. Terminating only the Popen pid leaves
        the actual Qt window or server running, so packaged Windows builds use
        taskkill /T to include the bootloader's child.
        """
        if os.name == "nt" and getattr(sys, "frozen", False):
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            process.terminate()
        LocalGameSession._wait_or_kill(process, timeout)

    @staticmethod
    def _wait_or_kill(process: subprocess.Popen[bytes], timeout: float) -> None:
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass

    def _remove_owned_session(self, pid: int) -> None:
        try:
            payload = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if payload.get("app") == APP_NAME and payload.get("pid") == pid:
            try:
                self.session_file.unlink(missing_ok=True)
            except OSError:
                pass

    def _cleanup_after_failed_start(self) -> None:
        try:
            self.stop()
        finally:
            self._close_logs()

    def _close_logs(self) -> None:
        for handle_name in ("_server_log", "_client_log"):
            handle = getattr(self, handle_name, None)
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
                setattr(self, handle_name, None)
