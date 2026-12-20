"""Generate packaging/pddbot.ico from assets/@assets/icon.png (pure Qt)."""
from __future__ import annotations
import sys
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "assets" / "@assets" / "icon.png"
OUT = ROOT / "packaging" / "pddbot.ico"

def main() -> int:
    img = QImage(str(SRC))
    if img.isNull():
        print(f"cannot load {SRC}")
        return 1
    print("source:", img.width(), "x", img.height(), "formats: ico write?", QImageWriter_keys())
    img = img.scaled(256, 256, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    ok = img.save(str(OUT), "ICO")
    print("save ico:", ok, OUT, OUT.stat().st_size if OUT.exists() else 0)
    return 0 if ok else 2

def QImageWriter_keys():
    from PySide6.QtGui import QImageWriter
    return QImageWriter.supportedImageFormats()

if __name__ == "__main__":
    sys.exit(main())
