"""Generate the Windows icon and MSIX image assets from the game logo."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PIL import Image  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from adventure.ui import _paint_logo  # noqa: E402


def _logo_image(size: int = 1024) -> Image.Image:
    app = QApplication.instance() or QApplication([])  # noqa: F841 - keep Qt alive
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _paint_logo(painter, float(size))
    painter.end()
    with tempfile.TemporaryDirectory() as temp_dir:
        png_path = Path(temp_dir) / "logo.png"
        if not pixmap.save(str(png_path), "PNG"):
            raise RuntimeError("Could not render the application logo.")
        return Image.open(png_path).convert("RGBA").copy()


def _save_resized(image: Image.Image, size: tuple[int, int], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.resize(size, Image.Resampling.LANCZOS).save(path)


def _save_dark_canvas(
    logo: Image.Image,
    canvas_size: tuple[int, int],
    logo_size: int,
    path: Path,
) -> None:
    canvas = Image.new("RGBA", canvas_size, "#0b120e")
    resized = logo.resize((logo_size, logo_size), Image.Resampling.LANCZOS)
    left = (canvas_size[0] - logo_size) // 2
    top = (canvas_size[1] - logo_size) // 2
    canvas.alpha_composite(resized, (left, top))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path)


def main() -> int:
    logo = _logo_image()
    windows = ROOT / "packaging" / "windows"
    assets = ROOT / "packaging" / "msix" / "Assets"
    windows.mkdir(parents=True, exist_ok=True)
    assets.mkdir(parents=True, exist_ok=True)

    logo.save(
        windows / "adventure.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    logo.save(windows / "adventure.png")
    _save_resized(logo, (44, 44), assets / "Square44x44Logo.png")
    _save_resized(logo, (150, 150), assets / "Square150x150Logo.png")
    _save_resized(logo, (310, 310), assets / "Square310x310Logo.png")
    _save_resized(logo, (50, 50), assets / "StoreLogo.png")
    _save_dark_canvas(logo, (310, 150), 112, assets / "Wide310x150Logo.png")
    _save_dark_canvas(logo, (620, 300), 180, assets / "SplashScreen.png")
    print(f"Wrote Windows and MSIX assets under {ROOT / 'packaging'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
