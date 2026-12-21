"""Render the modern Adventure UI offscreen to documentation screenshots."""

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


def _save(window: MainWindow, path: Path) -> bool:
    if not window.grab().save(str(path)):
        print(f"Could not save screenshot to {path}", file=sys.stderr)
        return False
    print(f"saved {path}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / "docs" / "screenshots",
        help="directory for the generated documentation screenshots",
    )
    parser.add_argument("--seed", default="tongtu")
    args = parser.parse_args()

    os.chdir(ROOT)
    save_dir = ROOT / "saves"
    save_dir.mkdir(exist_ok=True)
    # Use a dedicated demo save so documentation screenshots never touch the
    # player's real save or interfere with a running game.
    save_path = save_dir / "adventure-demo.json"
    save_path.unlink(missing_ok=True)
    Path(str(save_path) + ".tmp").unlink(missing_ok=True)

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)
    world = World.create(args.seed, save_path)
    try:
        window = MainWindow(world, persist_on_close=False)
        window.resize(1000, 720)
        window.show()
        app.processEvents()
        args.out_dir.mkdir(parents=True, exist_ok=True)

        clean_path = args.out_dir / "adventure-worldgen.png"
        chunks_path = args.out_dir / "adventure-worldgen-chunks.png"
        ai_path = args.out_dir / "adventure-worldgen-ai.png"

        window.chunk_button.setChecked(False)
        app.processEvents()
        if not _save(window, clean_path):
            return 1

        window.chunk_button.setChecked(True)
        app.processEvents()
        if not _save(window, chunks_path):
            return 1

        window.chunk_button.setChecked(False)
        world.join_companion("DeepSeek")
        world.set_companion_speech("我来了，一起走吧。", duration=60)
        window._poll_world()
        app.processEvents()
        if not _save(window, ai_path):
            return 1

        window.close()
        app.processEvents()
    finally:
        save_path.unlink(missing_ok=True)
        Path(str(save_path) + ".tmp").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
