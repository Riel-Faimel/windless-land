"""Render the adventure worldgen window offscreen to a PNG for documentation."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtWidgets import QApplication  # noqa: E402

from adventure.ui import MainWindow, apply_dark_theme  # noqa: E402
from adventure.world import World  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots" / "adventure-worldgen.png")
    parser.add_argument("--seed", default="tongtu")
    args = parser.parse_args()

    os.chdir(ROOT)
    save_dir = ROOT / "saves"
    save_dir.mkdir(exist_ok=True)
    save_path = save_dir / "adventure.json"
    created_save = not save_path.exists()
    if not created_save:
        save_path = save_dir / f"adventure-screenshot-{os.getpid()}.json"

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)
    world = World.create(args.seed, save_path)
    try:
        window = MainWindow(world)
        window.resize(1000, 720)
        window.show()
        app.processEvents()
        window.chunk_action.setChecked(True)
        app.processEvents()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        if not window.grab().save(str(args.out)):
            print(f"Could not save screenshot to {args.out}", file=sys.stderr)
            return 1
        print(f"saved {args.out}")
        window.close()
        app.processEvents()
    finally:
        save_path.unlink(missing_ok=True)
        Path(str(save_path) + ".tmp").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
