"""Render the modern Adventure UI offscreen to documentation screenshots."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtWidgets import QApplication  # noqa: E402

from adventure.api import GameApiServer  # noqa: E402
from adventure.client import RemoteWorld  # noqa: E402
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
    parser.add_argument("--seed", default="river-origin-126")
    args = parser.parse_args()

    os.chdir(ROOT)
    out_dir = (
        args.out_dir
        if args.out_dir.is_absolute()
        else (ROOT / args.out_dir).resolve()
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Adventure Worldgen")
    apply_dark_theme(app)

    # Render through the same server/client path as the desktop client, using a
    # temporary world so screenshots never touch a live save.
    with tempfile.TemporaryDirectory() as temp:
        demo_root = Path(temp)
        save_path = demo_root / "saves" / "worlds" / "demo" / "world.msgpack"
        session_file = demo_root / "saves" / "session.json"
        world = World.create(args.seed, save_path, name="北境营地")
        server = GameApiServer(world, session_file)
        server.start()
        remote = RemoteWorld(session_file)
        window = None
        try:
            remote.join_as_human()
            remote.refresh_view(33, 20)
            # Show a concise save path in the screenshot instead of the temp directory.
            os.chdir(demo_root)
            window = MainWindow(remote)
            window.resize(1000, 720)
            window.show()
            app.processEvents()

            clean_path = out_dir / "adventure-worldgen.png"
            chunks_path = out_dir / "adventure-worldgen-chunks.png"
            ai_path = out_dir / "adventure-worldgen-ai.png"

            window.chunk_button.setChecked(False)
            app.processEvents()
            if not _save(window, clean_path):
                return 1

            window.chunk_button.setChecked(True)
            app.processEvents()
            if not _save(window, chunks_path):
                return 1

            window.chunk_button.setChecked(False)
            joined = world.add_actor("ai", "DeepSeek")
            world.apply_command(joined.actor.actor_id, {
                "action": "say",
                "text": "我来了，一起走吧。",
                "duration": 60,
            })
            window._poll_world()
            app.processEvents()
            if not _save(window, ai_path):
                return 1
        finally:
            if window is not None:
                window.close()
                app.processEvents()
            remote.release_controller()
            server.stop()
            os.chdir(ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
