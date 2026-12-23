# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir build for the manager, server and client modes."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
ENTRY = ROOT / "packaging" / "pyinstaller_entry.py"
ICON = ROOT / "packaging" / "windows" / "adventure.ico"
VERSION = ROOT / "packaging" / "windows" / "version-info.txt"
ASSETS = ROOT / "adventure" / "assets"

hiddenimports = [
    "adventure",
    "adventure.__main__",
    "adventure.entrypoint",
    "adventure.server",
    "adventure.client",
    "adventure.client_session",
    "adventure.remote_worker",
    "adventure.launcher",
    "adventure.ui",
    "adventure.sprites",
    "adventure.api",
    "adventure.accounts",
    "adventure.paths",
    "adventure.processes",
    "adventure.world_store",
    "adventure.world",
    "adventure.actors",
    "adventure.inventory",
    "adventure.entities",
    "adventure.creatures",
    "adventure.simulation",
    "adventure.terrain",
    "adventure.ecology",
    "adventure.native",
    "adventure.native._native",
    "adventure.native.life",
    "adventure.native.movement",
    "adventure.native.terrain",
]

a = Analysis(
    [str(ENTRY)],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ASSETS), "adventure/assets")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="YamAdventure",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON),
    version=str(VERSION),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="YamAdventure",
)
