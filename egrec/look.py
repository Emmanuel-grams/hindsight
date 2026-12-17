"""The EG look for Hindsight: EG Tessel first, the family's tokens and style sheet, plus this app's few extra parts."""
from __future__ import annotations

from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from . import eg_theme as theme
from . import paths

# glyphs of Segoe Fluent Icons / Segoe MDL2 Assets this app uses beyond the family's set
theme.GLYPHS.update({
    "record": 0xE7C8, "video": 0xE714, "camera": 0xE722, "mic": 0xE720, "mic_off": 0xEC54, "volume": 0xE767,
    "mute": 0xE74F, "speakers": 0xE7F5, "headphones": 0xE7F6, "replay": 0xE81C, "clips": 0xE8B9, "star": 0xE734,
    "star_fill": 0xE735, "flag": 0xE7C1, "share": 0xE72D, "clock": 0xE823, "stopwatch": 0xE916, "game": 0xE7FC,
    "trim": 0xE78A, "equalizer": 0xE9E9, "back": 0xE72B, "prev": 0xE892, "next": 0xE893, "window": 0xE8A7, "pip": 0xEE49,
    "crop": 0xE7A8, "gauge": 0xEC4A, "health": 0xE95E, "export": 0xEDE1, "upload": 0xE898, "film": 0xE8B2,
    "frame_prev": 0xE96F, "frame_next": 0xE970, "skip_back": 0xED3C, "skip_fwd": 0xED3D, "wave": 0xE995,
    "picture": 0xE8B9, "lightning": 0xE945, "test": 0xE9D9, "webcam": 0xE8B8, "screens": 0xE7F4, "expand": 0xE740,
    "shrink": 0xE73F, "join": 0xE71B, "drive": 0xEDA2, "update": 0xE895, "hdr": 0xE706, "speed": 0xEC4A,
    "vertical": 0xE8EA, "gif": 0xE8B9,
    "music": 0xE8D6, "captions": 0xED1E, "hide": 0xED1A, "cover": 0xE8B9, "filter": 0xE71C, "swap": 0xE8AB,
})

EXTRA = """
QWidget#rail { background: @window; border-right: 1px solid @line; }
QWidget#page, QWidget#pageBody, QScrollArea#pageScroll > QWidget > QWidget { background: @editor; }
QWidget#statusBar { background: @window; border-top: 1px solid @line; }
QWidget#statusBar QLabel { color: @text2; }
QWidget#toast { background: @raised; border: 1px solid @border; border-radius: 10px; }
QFrame#card { background: @panel; border: 1px solid @line; border-radius: 10px; }
QFrame#tile { background: @raised; border: 1px solid @line; border-radius: 8px; }
QFrame#well { background: @field; border: 1px solid @line; border-radius: 8px; }
QLabel[role="big"] { color: @text; }
QLabel[role="good"] { color: @good; }
QLabel[role="warn"] { color: @warn; }
QLabel[role="bad"] { color: @bad; }
QLabel[role="info"] { color: @info; }
QLabel#keycap { color: @text2; background: @raised; border: 1px solid @border; border-radius: 4px; padding: 1px 6px; }
QListWidget#clipList { background: transparent; border: none; }
QListWidget#clipList::item { border-radius: 6px; padding: 4px; }
QListWidget#clipList::item:hover { background: @hover; }
QListWidget#clipList::item:selected { background: @accentSoft; color: @text; }
QWidget#inspector { background: @panel; border-left: 1px solid @line; }
QScrollArea#inspectorScroll, QWidget#inspectorBody { background: transparent; }
QWidget#toolStrip { background: @editor; border-bottom: 1px solid @line; }
QWidget#transport { background: @panel; border-top: 1px solid @line; }
QSlider::groove:horizontal { height: 4px; background: @track; border-radius: 2px; }
"""
if EXTRA not in theme.STYLESHEET:
    theme.STYLESHEET += EXTRA


def setup(app: QApplication, settings) -> None:
    """EG Tessel before the first text, then the theme from settings."""
    family = theme.load_fonts(str(paths.fonts_dir()))
    theme.apply(app, theme=settings["theme"], accent=settings["accent"])
    f = app.font()
    if f.family() != family:          # make sure the interface's font really is EG Tessel
        f = theme.font("Body")
        app.setFont(f)
        theme.keep_fonts(app)


def mono(px: int = 12) -> QFont:
    f = QFont()
    f.setFamilies(["Cascadia Mono", "Consolas"])
    f.setPixelSize(px)
    return f


def tabular(kind: str = "Body") -> QFont:
    """The type scale with figures of one width, for times and levels that change."""
    f = theme.font(kind)
    f.setFeature(QFont.Tag("tnum"), 1)
    return f


_icon: QIcon | None = None


def app_icon() -> "QIcon":
    """Hindsight's icon, Screen (brand/icons/02-screen, copied to assets/hindsight.ico by tools/make_icon.py). Every
    size in the file is used as it is: up to 48 px each one is drawn anew, on whole pixels."""
    global _icon
    if _icon is not None:
        return _icon
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImageReader, QPainter, QPixmap
    icon = QIcon()
    reader = QImageReader(str(paths.assets() / "hindsight.ico"))
    for i in range(max(0, reader.imageCount())):
        if reader.jumpToImage(i):
            img = reader.read()
            if not img.isNull():
                icon.addPixmap(QPixmap.fromImage(img))
    if not icon.isNull():
        _icon = icon
        return icon
    # without the file: a plain sign, the accent's rounded square with a dark dot
    for s in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        pm = QPixmap(s, s)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.ACCENTS["orange"][1]))
        m = s * 0.06
        r = QRectF(m, m, s - 2 * m, s - 2 * m)
        p.drawRoundedRect(r, s * 0.24, s * 0.24)
        p.setBrush(QColor("#17120f"))
        d = s * 0.21
        p.drawEllipse(r.center(), d, d)
        p.end()
        icon.addPixmap(pm)
    _icon = icon
    return icon
