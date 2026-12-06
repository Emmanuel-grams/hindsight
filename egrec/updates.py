"""Looking for a newer Hindsight: once a day, when it's turned on (Settings › About), one question to GitHub, which
answers with the newest release's number and page. A release is offered only when its installer comes with a
description signed by Hindsight's release key (`Hindsight-Setup-<version>.exe.sig`, made by tools/release.py): its
version, size and SHA-256. So somebody who could publish a release here still couldn't offer an installer of their
own, nor pass an older one off as newer. Nothing else leaves the PC.

Installing by itself (Settings › About, on unless turned off): a newer signed installer is downloaded in the background
into %LOCALAPPDATA%\\Hindsight\\updates, its size and SHA-256 compared with the signed description, and kept. It's
installed (silently, the person's choices kept) the next time Hindsight starts, say when Windows starts, or at once when
asked (Restart now); then the installer starts Hindsight again, as it was (installer/Hindsight.iss, /relaunch=...).
Never while it records: Hindsight isn't closed under anyone."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import ed25519
from .i18n import tr

REPO = "Emmanuel-grams/hindsight"
PAGE = f"https://github.com/{REPO}"
ISSUES = f"{PAGE}/issues"
URL = f"https://api.github.com/repos/{REPO}/releases/latest"     # its answer: the newest release's tag and page
VERSION = "1.0.0"
# the public half of Hindsight's release key (tools/release.py keygen); the secret half never leaves the PC that
# makes the releases
PUBLIC_KEY = bytes.fromhex("dc1e9986155413750e891cccbe8cdc24c7112bda476a42e973f0c87a9ebd410c")
MAX_SETUP = 2 << 30         # an installer larger than this isn't believed
MAX_SIG = 4096


class UpdateError(Exception):
    pass


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(p) if p.isdigit() else 0 for p in str(v).strip().lstrip("vV").split("."))


def _newer(a: str, b: str) -> bool:
    """Whether version a is newer than b ("1.2.0" > "1.1.9")."""
    return parse_version(a) > parse_version(b)


def setup_name(version: str) -> str:
    return f"Hindsight-Setup-{version.strip().lstrip('vV')}.exe"


def sig_name(version: str) -> str:
    return setup_name(version) + ".sig"


# ---------------------------------------------------------------- the signed description of an installer

def signed_text(version: str, size: int, sha256: str, file: str) -> bytes:
    """What the release key signs: exactly these lines, so nothing else in the file counts."""
    return f"Hindsight update\nversion {version}\nfile {file}\nsize {size}\nsha256 {sha256.lower()}\n".encode()


def make_manifest(secret: bytes, version: str, size: int, sha256: str, file: str) -> dict:
    signature = ed25519.sign(secret, signed_text(version, size, sha256, file))
    return {"version": version, "file": file, "size": size, "sha256": sha256.lower(),
            "signature": base64.b64encode(signature).decode("ascii")}


def check_manifest(manifest, release_version: str, public: bytes | None = None,
                   file: str | None = None) -> tuple[int, str]:
    """The installer's size and SHA-256, once the description's signature is shown to be the release key's."""
    file = file or setup_name(release_version)
    if not isinstance(manifest, dict):
        raise UpdateError("its description can't be read")
    version, size, digest, signed_file = (manifest.get(k) for k in ("version", "size", "sha256", "file"))
    if (not isinstance(version, str) or not isinstance(size, int) or isinstance(size, bool)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            or not isinstance(signed_file, str) or not 0 < size <= MAX_SETUP):
        raise UpdateError("its description can't be read")
    try:
        signature = base64.b64decode(manifest.get("signature") or "", validate=True)
    except (ValueError, TypeError):
        signature = b""
    if not ed25519.verify(public or PUBLIC_KEY, signed_text(version, size, digest, signed_file), signature):
        raise UpdateError("it isn't signed with Hindsight's release key")
    if parse_version(version) != parse_version(release_version):
        raise UpdateError(f"it's signed as version {version}, but the release says {release_version}")
    if signed_file != file:
        raise UpdateError(f"it's signed as {signed_file}, not {file}")
    return size, digest.lower()


# ---------------------------------------------------------------- asking GitHub

def _get(url: str, limit: int, accept: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"Hindsight/{VERSION}", "Accept": accept})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("GitHub's answer was far too long")
    return data


@dataclass
class Release:
    version: str
    page: str
    unsigned: str = ""          # why it isn't offered ("" when its installer is signed with the release key)
    url: str = ""               # its installer
    size: int = 0               # (signed)
    sha256: str = ""            # (signed)


