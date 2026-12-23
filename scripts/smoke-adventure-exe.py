#!/usr/bin/env python3
"""Smoke-test the packaged server: start it, call binary API v5, shut it down."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adventure.api import API_VERSION  # noqa: E402
from adventure.tests._wire_http import WireHttpClient  # noqa: E402
from adventure.world import World  # noqa: E402


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--exe",
        type=Path,
        default=ROOT / "dist" / "YamAdventure.exe",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    exe = args.exe.resolve()
    if not exe.is_file():
        print(f"missing packaged executable: {exe}", file=sys.stderr)
        return 2

    stamp = time.strftime("%Y%m%d-%H%M%S")
    data = ROOT / ".cache" / f"exe-smoke-{stamp}-{os.getpid()}"
    data.mkdir(parents=True, exist_ok=True)
    save = data / "world.msgpack"
    session_file = data / "session.json"
    server_log = data / "server.log"
    World.create("p9-smoke", save, name="P9 Smoke")

    environment = os.environ.copy()
    environment["YAM_ADVENTURE_STDIO_LOG"] = str(server_log)
    environment["YAM_NATIVE_DIAGNOSTICS"] = "1"
    process = subprocess.Popen(
        [str(exe), "server", "--save", str(save), "--session-file", str(session_file)],
        cwd=str(ROOT),
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"started {exe} pid={process.pid} smoke_dir={data}", flush=True)
    try:
        deadline = time.monotonic() + args.timeout
        while (
            time.monotonic() < deadline
            and not session_file.exists()
            and process.poll() is None
        ):
            time.sleep(0.25)
        if not session_file.exists():
            print(
                f"session was not created; server exit={process.poll()}",
                file=sys.stderr,
            )
            if server_log.exists():
                print(server_log.read_text(encoding="utf-8", errors="replace"))
            return 1

        session = json.loads(session_file.read_text(encoding="utf-8"))
        print(
            f"session apiVersion={session.get('apiVersion')} "
            f"worldId={session.get('worldId')}",
            flush=True,
        )
        client = WireHttpClient(f"http://127.0.0.1:{session['port']}")
        status, world = client.request(
            "GET", "/api/world", token=session["token"], timeout=args.timeout
        )
        print(
            f"GET /api/world {status} ok={world.get('ok')} actors={len(world.get('world', {}).get('actors', []))}",
            flush=True,
        )
        status, ecology = client.request(
            "GET", "/api/world/ecology", token=session["token"], timeout=args.timeout
        )
        print(
            f"GET /api/world/ecology {status} ok={ecology.get('ok')} "
            f"version={ecology.get('ecology', {}).get('version')}",
            flush=True,
        )
        status, registered = client.request(
            "POST",
            "/api/accounts/register",
            {
                "joinCode": session["joinCode"],
                "name": "SmokeAccount",
                "password": "smoke-pass-1234",
                "kind": "human",
            },
            timeout=args.timeout,
        )
        print(
            f"POST /api/accounts/register {status} ok={registered.get('ok')} "
            f"apiVersion={registered.get('apiVersion')}",
            flush=True,
        )
        status, logged_out = client.request(
            "POST",
            "/api/accounts/logout",
            {},
            token=registered.get("token"),
            timeout=args.timeout,
        )
        print(
            f"POST /api/accounts/logout {status} loggedOut={logged_out.get('loggedOut')}",
            flush=True,
        )
        status, logged_in = client.request(
            "POST",
            "/api/accounts/login",
            {"name": "SmokeAccount", "password": "smoke-pass-1234"},
            timeout=args.timeout,
        )
        print(
            f"POST /api/accounts/login {status} ok={logged_in.get('ok')} "
            f"actor={logged_in.get('actor', {}).get('name')}",
            flush=True,
        )
        status, result = client.request(
            "POST", "/api/shutdown", {}, token=session["token"], timeout=args.timeout
        )
        print(f"POST /api/shutdown {status} ok={result.get('ok')}", flush=True)
        assert session.get("apiVersion") == API_VERSION
        assert world.get("ok") and ecology.get("ok") and result.get("ok")
        assert registered.get("ok") and registered.get("apiVersion") == API_VERSION
        assert logged_out.get("loggedOut") and logged_in.get("ok")
        assert logged_in.get("actor", {}).get("actorId") == registered.get("actor", {}).get("actorId")
        exit_code = process.wait(timeout=args.timeout)
        print(f"server_exited=True exit={exit_code}", flush=True)
        if exit_code != 0:
            return 1
        log_text = server_log.read_text(encoding="utf-8", errors="replace")
        native_line = next(
            (
                line
                for line in log_text.splitlines()
                if line.startswith("native acceleration:")
            ),
            "",
        )
        print(f"frozen native diagnostic: {native_line}", flush=True)
        assert "mode=native" in native_line and "available=True" in native_line, (
            "frozen server did not report a loaded native extension: "
            + repr(native_line)
        )
        return 0
    except subprocess.TimeoutExpired:
        print("server did not exit after shutdown", file=sys.stderr)
        return 1
    finally:
        if process.poll() is None:
            _stop(process)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
