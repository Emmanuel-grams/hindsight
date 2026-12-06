"""Asking first when a change would make instant replay start over. The replay keeps what it holds through most changes
(see Engine._keep); one that makes another kind of picture or sound (size, frame rate, quality, encoder, sound tracks)
can't be joined to it, and that is lost for good, so it's said before, with a way to keep it as a clip."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QVBoxLayout

from . import eg_theme as theme
from .widgets import accent_button, button
from .i18n import tr, trn

LITTLE = 3.0            # seconds: less than this in the replay isn't worth asking about


def _length(secs: float) -> str:
    s = int(round(secs))
    if s < 60:
        return trn("{n} second", "{n} seconds", s)
    m, s = divmod(s, 60)
    if m < 60:
        return trn("{n} minute", "{n} minutes", m) if s == 0 else tr("{m} min {s:02d} s", m=m, s=s)
    return tr("{h} h {m:02d} min", h=m // 60, m=m % 60)


class RestartDialog(QDialog):
    SAVE, CHANGE = 2, 1

    def __init__(self, parent, seconds: float, why: str, recording: bool):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr("Instant replay"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(theme.label(tr("Instant replay will start over"), "Subtitle"))
        if recording:
            say = tr("{why} Instant replay starts over when this recording ends, and the last {length} is let go. "
                     "Save it as a clip first to keep it.", why=why, length=_length(seconds))
        else:
            say = tr("{why} Instant replay starts over now, and the last {length} is let go. Save it as a clip first "
                     "to keep it.", why=why, length=_length(seconds))
        body = theme.label(say, "Body", "dim")
        body.setWordWrap(True)
        body.setMinimumWidth(420)
        body.setMaximumWidth(460)
        lay.addWidget(body)
        self.dont_ask = QCheckBox(tr("Don't ask again"))
        self.dont_ask.setToolTip(tr("Asking can be turned on again in Settings › Instant replay"))
        lay.addWidget(self.dont_ask)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        save = accent_button(tr("Save a clip, then change"))
        change = button(tr("Change it"))
        cancel = button(tr("Cancel"))
        for b in (save, change, cancel):
            row.addWidget(b)
        lay.addSpacing(6)
        lay.addLayout(row)
        save.setDefault(True)
        save.setFocus()
        save.clicked.connect(lambda: self.done(self.SAVE))
        change.clicked.connect(lambda: self.done(self.CHANGE))
        cancel.clicked.connect(self.reject)

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)


def allowed(parent, engine, settings, changes: dict) -> bool:
    """True when the change may go ahead: it doesn't make instant replay start over, there's little to lose, asking is
    turned off, or the person said so (after a clip of what the replay holds, if they chose that)."""
    if not settings["ask_replay_restart"]:
        return True
    seconds, why = engine.replay_loss(changes)
    if seconds < LITTLE:
        return True
    d = RestartDialog(parent.window() if parent is not None else None, seconds, why, engine.recording)
    r = d.exec()
    if r in (RestartDialog.SAVE, RestartDialog.CHANGE) and d.dont_ask.isChecked():
        settings.set("ask_replay_restart", False)
    if r == RestartDialog.SAVE:
        engine.save_clip()                          # first: the change waits for it (see Engine._setting_changed)
    return r in (RestartDialog.SAVE, RestartDialog.CHANGE)
