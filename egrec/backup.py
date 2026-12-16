"""Settings in one file, to keep or to take to another PC: every setting (keys, sound filters, each game's settings…),
plus the collections and the starred clips. Restoring takes what fits this PC and leaves the rest: a folder that isn't
here keeps the one set now, and collections and stars are added to those there are."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .settings import DEFAULTS
from .i18n import tr

KIND = "hindsight-settings"
PATHS = ("folder", "buffer_folder")                 # only taken when that folder is on this PC
NOT_TAKEN = {"update_ready"}                        # this PC's own: an update downloaded here


def make(settings, library=None) -> dict:
    from .updates import VERSION
    data = {"kind": KIND, "format": 1, "version": VERSION, "made": time.strftime("%Y-%m-%d %H:%M"),
            "settings": {k: v for k, v in settings.values.items() if k in DEFAULTS and k not in NOT_TAKEN}}
    if library is not None:
        data["collections"] = [{"name": n, "files": list(f)} for n, f in library.colls.items()]
        data["stars"] = sorted(library.stars)
    pics = _pictures(settings)
    if pics:
        data["button_pictures"] = pics
    return data


def _pictures(settings) -> dict:
    """The controller buttons' pictures of your own (small PNGs), so a backup brings them back too."""
    import base64
    from .padview import pictures_dir
    out = {}
    for v in (settings["inputs_looks"] or {}).values():
        name = Path(str(v.get("picture", ""))).name if isinstance(v, dict) else ""
        f = pictures_dir() / name
        if name and f.is_file() and f.stat().st_size < 1024 * 1024:
            out[name] = base64.b64encode(f.read_bytes()).decode("ascii")
    return out


def _put_pictures(data: dict):
    import base64
    from .padview import pictures_dir
    pics = data.get("button_pictures")
    if not isinstance(pics, dict):
        return
    d = pictures_dir()
    for name, b64 in pics.items():
        name = Path(str(name)).name
        if not re.fullmatch(r"[A-Za-z0-9_]+-[0-9a-f]{10}\.png", name) or not isinstance(b64, str):
            continue                        # only names Hindsight gives its copies
        try:
            raw = base64.b64decode(b64, validate=True)
            if raw[:8] == b"\x89PNG\r\n\x1a\n" and not (d / name).exists():
                d.mkdir(parents=True, exist_ok=True)
                (d / name).write_bytes(raw)
        except (ValueError, OSError):
            pass


def save(path: str, settings, library=None) -> str:
    """"" when saved, else what went wrong."""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(make(settings, library), f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
        return ""
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return e.strerror or str(e)


def read(path: str) -> tuple[dict | None, str]:
    """The backup, or None and why not."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        return None, e.strerror or str(e)
    except ValueError:
        return None, tr("It isn't a settings file.")
    if not isinstance(data, dict) or data.get("kind") != KIND or not isinstance(data.get("settings"), dict):
        return None, tr("It isn't a Hindsight settings file.")
    return data, ""


def changes(settings, data: dict) -> dict:
    """The settings the backup would change, only those that fit (a known setting, the same kind of value)."""
    out = {}
    for k, v in data.get("settings", {}).items():
        if k not in DEFAULTS or k in NOT_TAKEN:
            continue
        d = DEFAULTS[k]
        if d is not None and not isinstance(v, type(d)) and not (isinstance(d, float) and isinstance(v, int)):
            continue                                # an int where a bool goes, a list for a str…: left as it is
        if isinstance(d, bool) != isinstance(v, bool):
            continue
        if k in PATHS and v and not os.path.isdir(str(v)):
            continue
        if settings[k] != v:
            out[k] = v
    return out


def restore(data: dict, settings, library=None, only: dict | None = None) -> dict:
    """Puts the backup in place; what was there before, for Undo ({"settings": {...}, "collections", "stars"})."""
    want = changes(settings, data) if only is None else only
    before = {"settings": {k: settings[k] for k in want}}
    if "inputs_looks" in want:
        _put_pictures(data)
    for k, v in want.items():
        settings.set(k, v)
    if library is not None:
        before["collections"] = {n: list(f) for n, f in library.colls.items()}
        before["stars"] = set(library.stars)
        for c in data.get("collections") or []:
            if not isinstance(c, dict) or not isinstance(c.get("name"), str):
                continue
            files = [f for f in c.get("files") or [] if isinstance(f, str)]
            name = c["name"].strip()[:60]
            if not name:
                continue
            if name not in library.colls:
                library.colls[name] = []
            have = library.colls[name]
            have.extend(f for f in files if f not in have)
        stars = {s for s in data.get("stars") or [] if isinstance(s, str)}
        if stars - library.stars:
            library.stars |= stars
            library.save_stars()
        library._save_collections()
    return before


def undo(before: dict, settings, library=None):
    for k, v in before.get("settings", {}).items():
        settings.set(k, v)
    if library is not None and "collections" in before:
        library.colls = {n: list(f) for n, f in before["collections"].items()}
        library.stars = set(before["stars"])
        library.save_stars()
        library._save_collections()
