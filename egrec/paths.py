"""Where things are: the bundled programs (FFmpeg, libmpv, egcore.dll), fonts, settings and the user's videos."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from pathlib import Path

APP_NAME = "Hindsight"
APP_ID = "Hindsight"
OLD_NAME = "EG Recorder"        # its name until 4 December 2026; migrate() moves what was kept under it, once
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def root() -> Path:
    """The program's folder: next to Hindsight.exe when packaged, the project folder when run from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bin_dir() -> Path:
    r = root()
    return r / "bin" if (r / "bin").is_dir() else r


def ffmpeg() -> str:
    p = bin_dir() / "ffmpeg.exe"
    return str(p) if p.exists() else "ffmpeg"


def ffprobe() -> str:
    p = bin_dir() / "ffprobe.exe"
    return str(p) if p.exists() else "ffprobe"


def fonts_dir() -> Path:
    for p in (root() / "fonts", root() / "assets" / "fonts"):
        if (p / "EGTessel-Regular.ttf").exists():
            return p
    return root() / "assets" / "fonts"


def assets() -> Path:
    return root() / "assets"


def _known_folder(guid: str) -> Path | None:
    """A Windows known folder (Videos, Pictures, …), wherever the user moved it."""
    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    import uuid
    u = uuid.UUID(guid)
    g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    out = ctypes.c_wchar_p()
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) == 0:
            p = Path(out.value)
            ctypes.windll.ole32.CoTaskMemFree(out)
            return p
    except (AttributeError, OSError):
        pass
    return None


def _videos() -> Path:
    return _known_folder("18989B1D-99B5-455B-841C-AB7C74E4DDFC") or Path.home() / "Videos"  # FOLDERID_Videos


def _roaming() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")


def _local() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def videos_dir() -> Path:
    return _videos() / APP_NAME


def data_dir() -> Path:
    """Settings and the clip index: %APPDATA%\\Hindsight."""
    d = _roaming() / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_dir() -> Path:
    """Thumbnails and the replay buffer's segments: %LOCALAPPDATA%\\Hindsight (not roamed, safe to clear)."""
    d = _local() / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def migrate() -> list[str]:
    """Once, at the first start under the new name: EG Recorder's settings, cache and Videos folder (with its clips)
    become Hindsight's, starred clips keep their stars, and starting with Windows stays as it was. A folder that
    already exists under the new name, or can't be moved, is left as it is. Returns what was moved."""
    moved = []
    for base in (_roaming(), _local(), _videos()):
        old, new = base / OLD_NAME, base / APP_NAME
        if old.is_dir() and not new.exists():
            try:
                old.rename(new)
                moved.append(str(new))
            except OSError:
                pass
    if str(_videos() / APP_NAME) in moved:
        # starred clips are kept by their whole path, and the folder setting may name the old folder
        import json
        was, now = os.path.normcase(str(_videos() / OLD_NAME)), os.path.normcase(str(_videos() / APP_NAME))
        stars = _roaming() / APP_NAME / "stars.json"
        try:
            old_stars = json.loads(stars.read_text(encoding="utf-8"))
            new_stars = [now + p[len(was):] if p.startswith(was + os.sep) else p for p in old_stars]
            if new_stars != old_stars:
                stars.write_text(json.dumps(sorted(new_stars)), encoding="utf-8")
        except (OSError, ValueError, TypeError):
            pass
        settings = _roaming() / APP_NAME / "settings.json"
        try:
            values = json.loads(settings.read_text(encoding="utf-8"))
            if os.path.normcase(str(values.get("folder") or "")) == was:
                values["folder"] = ""
                settings.write_text(json.dumps(values, indent=1), encoding="utf-8")
        except (OSError, ValueError, AttributeError):
            pass
    # starting with Windows: the value is named after the app, and Task Manager's on/off for it too
    try:
        import winreg
        for key in (RUN_KEY, APPROVED_KEY):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
                try:
                    value, kind = winreg.QueryValueEx(k, OLD_NAME)
                except FileNotFoundError:
                    continue
                if key == RUN_KEY and getattr(sys, "frozen", False):
                    value = f'"{sys.executable}" --startup'
                try:
                    winreg.QueryValueEx(k, APP_NAME)
                except FileNotFoundError:
                    winreg.SetValueEx(k, APP_NAME, 0, kind, value)
                winreg.DeleteValue(k, OLD_NAME)
                moved.append(key)
    except OSError:
        pass
    return moved


def save_text(path, text: str, keep: bool = False):
    """A small file written so that a crash or a power cut at any moment leaves the old one or the new one whole:
    beside it first, forced onto the disk, then put in its place by a rename (which the file system keeps in its
    journal). Without the forcing, a power cut can leave the renamed file empty. keep: the one before stays as
    <name>.bak, which load_json falls back on. Raises OSError."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path)) if sys.platform == "win32" else -1
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if attrs not in (-1, 0xFFFFFFFF) and attrs & 0x2:
            ctypes.windll.kernel32.SetFileAttributesW(str(tmp), 0x2)        # a hidden one (a clip's notes) stays so
        if keep and path.exists():
            os.replace(path, path.with_name(path.name + ".bak"))
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def load_json(path, default=None):
    """A file save_text wrote, read as JSON; its .bak (the one before) when it's missing or damaged; default when
    neither can be read."""
    path = Path(path)
    for p in (path, path.with_name(path.name + ".bak")):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return default


def no_window() -> int:
    """creationflags for helper processes: no console window pops up."""
    return 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
