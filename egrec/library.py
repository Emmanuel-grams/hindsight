"""The clips, recordings, screenshots and microphone takes in the output folder: found, measured and given pictures in
the background; watched for changes."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal, Qt
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor

from . import paths
from .i18n import tr

VIDEO = {".mp4", ".mkv", ".mov", ".webm", ".gif"}
PICTURE = {".png", ".jpg", ".jpeg"}
SOUND = {".wav", ".flac", ".mp3", ".m4a", ".mka"}
FOLDERS = {"Clips": "clip", "Recordings": "recording", "Screenshots": "screenshot", "Microphone": "audio", "Exports": "export"}


@dataclass
class Item:
    path: str
    kind: str               # clip, recording, screenshot, audio, export
    created: float
    size: int
    duration: float = 0.0
    width: int = 0
    height: int = 0
    starred: bool = False
    markers: list = field(default_factory=list)
    tracks: list = field(default_factory=list)
    programs: list = field(default_factory=list)     # for each track, the programs in it ({"exe", "path"})
    thumb: str = ""
    fps: float = 0.0
    hdr: bool = False           # HDR (PQ or HLG): exports encoded again are made SDR
    cover: float | None = None  # the moment its card shows, when one was chosen in the editor
    audio: int = 0              # sound streams in the file (tracks names only two or more)
    captions: dict = field(default_factory=dict)     # made in the editor: {"lines": [[start, end, words]], "lang", "track"}
    game: str = ""              # the game (or program) it was made in: "Counter-Strike 2" ("" not known)
    game_exe: str = ""          # its program file: "cs2.exe"

    @property
    def game_key(self) -> str:
        """Clips of one game go together under this (its program file, else its name)."""
        return (self.game_exe or self.game).lower()

    @property
    def title(self) -> str:
        return Path(self.path).stem

    @property
    def ext(self) -> str:
        return Path(self.path).suffix.lower()

    def when_text(self) -> str:
        d = time.time() - self.created
        if d < 60:
            return tr("Just now")
        if d < 3600:
            return tr("{number} min ago", number=int(d // 60))
        lt, now = time.localtime(self.created), time.localtime()
        if lt.tm_yday == now.tm_yday and lt.tm_year == now.tm_year:
            return time.strftime(tr("Today %H:%M"), lt)
        if d < 2 * 86400 and (now.tm_yday - lt.tm_yday) % 365 == 1:
            return time.strftime(tr("Yesterday %H:%M"), lt)
        return time.strftime(tr("%d %b %Y"), lt).lstrip("0")

    def length_text(self) -> str:
        if self.kind == "screenshot":
            return f"{self.width} × {self.height}" if self.width else "Picture"
        s = int(round(self.duration))
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"

    def icon(self) -> QIcon:
        pm = QPixmap(self.thumb) if self.thumb and os.path.exists(self.thumb) else QPixmap()
        if pm.isNull():
            pm = QPixmap(160, 90)
            pm.fill(QColor("#242428"))
        else:
            pm = pm.scaled(192, 108, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        out = QPixmap(192, 108)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRoundedRect(0, 0, 192, 108, 10, 10)
        p.setClipPath(path)
        p.drawPixmap((192 - pm.width()) // 2, (108 - pm.height()) // 2, pm)
        p.end()
        return QIcon(out)


def probe(path: str) -> dict:
    """Duration and picture size by ffprobe."""
    try:
        r = subprocess.run([paths.ffprobe(), "-v", "error", "-show_entries",
                            "format=duration:stream=width,height,codec_type,color_transfer,avg_frame_rate,r_frame_rate"
                            ":stream_tags=title,name,handler_name", "-of", "json", path],
                           capture_output=True, timeout=20, creationflags=paths.no_window())
        d = json.loads(r.stdout or b"{}")
        out = {"duration": float(d.get("format", {}).get("duration") or 0), "tracks": []}
        for s in d.get("streams", []):
            if s.get("codec_type") == "video" and s.get("width") and "width" not in out:
                out["width"], out["height"] = s["width"], s["height"]
                out["hdr"] = s.get("color_transfer") in ("smpte2084", "arib-std-b67")
                for key in ("avg_frame_rate", "r_frame_rate"):
                    num, _, den = str(s.get(key) or "0/1").partition("/")
                    try:
                        fps = float(num) / float(den or 1)
                    except (ValueError, ZeroDivisionError):
                        fps = 0.0
                    if 0 < fps < 1000:
                        out["fps"] = float(round(fps)) if abs(fps - round(fps)) < 0.05 else fps
                        break
            elif s.get("codec_type") == "audio":
                tags = s.get("tags") or {}
                name = tags.get("title") or tags.get("name") or tags.get("handler_name") or ""
                if name in ("SoundHandler", "Sound Media Handler", ""):
                    name = f"Track {len(out['tracks']) + 1}"
                out["tracks"].append(name)
        out["audio"] = len(out["tracks"])
        if len(out["tracks"]) < 2:
            out["tracks"] = []
        return out
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


_probed_lock = threading.Lock()
_probed: dict | None = None             # normcased path -> [size, time, what probe() found]
_probed_new = False


def _probed_file() -> Path:
    return paths.cache_dir() / "probed.json"


def probe_kept(path: str, st) -> dict:
    """probe(), kept for a file until it changes (its size or time). Each start measured every clip again with
    ffprobe, 0.1-0.2 s each, before the clips could be listed."""
    global _probed, _probed_new
    key = os.path.normcase(os.path.abspath(path))
    with _probed_lock:
        if _probed is None:
            try:
                got = json.loads(_probed_file().read_text(encoding="utf-8"))
                _probed = got.get("files", {}) if isinstance(got, dict) and got.get("v") == 1 else {}
            except (OSError, ValueError):
                _probed = {}
        hit = _probed.get(key)
    if isinstance(hit, list) and len(hit) == 3 and hit[0] == st.st_size and hit[1] == st.st_mtime \
            and isinstance(hit[2], dict):
        info = dict(hit[2])
        info["tracks"] = list(info.get("tracks") or [])
        return info
    info = probe(path)
    if info.get("duration"):                # (not one that couldn't be read: perhaps not yet)
        with _probed_lock:
            _probed[key] = [st.st_size, st.st_mtime, info]
            _probed_new = True
    return info


def keep_probed(only: set | None = None):
    """Writes what probe_kept() knows, if it learned anything; only: the files to keep (all a scan found)."""
    global _probed_new
    with _probed_lock:
        if _probed is None:
            return
        if only is not None:
            gone = [k for k in _probed if k not in only]
            for k in gone:
                del _probed[k]
            _probed_new = _probed_new or bool(gone)
        if not _probed_new:
            return
        f = _probed_file()
        tmp = f.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps({"v": 1, "files": _probed}), encoding="utf-8")
            os.replace(tmp, f)
            _probed_new = False
        except OSError:
            pass


NOTES = (".json", ".inputs")         # beside a file: its sidecar, and the controller's command history (padlog)


def notes_of(path: str) -> list[str]:
    """The note files beside this one."""
    return [path + ext for ext in NOTES if os.path.exists(path + ext)]


def move_notes(old: str, new: str):
    """A file's notes follow it to its new name."""
    for ext in NOTES:
        if os.path.exists(old + ext):
            try:
                os.replace(old + ext, new + ext)
            except OSError:
                pass


