"""Settings › Keys › Controller › Button pictures: how each controller button looks in the command history (live and
in saves). A built-in set to start from, and for any button words of your own ("LP") or a picture (PNG, SVG, JPG or
WebP, see-through parts kept), each with a reset; a whole set imported from a folder or a .zip, or exported to share.
Pressing a button on the controller lights up its line, which is how an arcade stick's numbered buttons are found."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout

from . import eg_theme as theme
from . import padlog, padview
from .i18n import tr, trn
from .settings_page import combo
from .widgets import ResetButton, accent_button, button, hline


class _KeyRow(QFrame):
    def __init__(self, dialog: "ButtonLooks", key: str):
        super().__init__()
        self.d, self.key = dialog, key
        self.setObjectName("padrow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(10)
        self.pic = QLabel()
        self.pic.setFixedSize(58, 32)
        self.pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.pic)
        self.name = theme.label(padview.key_name(key), "Body")
        self.name.setMinimumWidth(90)
        lay.addWidget(self.name, 1)
        self.words = QLineEdit()
        self.words.setMaxLength(6)
        self.words.setFixedWidth(96)
        self.words.setPlaceholderText(tr("Words"))
        self.words.setAccessibleName(tr("Words for {button}", button=padview.key_name(key)))
        self.words.setToolTip(tr("Shown instead of the button's picture: LP, MK, HP…"))
        self.words.editingFinished.connect(self._words)
        lay.addWidget(self.words)
        self.choose = button(tr("Picture…"), "ghost", "image")
        self.choose.setAccessibleName(tr("A picture for {button}", button=padview.key_name(key)))
        self.choose.clicked.connect(self._picture)
        lay.addWidget(self.choose)
        self.reset = ResetButton(padview.key_name(key))
        self.reset.clicked.connect(lambda: padview.reset(self.d.s, key))
        lay.addWidget(self.reset)
        self.lit = False

    def show_look(self, look: padview.Look):
        dpr = self.devicePixelRatioF()
        img = padview.preview(look, self.key, int(32 * dpr))
        pix = QPixmap.fromImage(img)
        pix.setDevicePixelRatio(dpr)
        self.pic.setPixmap(pix)
        own = look.custom.get(self.key)
        if not self.words.hasFocus():
            self.words.setText(look.words(self.key))
        self.reset.setEnabled(bool(own))

    def light(self, on: bool):
        if on != self.lit:
            self.lit = on
            self.setProperty("lit", on)
            k = theme.tokens()
            self.setStyleSheet(f"QFrame#padrow {{ background: {k.accentSoft.name(k.accentSoft.NameFormat.HexArgb)}; "
                               f"border-radius: 5px; }}" if on else "")

    def _words(self):
        text = self.words.text().strip()
        look = self.d.s["inputs_looks"].get(self.key) or {}
        if text == (look.get("text") or "") or (not text and look.get("picture")):
            return
        padview.set_words(self.d.s, self.key, text)

    def _picture(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("A picture for {button}", button=padview.key_name(self.key)),
                                              self.d.s["inputs_pictures_dir"] or "",
                                              tr("Pictures") + " (*.png *.svg *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not path:
            return
        import os
        self.d.s.set("inputs_pictures_dir", os.path.dirname(path))
        if not padview.set_picture(self.d.s, self.key, path):
            self.d.say(tr("That picture couldn't be read."), "bad")


class ButtonLooks(QDialog):
    def __init__(self, parent, settings, log: padlog.Log | None):
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.s, self.log = settings, log
        self.setWindowTitle(tr("Button pictures"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumSize(560, 480)
        self.resize(600, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(theme.label(tr("How the controller's buttons look"), "Subtitle"))
        intro = theme.label(tr("In the command history, as you play and in saved videos. Give a button words (LP, MK…) or a "
                               "picture of your own; see-through parts are kept. Press a button on the controller to find "
                               "its line."), "Body", "dim")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(theme.label(tr("Start from"), "Body"))
        self.set_box = combo(padview.SETS, 200)
        self.set_box.setAccessibleName(tr("Start from"))
        self.set_box.activated.connect(lambda i: self.s.set("inputs_set", self.set_box.itemData(i)))
        top.addWidget(self.set_box)
        top.addStretch(1)
        imp = button(tr("Import…"), "ghost", "download")
        imp.setToolTip(tr("A set from a folder or a .zip: files named after the buttons (A.png, LT.svg, Up.png; 1.png for "
                          "an arcade stick's button 1)"))
        imp.clicked.connect(self._import)
        exp = button(tr("Export…"), "ghost", "save")
        exp.setToolTip(tr("This set as a .zip, to share or keep"))
        exp.clicked.connect(self._export)
        top.addWidget(imp)
        top.addWidget(exp)
        lay.addLayout(top)
        self.note = theme.label("", "Caption", "dim")
        self.note.setWordWrap(True)
        self.note.hide()
        lay.addWidget(self.note)
        card = QFrame()
        card.setObjectName("card")
        self.rows_lay = QVBoxLayout(card)
        self.rows_lay.setContentsMargins(4, 4, 4, 4)
        self.rows_lay.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(card)
        lay.addWidget(scroll, 1)
        bottom = QHBoxLayout()
        self.reset_all = button(tr("Reset every button"), "link")
        self.reset_all.clicked.connect(lambda: padview.reset(self.s))
        bottom.addWidget(self.reset_all)
        bottom.addStretch(1)
        done = accent_button(tr("Done"))
        done.clicked.connect(self.close)
        bottom.addWidget(done)
        lay.addLayout(bottom)
        self.rows: dict[str, _KeyRow] = {}
        self._build()
        self._timer = QTimer(self, interval=50, timeout=self._pressed)
        settings.changed.connect(self._setting)
        self._shown()

    def say(self, text: str, role: str = "dim"):
        self.note.setText(text)
        self.note.setProperty("role", role)
        self.note.style().unpolish(self.note)
        self.note.style().polish(self.note)
        self.note.setVisible(bool(text))

    def _hid_buttons(self) -> int:
        n = 0
        if self.log is not None:
            n = max([int(v.get("buttons", 0)) for v in self.log.devices.values() if v.get("kind") == "hid"] or [0])
        own = [int(k[1:]) for k in self.s["inputs_looks"] if str(k).startswith("#") and k[1:].isdigit()]
        return min(padview.HID_MAX, max([n, *own]))

    def _build(self):
        want = padview.all_keys(self._hid_buttons())
        if list(self.rows) == want:
            return
        for r in self.rows.values():
            r.deleteLater()
        while self.rows_lay.count():
            it = self.rows_lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()
        self.rows = {}
        for i, key in enumerate(want):
            if i and (key == "Up" or key == "#1"):
                self.rows_lay.addWidget(hline())
            r = _KeyRow(self, key)
            self.rows[key] = r
            self.rows_lay.addWidget(r)
        self.rows_lay.addStretch(1)

    def _shown(self):
        self.set_box.setCurrentIndex(max(0, self.set_box.findData(self.s["inputs_set"])))
        look = padview.Look(self.s)
        for r in self.rows.values():
            r.show_look(look)
        self.reset_all.setVisible(bool(self.s["inputs_looks"]))

    def _setting(self, k: str):
        if k in ("inputs_set", "inputs_looks"):
            self._build()
            self._shown()

    def showEvent(self, e):
        super().showEvent(e)
        if self.log is not None and not self._timer.isActive():
            self.log.borrow(True)               # read the controller while this is open, history on or not
            self._timer.start()

    def closeEvent(self, e):
        if self._timer.isActive():
            self._timer.stop()
            if self.log is not None:
                self.log.borrow(False)
        super().closeEvent(e)

    def _pressed(self):
        """The buttons held now light up their lines (a stick's buttons the first time they're seen add lines)."""
        self.log.drain()
        held: set[str] = set()
        for dev, info in list(self.log.devices.items()):
            dirs, buttons = self.log.state(dev)
            held.update(padview.button_keys(info.get("kind", "xinput"), buttons))
            held.update(k for k, bit in (("Up", 1), ("Down", 2), ("Left", 4), ("Right", 8)) if dirs & bit)
        if any(k not in self.rows for k in held):
            self._build()
            self._shown()
        for k, r in self.rows.items():
            r.light(k in held)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Import button pictures"), self.s["inputs_pictures_dir"] or "",
                                              tr("A set of button pictures") + " (*.zip *.png *.svg *.jpg *.jpeg *.webp)")
        if not path:
            return
        import os
        if not path.lower().endswith(".zip"):
            path = os.path.dirname(path)        # a picture in a folder: the whole folder
        self.s.set("inputs_pictures_dir", os.path.dirname(path) if path.lower().endswith(".zip") else path)
        n, skipped = padview.import_set(self.s, path)
        if not n:
            self.say(tr("No button pictures were found there: name the files after the buttons, as A.png or LT.svg."),
                     "bad")
        elif skipped:
            self.say(trn("{n} button has a new look. Not used: {files}", "{n} buttons have a new look. Not used: {files}",
                         n, files=", ".join(skipped[:6])), "warn")
        else:
            self.say(trn("{n} button has a new look.", "{n} buttons have a new look.", n), "good")

    def _export(self):
        import os
        start = os.path.join(self.s["inputs_pictures_dir"] or os.path.expanduser("~"), tr("Button pictures") + ".zip")
        path, _ = QFileDialog.getSaveFileName(self, tr("Export button pictures"), start, "ZIP (*.zip)")
        if not path:
            return
        if padview.export_set(self.s, path):
            self.say(tr("Saved as {name}.", name=os.path.basename(path)), "good")
        else:
            self.say(tr("It couldn't be saved there."), "bad")
