"""Keeping the clips and recordings under a size, or for a time (Settings › Files): past it, the oldest go to the
Recycle Bin, so they can still be brought back. Starred ones always stay, and so does anything open or just saved."""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QFile, QObject, QTimer
from .i18n import tr, trn

KINDS = ("clip", "recording")
FRESH = 120                 # seconds: something saved this recently is never taken


class Keeper(QObject):
    def __init__(self, settings, library, notify, busy=lambda: set()):
        super().__init__()
        self.s, self.library, self.notify, self.busy = settings, library, notify, busy
        self._soon = QTimer(self, singleShot=True, interval=4000, timeout=self.check)
        library.changed.connect(self._soon.start)
        settings.changed.connect(lambda k: k in ("storage_gb", "storage_days") and self._soon.start())

    def over(self) -> list:
        """What would go now: older than the time chosen, then the oldest until the rest fits the size."""
        gb, days = int(self.s["storage_gb"] or 0), int(self.s["storage_days"] or 0)
        if not gb and not days:
            return []
        items = [i for i in self.library.all() if i.kind in KINDS]
        keep = {os.path.normcase(os.path.normpath(p)) for p in self.busy() if p}
        now = time.time()

        def can_go(i) -> bool:
            return (not i.starred and now - i.created > FRESH
                    and os.path.normcase(os.path.normpath(i.path)) not in keep)

        out = []
        if days:
            out = [i for i in items if can_go(i) and now - i.created > days * 86400]
        if gb:
            gone = {i.path for i in out}
            total = sum(i.size for i in items if i.path not in gone)
            limit = gb * 1000 ** 3
            for i in sorted(items, key=lambda x: x.created):          # oldest first
                if total <= limit:
                    break
                if i.path in gone or not can_go(i):
                    continue
                out.append(i)
                total -= i.size
        return out

    def check(self):
        going = self.over()
        if not going:
            return
        moved, freed = [], 0
        for i in going:
            if not os.path.exists(i.path):
                continue
            if QFile.moveToTrash(i.path):
                moved.append(i)
                freed += i.size
                from .library import notes_of
                for side in notes_of(i.path):
                    QFile.moveToTrash(side)
                self.library.remove(i.path)
        if not moved:
            return
        from .engine import size_text
        kinds = {i.kind for i in moved}
        n = len(moved)
        size = size_text(freed)
        if kinds == {"clip"}:
            text = trn("{n} old clip went to the Recycle Bin ({size}), as set in Settings › Files.",
                       "{n} old clips went to the Recycle Bin ({size}), as set in Settings › Files.", n, size=size)
        elif kinds == {"recording"}:
            text = trn("{n} old recording went to the Recycle Bin ({size}), as set in Settings › Files.",
                       "{n} old recordings went to the Recycle Bin ({size}), as set in Settings › Files.", n, size=size)
        else:
            text = tr("{n} old clips and recordings went to the Recycle Bin ({size}), as set in Settings › Files.",
                      n=n, size=size)
        self.notify(text, "info")