def _ask() -> Release | None:
    """The newest release, and whether its installer is signed with the release key."""
    data = json.loads(_get(URL, 1 << 20, "application/json").decode("utf-8"))
    version = str(data.get("tag_name") or "").strip().lstrip("vV")
    page = str(data.get("html_url") or PAGE)
    if not version:
        return None
    assets = {a.get("name"): a for a in data.get("assets") or [] if isinstance(a, dict)}
    setup, sig = assets.get(setup_name(version)), assets.get(sig_name(version))
    if not setup or not sig:
        return Release(version, page, tr("it has no signed installer"))
    try:
        manifest = json.loads(_get(str(sig.get("browser_download_url") or ""), MAX_SIG,
                                   "application/octet-stream").decode("utf-8"))
        size, digest = check_manifest(manifest, version)
    except (UpdateError, ValueError) as e:
        return Release(version, page, str(e))
    published = str(setup.get("digest") or "").removeprefix("sha256:").lower()
    if setup.get("size") != size or (published and published != digest):
        return Release(version, page, tr("its installer isn't the one that was signed"))
    url = str(setup.get("browser_download_url") or "")
    if not url.startswith(f"{PAGE}/releases/download/"):
        return Release(version, page, tr("its installer isn't on Hindsight's own page"))
    return Release(version, page, "", url, size, digest)


# ---------------------------------------------------------------- downloading and installing

def can_install() -> bool:
    """The installed program (run from source there's nothing to install over)."""
    return getattr(sys, "frozen", False) and sys.platform == "win32"


def folder() -> Path:
    from . import paths
    d = paths.cache_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash(path: Path, limit: int) -> tuple[int, str]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            n += len(chunk)
            if n > limit:
                break
            h.update(chunk)
    return n, h.hexdigest()


def verified(path: Path, size: int, sha256: str) -> bool:
    try:
        n, digest = _hash(path, size)
    except OSError:
        return False
    return n == size and digest == sha256.lower()