def read_meta(path: str) -> dict:
    """A file's sidecar (path.json): its tracks, markers, programs, and what the editor keeps for it."""
    try:
        meta = json.loads(Path(path + ".json").read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def write_meta(path: str, **values) -> bool:
    """Changes some of a file's sidecar, keeping the rest (None takes a value out)."""
    meta = read_meta(path)
    for k, v in values.items():
        if v is None:
            meta.pop(k, None)
        else:
            meta[k] = v
    tmp = path + ".json.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1)
        os.replace(tmp, path + ".json")
        return True
    except OSError:
        return False


def make_thumb(path: str, kind: str, duration: float, cover: float | None = None) -> str:
    key = hashlib.sha1(f"{path}|{os.path.getmtime(path)}|{cover}".encode("utf-8")).hexdigest()[:20]
    d = paths.cache_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{key}.jpg"
    if out.exists():
        return str(out)
    if kind == "audio":
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", path, "-filter_complex",
                "aformat=channel_layouts=mono,showwavespic=s=384x216:colors=0xff7a3d:scale=sqrt", "-frames:v", "1", str(out)]
    elif kind == "screenshot":
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", path, "-vf", "scale=384:-2",
                "-frames:v", "1", str(out)]
    else:
        at = min(max(0.0, duration * 0.4), max(0.0, duration - 0.2)) if duration else 0
        if cover is not None:
            at = max(0.0, min(float(cover), max(0.0, duration - 0.05) if duration else float(cover)))
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{at:.2f}", "-i", path,
                "-vf", "scale=384:-2", "-frames:v", "1", "-q:v", "4", str(out)]
    try:
        subprocess.run(args, capture_output=True, timeout=30, creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return str(out) if out.exists() else ""


def build_item(path: str, kind: str = "clip", st=None) -> Item:
    """What is known about one file: its sidecar (tracks, markers), its length and picture size."""
    st = st or os.stat(path)
    ext = os.path.splitext(path)[1].lower()
    item = Item(path, "screenshot" if ext in PICTURE else "audio" if ext in SOUND else kind, st.st_mtime, st.st_size)
    meta_p = path + ".json"
    if os.path.exists(meta_p):
        try:
            meta = json.loads(Path(meta_p).read_text(encoding="utf-8"))
            item.markers = meta.get("markers", [])
            item.tracks = meta.get("tracks", [])
            item.programs = meta.get("programs", [])
            item.created = meta.get("created", item.created)
            c = meta.get("cover")
            item.cover = float(c) if isinstance(c, (int, float)) else None
            item.captions = meta.get("captions") if isinstance(meta.get("captions"), dict) else {}
            # the game: said by Hindsight since 1.1; before, a clip had the window's title and the program in front
            item.game_exe = str(meta.get("game_exe") or meta.get("exe") or "")
            item.game = str(meta.get("game") or (meta.get("title") if item.game_exe else "") or "")
            if item.game_exe and not item.game:
                item.game = Path(item.game_exe).stem
        except (OSError, ValueError):
            pass
    info = probe_kept(path, st) if ext in VIDEO | SOUND else {}
    if ext in PICTURE:
        from PySide6.QtGui import QImageReader
        sz = QImageReader(path).size()
        info = {"width": sz.width(), "height": sz.height()}
    item.duration = info.get("duration", 0.0)
    item.width, item.height = info.get("width", 0), info.get("height", 0)
    item.fps, item.hdr = info.get("fps", 0.0), bool(info.get("hdr", False))
    item.audio = int(info.get("audio", len(item.tracks)) or len(item.tracks))
    if not item.tracks and ext in VIDEO:
        item.tracks = info.get("tracks", [])
    return item


class Library(QObject):
    changed = Signal()
    _found = Signal(object)
    _made = Signal(str, object)         # a file Hindsight just wrote, measured: path, ((size, mtime), Item)

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.items: dict[str, Item] = {}
        self._known: dict[str, tuple] = {}
        self._watch = QFileSystemWatcher(self)
        self._watch.directoryChanged.connect(lambda _: self._soon.start())
        self._soon = QTimer(self, singleShot=True, interval=700, timeout=self.scan)
        self._found.connect(self._apply)
        self._made.connect(self._put)
        self._scanning = False
        self._again = False
        self._fresh: dict[str, tuple] = {}      # files add() put in that a scan hasn't found yet
        # a scan leaves out a video changed in the last moments (it may still be being written); it looks again then
        self._recheck = QTimer(self, singleShot=True, interval=1600, timeout=self.scan)
        self.stars = self._load_stars()
        self.colls: dict[str, list[str]] = self._load_collections()     # name -> files (normcase), in order
        settings.changed.connect(lambda k: k == "folder" and self.scan())
        QTimer.singleShot(0, self.scan)

    def _stars_path(self) -> Path:
        return paths.data_dir() / "stars.json"

    def _load_stars(self) -> set[str]:
        try:
            return set(json.loads(self._stars_path().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    def set_star(self, path: str, on: bool):
        (self.stars.add if on else self.stars.discard)(os.path.normcase(path))
        try:
            self._stars_path().write_text(json.dumps(sorted(self.stars)), encoding="utf-8")
        except OSError:
            pass
        if path in self.items:
            self.items[path].starred = on
        self.changed.emit()

    def save_stars(self):
        """The stars as they are now (several changed at once: a backup restored), kept and shown."""
        try:
            self._stars_path().write_text(json.dumps(sorted(self.stars)), encoding="utf-8")
        except OSError:
            pass
        for p, it in self.items.items():
            it.starred = os.path.normcase(p) in self.stars
        self.changed.emit()

    # ---------------------------------------------------------------- collections
    def _colls_path(self) -> Path:
        return paths.data_dir() / "collections.json"

    def _load_collections(self) -> dict[str, list[str]]:
        try:
            data = json.loads(self._colls_path().read_text(encoding="utf-8"))
            return {str(c["name"]): [str(x) for x in c.get("files", [])] for c in data.get("collections", [])
                    if isinstance(c, dict) and str(c.get("name", "")).strip()}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def _save_collections(self):
        data = {"collections": [{"name": n, "files": f} for n, f in self.colls.items()]}
        tmp = self._colls_path().with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self._colls_path())
        except OSError:
            pass
        self.changed.emit()

    def collections(self) -> list[str]:
        return list(self.colls)

    def collection(self, name: str) -> set[str]:
        """The files in a collection (normcase)."""
        return set(self.colls.get(name, []))

    def collections_of(self, path: str) -> list[str]:
        key = os.path.normcase(os.path.normpath(path))
        return [n for n, f in self.colls.items() if key in f]

    def new_collection(self, name: str, paths_in: list[str] | None = None) -> str:
        """A collection (its name made unique: "Best of 2"); its name."""
        base = " ".join(name.split())[:60] or tr("New collection")
        name, n = base, 2
        while name.lower() in (x.lower() for x in self.colls):
            name, n = f"{base} {n}", n + 1
        self.colls[name] = []
        self.add_to(name, paths_in or [], save=False)
        self._save_collections()
        return name

    def rename_collection(self, old: str, new: str) -> bool:
        new = " ".join(new.split())[:60]
        if old not in self.colls or not new or (new.lower() != old.lower() and
                                                new.lower() in (x.lower() for x in self.colls)):
            return False
        self.colls = {(new if k == old else k): v for k, v in self.colls.items()}
        self._save_collections()
        return True

    def delete_collection(self, name: str) -> tuple[list[str], int]:
        """Gone (the clips in it stay where they are); what it held and where it was, for Undo."""
        at = list(self.colls).index(name) if name in self.colls else -1
        files = self.colls.pop(name, [])
        self._save_collections()
        return files, at

    def restore_collection(self, name: str, files: list[str], at: int = -1) -> str:
        """A deleted collection back where it was (a name taken since gets a number)."""
        base, n = name, 2
        while name.lower() in (x.lower() for x in self.colls):
            name, n = f"{base} {n}", n + 1
        order = list(self.colls.items())
        order.insert(at if 0 <= at <= len(order) else len(order), (name, list(files)))
        self.colls = dict(order)
        self._save_collections()
        return name

    def add_to(self, name: str, paths_in: list[str], save: bool = True) -> int:
        """How many were put in (those in it already aren't counted)."""
        if name not in self.colls:
            return 0
        have = self.colls[name]
        n = 0
        for p in paths_in:
            key = os.path.normcase(os.path.normpath(p))
            if key not in have:
                have.append(key)
                n += 1
        if save:
            self._save_collections()
        return n

    def remove_from(self, name: str, paths_in: list[str]):
        keys = {os.path.normcase(os.path.normpath(p)) for p in paths_in}
        if name in self.colls:
            self.colls[name] = [k for k in self.colls[name] if k not in keys]
            self._save_collections()

    def moved(self, old: str, new: str):
        """A file renamed: it stays in its collections."""
        a, b = os.path.normcase(os.path.normpath(old)), os.path.normcase(os.path.normpath(new))
        hit = False
        for files in self.colls.values():
            if a in files:
                files[files.index(a)] = b
                hit = True
        if hit:
            self._save_collections()

    def folders(self) -> list[Path]:
        root = self.s.output_folder()
        out = []
        for name in FOLDERS:
            p = root / name
            p.mkdir(parents=True, exist_ok=True)
            out.append(p)
        return out

    def scan(self):
        if self._scanning:
            self._again = True
            return
        self._scanning = True
        dirs = self.folders()
        old = set(self._watch.directories())
        new = {str(d) for d in dirs}
        if old - new:
            self._watch.removePaths(list(old - new))
        if new - old:
            self._watch.addPaths(list(new - old))
        known = dict(self._known)
        stars = set(self.stars)

        here = {os.path.normcase(os.path.abspath(p)) for p in self._fresh}     # put in by add() meanwhile

        def work():
            found = {}
            young = False
            for d in dirs:
                kind = FOLDERS.get(d.name, "clip")
                try:
                    entries = list(os.scandir(d))
                except OSError:
                    continue
                for e in entries:
                    ext = os.path.splitext(e.name)[1].lower()
                    if not e.is_file() or ext not in VIDEO | PICTURE | SOUND:
                        continue
                    if e.name.startswith("~"):
                        continue
                    st = e.stat()
                    sig = (st.st_size, st.st_mtime)
                    k = known.get(e.path)
                    if k and k[0] == sig:
                        item = k[1]
                    else:
                        if time.time() - st.st_mtime < 1.5 and ext in VIDEO:
                            young = True
                            continue          # still being written
                        item = build_item(e.path, kind, st)
                        item.thumb = make_thumb(e.path, item.kind, item.duration, item.cover)
                    item.starred = os.path.normcase(e.path) in stars
                    found[e.path] = (sig, item)
            keep_probed({os.path.normcase(os.path.abspath(p)) for p in found} | here)
            self._found.emit((found, young))

        threading.Thread(target=work, daemon=True).start()

    def _apply(self, result: tuple):
        found, young = result
        for p, v in list(self._fresh.items()):  # put in while this scan ran, or too new for it
            if p in found:
                del self._fresh[p]
            elif os.path.exists(p):
                found[p] = v
            else:
                del self._fresh[p]
        if young:
            self._recheck.start()
        self._known = found
        self.items = {p: v[1] for p, v in found.items()}
        self._scanning = False
        self.changed.emit()
        if self._again:
            self._again = False
            self.scan()

    def add(self, path: str):
        """A file Hindsight has just finished writing (a clip, a recording, an export): in the lists as soon as it's
        measured and has its picture, without waiting for the folder to be looked through. (A scan leaves out a video
        changed in the last 1.5 s, and the scans after a save came sooner than that, so a new clip waited for the next
        change in the folder, often the next clip.)"""
        path = os.path.normpath(path)

        def work():
            try:
                st = os.stat(path)
            except OSError:
                return
            item = build_item(path, FOLDERS.get(Path(path).parent.name, "clip"), st)
            item.thumb = make_thumb(path, item.kind, item.duration, item.cover)
            keep_probed()
            self._made.emit(path, ((st.st_size, st.st_mtime), item))

        threading.Thread(target=work, daemon=True).start()

    def _put(self, path: str, v: tuple):
        if not os.path.exists(path):
            return
        v[1].starred = os.path.normcase(path) in self.stars
        self._fresh[path] = v
        self._known[path] = v
        self.items[path] = v[1]
        self.changed.emit()

    def get(self, path: str) -> Item | None:
        """The item for a file, also one not scanned yet (then measured now)."""
        key = os.path.normcase(os.path.normpath(path))
        for p, it in self.items.items():
            if os.path.normcase(os.path.normpath(p)) == key:
                return it
        if not os.path.exists(path):
            return None
        parent = Path(path).parent.name
        item = build_item(os.path.normpath(path), FOLDERS.get(parent, "clip"))
        item.starred = key in self.stars
        return item

    def latest(self, n: int = 6) -> list[Item]:
        vids = [i for i in self.items.values() if i.kind in ("clip", "recording", "export")]
        return sorted(vids, key=lambda i: i.created, reverse=True)[:n]

    def all(self) -> list[Item]:
        return sorted(self.items.values(), key=lambda i: i.created, reverse=True)

    def remove(self, path: str):
        self.items.pop(path, None)
        self._fresh.pop(path, None)
        self._known.pop(path, None)
        self.changed.emit()
