"""Looking for a newer Hindsight: once a day, when it's turned on (Settings › About), one question to the address below,
which answers with the newest version's number and its page. Nothing else leaves the PC. Until an address is set (where
the releases are published), the setting isn't shown at all."""
from __future__ import annotations

import json
import threading
import time
import urllib.request

REPO = "Emmanuel-grams/hindsight"
PAGE = f"https://github.com/{REPO}"
ISSUES = f"{PAGE}/issues"
URL = f"https://api.github.com/repos/{REPO}/releases/latest"     # its answer: the newest release's tag and page
VERSION = "1.0.0"


def _newer(a: str, b: str) -> bool:
    """Whether version a is newer than b ("1.2.0" > "1.1.9")."""
    def parts(v):
        return [int(p) if p.isdigit() else 0 for p in v.lstrip("vV").split(".")]
    return parts(a) > parts(b)


def _ask() -> tuple[str, str] | None:
    """(newest version, its page) or None."""
    req = urllib.request.Request(URL, headers={"User-Agent": "Hindsight", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    version = str(data.get("tag_name") or data.get("version") or "")
    page = str(data.get("html_url") or data.get("url") or "")
    return (version, page) if version else None


def check(notify, quiet: bool = True, settings=None):
    """Asks on a worker thread; notify(text, kind, action, callback) on the GUI thread with the answer. quiet: say
    nothing unless there's a newer version (the daily look)."""
    if not URL:
        return
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtCore import QUrl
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
                notify(f"Hindsight {got[0].lstrip('vV')} is out.", "info", "See what's new",
                       lambda: QDesktopServices.openUrl(QUrl(got[1])))
            elif not quiet:
                notify("Hindsight is up to date." if got else f"Hindsight couldn't look for updates. {err}".strip(),
                       "good" if got else "warn")
        QTimer.singleShot(0, app, back)

    threading.Thread(target=work, daemon=True).start()


def daily(settings, notify):
    """At start: look once a day, if that's turned on."""
    if URL and settings["update_check"] and settings["update_seen"] != time.strftime("%Y-%m-%d"):
        check(notify, quiet=True, settings=settings)
