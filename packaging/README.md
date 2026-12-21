# Packaging

The Python game has one source entry point per mode (`python -m adventure`,
`python -m adventure.server`, `python -m adventure.client`). A release build
uses PyInstaller's one-file mode to put all three modes into a single Windows
executable:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1
# optionally prepare the MSIX payload as well
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1 -Msix
```

Output:

```text
dist\YamAdventure.exe
dist\msix\                 (only with -Msix)
```

Inside the executable the manager launches the same file as:

```text
YamAdventure.exe server --save <world.json> --session-file <session.json>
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
clients are gone the manager stops the world. On Windows, one-file builds are a
bootloader plus an application child process; stopping a packaged client/server
uses `taskkill /T` so no orphaned GUI/server process remains. The PyInstaller
bootloader and server use the standard `%TEMP%` extraction unless it is
overridden by the environment. If a restricted launcher reports “Could not
create temporary directory”, set `TEMP` and `TMP` to a writable directory.

## MSIX

See [`msix/README.md`](msix/README.md) for the provided `AppxManifest.xml`,
assets, and MSIX Packaging Tool steps. The portable `YamAdventure.exe` is not
code-signed; sign it (and the MSIX) before distributing a release.
