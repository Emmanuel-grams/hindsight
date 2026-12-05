"""Looking for a newer Hindsight: once a day, when it's turned on (Settings › About), one question to GitHub, which
answers with the newest release's number and page. A release is offered only when its installer comes with a
description signed by Hindsight's release key (`Hindsight-Setup-<version>.exe.sig`, made by tools/release.py): its
version, size and SHA-256. So somebody who could publish a release here still couldn't offer an installer of their
own, nor pass an older one off as newer. Nothing else leaves the PC."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.request

from . import ed25519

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


def _ask() -> tuple[str, str, str] | None:
    """(newest version, its page, "" when its installer is signed with the release key, or why it isn't offered)."""
    data = json.loads(_get(URL, 1 << 20, "application/json").decode("utf-8"))
    version = str(data.get("tag_name") or "").strip().lstrip("vV")
    page = str(data.get("html_url") or PAGE)
    if not version:
        return None
    assets = {a.get("name"): a for a in data.get("assets") or [] if isinstance(a, dict)}
    setup, sig = assets.get(setup_name(version)), assets.get(sig_name(version))
    if not setup or not sig:
        return version, page, "it has no signed installer"
    try:
        manifest = json.loads(_get(str(sig.get("browser_download_url") or ""), MAX_SIG,
                                   "application/octet-stream").decode("utf-8"))
        size, digest = check_manifest(manifest, version)
    except (UpdateError, ValueError) as e:
        return version, page, str(e)
    published = str(setup.get("digest") or "").removeprefix("sha256:").lower()
    if setup.get("size") != size or (published and published != digest):
        return version, page, "its installer isn't the one that was signed"
    return version, page, ""


def check(notify, quiet: bool = True, settings=None):
    """Asks on a worker thread; notify(text, kind, action, callback) on the GUI thread with the answer. quiet: say
    nothing unless there's a newer version (the daily look)."""
    if not URL:
        return
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()

    def work():
        try:
            got = _ask()
            err = ""
        except Exception as e:                      # noqa: BLE001 - no network, a changed page: said, not raised
            got, err = None, str(e)

        def back():
            if settings is not None:
                settings.set("update_seen", time.strftime("%Y-%m-%d"))
            if got and _newer(got[0], VERSION):
                version, page, unsigned = got
                if unsigned:
                    from . import crashlog
                    crashlog.write(f"Hindsight {version} is on GitHub but wasn't offered: {unsigned}")
                    if not quiet:
                        notify(f"Hindsight {version} is on GitHub, but it isn't offered: {unsigned}.", "warn")
                    return
                notify(f"Hindsight {version} is out.", "info", "See what's new",
                       lambda: QDesktopServices.openUrl(QUrl(page)))
            elif not quiet:
                notify("Hindsight is up to date." if got else f"Hindsight couldn't look for updates. {err}".strip(),
                       "good" if got else "warn")
        QTimer.singleShot(0, app, back)

    threading.Thread(target=work, daemon=True).start()


def daily(settings, notify):
    """At start: look once a day, if that's turned on."""
    if URL and settings["update_check"] and settings["update_seen"] != time.strftime("%Y-%m-%d"):
        check(notify, quiet=True, settings=settings)
