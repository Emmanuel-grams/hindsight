"""Puts the chosen icon in assets/hindsight.ico, where the app (look.app_icon), build.ps1 and the installer take it from.

The icons are drawn by tools/draw_concepts.py into brand/icons; Screen was chosen on 4 December 2026 (brand/README.md).
Run: .venv/Scripts/python.exe tools/make_icon.py"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHOSEN = ROOT / "brand" / "icons" / "02-screen" / "icon.ico"   # on the family's dark tile, 16 to 256 px


def main():
    if not CHOSEN.exists():
        sys.exit(f"{CHOSEN} is missing: run tools/draw_concepts.py")
    out = ROOT / "assets" / "hindsight.ico"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.read_bytes() == CHOSEN.read_bytes():
        print(f"{out}  (already the chosen icon)")
        return
    shutil.copyfile(CHOSEN, out)
    print(f"{out}  (from {CHOSEN.relative_to(ROOT)})")


if __name__ == "__main__":
    main()
