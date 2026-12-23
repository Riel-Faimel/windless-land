# Packaging

The Python game has one source entry point per mode (`python -m adventure`,
`python -m adventure.server`, `python -m adventure.client`). A release build
uses PyInstaller's onedir mode to put all three modes into one Windows folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1
# optionally prepare the MSIX payload as well
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1 -Msix
```

Output:

```text
dist\YamAdventure.exe
dist\_internal\             (runtime files; keep next to the exe)
dist\msix\                 (only with -Msix)
```

The build keeps the established `dist\YamAdventure.exe` launch path but uses a
onedir bundle (the executable is a small launcher and `_internal\` holds the
Python runtime and Qt libraries). **Copy or install the exe and `_internal\`
together; do not copy the exe alone.** Unlike a one-file build, onedir does
not extract a `_MEI…` temporary directory at startup.

Inside the packaged build, the manager launches the same file as:

```text
YamAdventure.exe server --save <world.msgpack> --session-file <session.json>
YamAdventure.exe client --session <session.json> [--name Alice]
```

`LocalGameSession` detects a frozen build with `sys.frozen` and switches from
`python -m ...` to those subcommands. The manager opens the first client and
can open additional local client windows with “添加玩家”. Each client claims an
idle human actor, or creates one when none is free. The packaged
client/server/log files are passed explicitly, so no writable files are
required next to the executable.

## Build requirements

- Python 3.13 with PySide6 (the same runtime as source development).
- pybind11 and MinGW-w64 g++ 15.1 (C++20) for `adventure.native._native`. Build it
  in place first: `powershell -ExecutionPolicy Bypass -File .\scripts\build-native.ps1 -Inplace`.
  Details and the wheel command are in
  [`adventure/ecology/NATIVE_ACCELERATION.md`](../adventure/ecology/NATIVE_ACCELERATION.md).
- PyInstaller, e.g. `python -m pip install pyinstaller`.
- Pillow only when regenerating icons/assets with
  `scripts\adventure-packaging-assets.py` (`-RegenerateAssets`).

The generated icon and MSIX assets are committed, so a normal build does not
need Pillow.

## Data locations

Source checkouts continue to use the repository `saves/` directory. Frozen
builds use:

- Windows: `<Documents>\YamAdventure\saves\`
- Linux: `~/.local/share/yam-adventure/saves/` (or `$XDG_DATA_HOME`)
- macOS: `~/Library/Application Support/YamAdventure/saves/`

Override the data root with `YAM_ADVENTURE_DATA_DIR`, or only the discovery file
with `YAM_ADVENTURE_SESSION_FILE`. The DSH actor plugin searches the source
checkout's `saves/session.json` and the Windows `Documents\YamAdventure\saves`
fallback; set `YAM_ADVENTURE_DATA_DIR` or `YAM_ADVENTURE_SESSION_FILE` in the DSH
process for a custom location.

The manager still controls the lifecycle. Closing a client releases that
client's controller but leaves the server and other clients running; when all
clients are gone the manager stops the world. On Windows, packaged builds are
a bootloader plus an application child process; stopping a packaged
client/server uses `taskkill /T` so no orphaned GUI/server process remains. The
onedir bundle uses `dist\_internal\` next to the exe and does not require a
temporary extraction directory. The executable is not code-signed; local
Windows launches of an unsigned build do not require a `.pfx`. Sign the exe
(and the MSIX) before distributing a release.

For a reproducible packaged-server check after building:

```powershell
python scripts\smoke-adventure-exe.py
```

The exe build refuses to package without an importable native extension. The
smoke starts the frozen server with `YAM_NATIVE_DIAGNOSTICS=1`, checks
`native acceleration: mode=native available=True` in its log, exercises the
binary API v5 world/ecology routes and shuts it down. No onefile output is
produced.

The smoke script creates a temporary world under `.cache\`, starts the frozen
server, verifies `GET /api/world`, `GET /api/world/ecology` and binary API v5
shutdown, and waits for a clean exit.

## MSIX

See [`msix/README.md`](msix/README.md) for the provided `AppxManifest.xml`,
assets, and MSIX Packaging Tool steps. The onedir `YamAdventure.exe` and
`_internal\` are not code-signed; sign them (and the MSIX) before distributing
a release.