def download(rel: Release, progress=None, stop: threading.Event | None = None) -> Path:
    """Its installer, into the updates folder, checked against the signed size and SHA-256 (a worker thread's job).
    progress(fraction); stop: give up. One there already that checks out isn't downloaded again."""
    if rel.unsigned or not rel.url:
        raise UpdateError(rel.unsigned or "there's no installer")
    out = folder() / setup_name(rel.version)
    if out.exists() and verified(out, rel.size, rel.sha256):
        return out
    part = out.with_name(out.name + ".part")
    h, n = hashlib.sha256(), 0
    req = urllib.request.Request(rel.url, headers={"User-Agent": f"Hindsight/{VERSION}",
                                                   "Accept": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 16):
                if stop is not None and stop.is_set():
                    raise UpdateError("stopped")
                n += len(chunk)
                if n > rel.size:
                    raise UpdateError("the download is larger than the signed installer")
                h.update(chunk)
                f.write(chunk)
                if progress is not None:
                    progress(n / rel.size)
        if n != rel.size or h.hexdigest() != rel.sha256:
            raise UpdateError("the download isn't the installer that was signed")
        os.replace(part, out)
    finally:
        try:
            part.unlink()
        except OSError:
            pass
    return out


def pending(settings) -> dict | None:
    """An update downloaded and checked, newer than this version, still there: {"version", "file", "size", "sha256",
    "page"}."""
    got = settings["update_ready"] or {}
    try:
        if not _newer(str(got["version"]), VERSION) or not (folder() / got["file"]).is_file():
            return None
        return dict(got)
    except (KeyError, TypeError, OSError):
        return None


def install(got: dict, relaunch: str) -> bool:
    """Starts its installer, silently (after checking it once more): relaunch "window", "tray" or "none", how Hindsight
    comes back afterwards. The installer closes this copy first (--quit, a recording finished and saved); the caller
    quits now."""
    path = folder() / str(got.get("file", ""))
    if not path.name.startswith("Hindsight-Setup-") or not verified(path, int(got.get("size", 0)), str(got.get("sha256", ""))):
        return False
    try:
        subprocess.Popen([str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", f"/relaunch={relaunch}"],
                         close_fds=True, cwd=str(path.parent),
                         creationflags=0x00000008 | 0x00000200)     # DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP
    except OSError:
        return False
    from . import crashlog
    crashlog.write(f"Installing Hindsight {got.get('version')} (then: {relaunch})")
    return True


def after_update(settings):
    """Started again by the installer (--updated): the downloads go, and what's new is a click away."""
    got = settings["update_ready"] or {}
    settings.set("update_ready", {})
    try:
        for f in folder().iterdir():
            f.unlink()
    except OSError:
        pass
    return got.get("page") or PAGE


class Updater:
    """Looking (once a day, or when asked) and downloading in the background; notify(text, kind, action, callback)
    on the GUI thread. `status`: what Settings › About shows; `changed` is called when it changes."""

    def __init__(self, settings, notify):
        self.s, self.notify = settings, notify
        self.status = ""
        self.changed = None
        self.busy = False
        self.quit_for_update = None             # set by the app: install and come back now
        self._stop = threading.Event()

    def _later(self, fn):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        QTimer.singleShot(0, QApplication.instance(), fn)

    def _say(self, text: str):
        self.status = text
        if self.changed is not None:
            self.changed()

    def check(self, quiet: bool = True):
        if not URL or self.busy:
            return
        self.busy = True
        if not quiet:
            self._say(tr("Looking…"))

        def work():
            try:
                got, err = _ask(), ""
            except Exception as e:                  # noqa: BLE001 - no network, a changed page: said, not raised
                got, err = None, str(e)
            self._later(lambda: self._answer(got, err, quiet))

        threading.Thread(target=work, daemon=True, name="update-check").start()

    def _answer(self, got: Release | None, err: str, quiet: bool):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        self.busy = False
        self.s.set("update_seen", time.strftime("%Y-%m-%d"))
        if not got or not _newer(got.version, VERSION):
            self._say("" if got else tr("Couldn't look for updates."))
            if not quiet:
                self.notify(tr("Hindsight is up to date.") if got else tr("Hindsight couldn't look for updates. {err}", err=err).strip(),
                            "good" if got else "warn")
            return
        if got.unsigned:
            from . import crashlog
            crashlog.write(f"Hindsight {got.version} is on GitHub but wasn't offered: {got.unsigned}")
            self._say(tr("{version} is out, but it isn't offered: {unsigned}.", version=got.version, unsigned=got.unsigned))
            if not quiet:
                self.notify(tr("Hindsight {version} is on GitHub, but it isn't offered: {unsigned}.", version=got.version, unsigned=got.unsigned), "warn")
            return
        ready = pending(self.s)
        if ready and ready["version"] == got.version:
            self._ready(ready, quiet)
            return
        if can_install() and (self.s["update_auto"] or not quiet):
            self.fetch(got)
            return
        self._say(tr("Hindsight {version} is out.", version=got.version))
        self.notify(tr("Hindsight {version} is out.", version=got.version), "info", tr("See what's new"),
                    lambda: QDesktopServices.openUrl(QUrl(got.page)))

    def fetch(self, rel: Release):
        if self.busy:
            return
        self.busy = True
        self._say(tr("Downloading Hindsight {version}…", version=rel.version))
        last = [0.0]

        def progress(f):
            if f - last[0] >= 0.05:
                last[0] = f
                self._later(lambda f=f: self._say(tr("Downloading Hindsight {version}… {number} %", version=rel.version, number=int(f * 100))))

        def work():
            try:
                path, err = download(rel, progress, self._stop), ""
            except Exception as e:                  # noqa: BLE001 - the network, the disk: said, not raised
                path, err = None, str(e)
            self._later(lambda: self._fetched(rel, path, err))

        threading.Thread(target=work, daemon=True, name="update-download").start()

    def _fetched(self, rel: Release, path: Path | None, err: str):
        self.busy = False
        if path is None:
            from . import crashlog
            crashlog.write(f"Hindsight {rel.version} couldn't be downloaded: {err}")
            self._say(tr("Hindsight {version} couldn't be downloaded. It's tried again tomorrow.", version=rel.version))
            return
        got = {"version": rel.version, "file": path.name, "size": rel.size, "sha256": rel.sha256, "page": rel.page}
        self.s.set("update_ready", got)
        self._ready(got, quiet=False)

    def _ready(self, got: dict, quiet: bool):
        auto = bool(self.s["update_auto"])
        self._say(tr("Hindsight {got} is ready. ", got=got['version']) + (tr("It's installed the next time Hindsight starts.") if auto else
                                                             tr("Restart Hindsight to install it.")))
        if not quiet or auto:
            self.notify(tr("Hindsight {got} is ready to install.", got=got['version']), "info", tr("Restart now"),
                        lambda: self.quit_for_update and self.quit_for_update())

    def stop(self):
        self._stop.set()


updater: Updater | None = None          # the app's (MainWindow makes it)


def daily(settings):
    """At start: look once a day, if that's turned on."""
    if URL and updater is not None and settings["update_check"] and settings["update_seen"] != time.strftime("%Y-%m-%d"):
        updater.check(quiet=True)


def at_start(settings, hidden: bool) -> bool:
    """An update downloaded before is installed now, before anything starts (once: if the installer didn't manage, it's
    offered instead of tried at every start). True: it's being installed, this copy ends."""
    got = pending(settings)
    if not got or not can_install() or not settings["update_auto"] or got.get("tried"):
        return False
    settings.set("update_ready", {**got, "tried": True})
    settings.save()
    return install(got, "tray" if hidden else "window")
