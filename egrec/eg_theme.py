"""EG style for PySide6 apps: the same tokens, type, icons, style sheet and motion constants as Freepad.

Self-contained: copy this file into a new Python EG app.

    import eg_theme as theme
    theme.apply(app, theme="dark", accent="orange")
    t = theme.tokens()                      # t.window, t.panel, t.raised, t.accent, ...
    button = theme.icon_button("save", theme.tip("Save", "Ctrl+S"))
    theme.notifier.changed.connect(widget.update)

Themes: "dark" (default, EG Player's near-black), "graphite", "midnight", "light", "contrast", "contrast_light".
Accents: orange (EG default), amber, green, teal, blue, violet, rose.
"""
from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from dataclasses import dataclass, field as _field

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF, QIcon, QIconEngine, QPainter, QPainterPath, QPalette,
                           QPen, QPixmap)
from PySide6.QtWidgets import QApplication, QLabel, QToolButton, QWidget

# ---------------------------------------------------------------- tokens

@dataclass
class Tokens:
    dark: bool = True
    window: QColor = _field(default_factory=QColor)
    panel: QColor = _field(default_factory=QColor)
    raised: QColor = _field(default_factory=QColor)
    editor: QColor = _field(default_factory=QColor)
    field: QColor = _field(default_factory=QColor)
    line: QColor = _field(default_factory=QColor)
    border: QColor = _field(default_factory=QColor)
    text: QColor = _field(default_factory=QColor)
    text2: QColor = _field(default_factory=QColor)
    text3: QColor = _field(default_factory=QColor)
    accent: QColor = _field(default_factory=QColor)
    accentHover: QColor = _field(default_factory=QColor)
    onAccent: QColor = _field(default_factory=QColor)
    accentText: QColor = _field(default_factory=QColor)
    accentSoft: QColor = _field(default_factory=QColor)
    hover: QColor = _field(default_factory=QColor)
    pressed: QColor = _field(default_factory=QColor)
    info: QColor = _field(default_factory=QColor)
    good: QColor = _field(default_factory=QColor)
    warn: QColor = _field(default_factory=QColor)
    bad: QColor = _field(default_factory=QColor)
    shadow: QColor = _field(default_factory=QColor)


ACCENTS = {
    "orange": ("Orange", "#ff7a3d"), "amber": ("Amber", "#f5b53d"), "green": ("Green", "#4cc38a"),
    "teal": ("Teal", "#35c0c4"), "blue": ("Blue", "#5b9dff"), "violet": ("Violet", "#a383ff"), "rose": ("Rose", "#ff6f9c"),
}
THEMES = {"dark": "Dark", "graphite": "Graphite", "midnight": "Midnight", "light": "Light"}

_DARK = dict(window="#151517", panel="#1a1a1d", raised="#242428", editor="#111113", field="#111113", line="#26262a",
             border="#35353b", text="#e6e6ea", text2="#a0a0aa", text3="#74747e", info="#5b9dff", good="#56c28a",
             warn="#f0b13c", bad="#ff6b5e")
_GRAPHITE = dict(_DARK, window="#24252a", panel="#292a30", raised="#34353c", editor="#1f2024", field="#1f2024",
                 line="#36373e", border="#45464f", text="#e9e9ee", text2="#adaeb8", text3="#82838e")
_MIDNIGHT = dict(_DARK, window="#000000", panel="#08080a", raised="#17171a", editor="#000000", field="#0c0c0e",
                 line="#1b1b1f", border="#2b2b31")
_LIGHT = dict(window="#eeeef1", panel="#f6f6f8", raised="#ffffff", editor="#ffffff", field="#ffffff", line="#e0e0e5",
              border="#d0d0d7", text="#1d1d22", text2="#5a5a64", text3="#85858f", info="#1a66d0", good="#1f8a53",
              warn="#b26a00", bad="#cf3527")

# status colours for colour-blind people (dark, light)
_COLOURBLIND = {
    "redgreen": dict(good=("#56b4e9", "#0072b2"), bad=("#ff8a3c", "#c24a00"), warn=("#f0e442", "#8a6d00"), info=("#b9a7ff", "#5a3fb5")),
    "blueyellow": dict(good=("#2fd0a5", "#00795c"), bad=("#ff6b8a", "#c2143f"), warn=("#ffa9c6", "#a33a6b"), info=("#d8d8e0", "#4a4a55")),
}


def alpha(c: QColor, a: float) -> QColor:
    c = QColor(c)
    c.setAlphaF(a)
    return c


def blend(a: QColor, b: QColor, k: float) -> QColor:
    return QColor(int(a.red() + (b.red() - a.red()) * k), int(a.green() + (b.green() - a.green()) * k),
                  int(a.blue() + (b.blue() - a.blue()) * k))


def luminance(c: QColor) -> float:
    def f(v: float) -> float:
        return v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4
    return .2126 * f(c.redF()) + .7152 * f(c.greenF()) + .0722 * f(c.blueF())


def contrast(a: QColor, b: QColor) -> float:
    x, y = luminance(a) + .05, luminance(b) + .05
    return x / y if x > y else y / x


def build(theme_id: str = "dark", accent: str = "orange", colours: str = "") -> Tokens:
    """All colours of a theme, the derived ones computed as Freepad does."""
    ac = QColor(ACCENTS.get(accent, ACCENTS["orange"])[1])
    k = Tokens()
    if theme_id in ("contrast", "contrast_light"):
        k.dark = theme_id == "contrast"
        bg, fg = (QColor("black"), QColor("white")) if k.dark else (QColor("white"), QColor("black"))
        k.window = k.panel = k.raised = k.editor = k.field = bg
        k.line = k.border = QColor("#c8c8c8" if k.dark else "#303030")
        k.text = k.text2 = fg
        k.text3 = QColor("#d2d2d2" if k.dark else "#2c2c2c")
        k.hover, k.pressed = alpha(fg, .18), alpha(fg, .3)
        k.info = QColor("#7fd4ff" if k.dark else "#003e9c")
        k.good = QColor("#5cff8a" if k.dark else "#00571f")
        k.warn = QColor("#ffe14d" if k.dark else "#6b3d00")
        k.bad = QColor("#ff9a91" if k.dark else "#9b0000")
        k.shadow = QColor(0, 0, 0, 0)
        for _ in range(30):
            if contrast(ac, bg) >= 7:
                break
            ac = ac.lighter(107) if k.dark else ac.darker(108)
        k.accent = k.accentText = k.accentHover = ac
        k.onAccent = QColor("white") if contrast(ac, QColor("white")) > contrast(ac, QColor("black")) else QColor("black")
        k.accentSoft = blend(bg, ac, .34 if k.dark else .22)
        return k
    base = {"light": _LIGHT, "graphite": _GRAPHITE, "midnight": _MIDNIGHT}.get(theme_id, _DARK)
    k.dark = theme_id != "light"
    for name, value in base.items():
        setattr(k, name, QColor(value))
    if k.dark:
        k.hover, k.pressed, k.shadow = QColor(255, 255, 255, 15), QColor(255, 255, 255, 26), QColor(0, 0, 0, 170)
    else:
        k.hover, k.pressed, k.shadow = QColor(0, 0, 0, 13), QColor(0, 0, 0, 24), QColor(20, 20, 30, 60)
    k.accent = QColor(ac) if k.dark else ac.darker(108)
    k.accentHover = ac.lighter(112) if k.dark else k.accent.darker(108)
    ink = QColor("#17120f")
    k.onAccent = QColor("white") if contrast(k.accent, QColor("white")) > contrast(k.accent, ink) else ink
    k.accentText = QColor(k.accent)  # accent-coloured text must stay readable
    for _ in range(12):
        if contrast(k.accentText, k.panel) >= 4.5:
            break
        k.accentText = k.accentText.lighter(108) if k.dark else k.accentText.darker(110)
    k.accentSoft = alpha(k.accent, .16 if k.dark else .12)
    if colours in _COLOURBLIND:
        for name, pair in _COLOURBLIND[colours].items():
            setattr(k, name, QColor(pair[0] if k.dark else pair[1]))
    return k


# ---------------------------------------------------------------- spacing, type, motion

S1, S2, S3, S4, S6, S8 = 4, 8, 12, 16, 24, 32          # the 4 px grid
R_CONTROL, R_CARD, R_FLOAT = 6, 10, 12                  # corner radii
H_CONTROL, H_TITLE, H_BAR, H_STATUS = 30, 42, 38, 27    # heights
SHADOW = 14                                             # room around a floating panel for its shadow

TYPES = {"Caption": (11, False), "Body": (13, False), "Strong": (13, True), "Subtitle": (15, True),
         "Title": (20, True), "Display": (30, True)}

FASTER, FAST, NORMAL, SLOW = 83, 167, 250, 333          # milliseconds (Windows 11)
EASE = {"enter": (0, 0, 0, 1), "move": (.55, .55, 0, 1), "exit": (1, 0, 1, 1)}


def eased(kind: str, t: float) -> float:
    """Where an eased transition is at even time t (0..1); kind: enter, move, exit, fade."""
    if t <= 0:
        return 0.0
    if t >= 1:
        return 1.0
    if kind not in EASE:
        return t
    x1, y1, x2, y2 = EASE[kind]

    def at(a: float, b: float, u: float) -> float:
        v = 1 - u
        return 3 * v * v * u * a + 3 * v * u * u * b + u * u * u

    lo, hi = 0.0, 1.0
    for _ in range(24):
        mid = (lo + hi) / 2
        if at(x1, x2, mid) < t:
            lo = mid
        else:
            hi = mid
    return at(y1, y2, (lo + hi) / 2)


# EG Tessel, the EG apps' own typeface: the static, hinted TTFs (not the variable fonts, which aren't hinted)
FONT_STYLES = ("Regular", "Italic", "SemiBold", "Bold")
FONT_FOLDERS = [  # where load_fonts() looks for EGTessel-<style>.ttf; the first folder that has all of them wins
    os.path.join(os.path.dirname(os.path.abspath(sys.argv[0] or ".")), "fonts"),  # next to the program
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts"),             # next to this module
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),     # the EG font family,
                 "EG font family", "fonts", "EG-Tessel", "TTF"),                                 # beside this project
]
_family: str | None = None


def load_fonts(folder: str | None = None) -> str:
    """Registers EG Tessel for this program (once; after QApplication exists) and returns the interface family:
    "EG Tessel", or "Segoe UI" when the files can't be found. Never "Segoe UI Variable": its optical sizes are slow."""
    global _family
    if _family is not None and folder is None:
        return _family
    for d in [folder] if folder else FONT_FOLDERS:
        paths = [os.path.join(d, f"EGTessel-{s}.ttf") for s in FONT_STYLES]
        if all(os.path.isfile(p) for p in paths) and all(QFontDatabase.addApplicationFont(p) >= 0 for p in paths):
            _family = "EG Tessel"
            return _family
    _family = "Segoe UI"
    return _family


def family() -> str:
    """The interface's typeface: EG Tessel, or Segoe UI without it."""
    return _family if _family is not None else load_fonts()


def font(kind: str = "Body") -> QFont:
    """A role of the type scale. The semibold weights are families of their own name ("EG Tessel SemiBold",
    "Segoe UI Semibold"), as Windows' older font menus want."""
    px, strong = TYPES.get(kind, TYPES["Body"])
    base = family()
    f = QFont((base + (" Semibold" if base == "Segoe UI" else " SemiBold")) if strong else base)
    f.setPixelSize(px)
    f.setWeight(QFont.Weight.DemiBold if strong else QFont.Weight.Normal)
    return f


# Windows gives Qt a font of its own, Segoe UI 9 pt, for some kinds of widget: lists, trees, tables and combo box lists
# (QAbstractItemView), menus, the menu bar, tooltips (QTipLabel), the status bar, message boxes, dock and MDI titles.
# Qt keeps those apart from the app's font and puts them back each time the style is set: setStyle(), the first style
# sheet, clearing the sheet. So an app that sets EG Tessel and then a style sheet still draws all of them in Segoe UI.
# keep_fonts() gives them the app's family by name, after the sheet; their sizes stay as Windows has them. The other
# names are kinds Qt can be given a font for on other versions: left alone unless they come with one of their own.
# EG Tessel's line is 2 px shorter than Segoe UI's at 12 px (14 against 16), so the rows of menus, the menu bar,
# tooltips, headers and table cells have 1 px more padding above and below than they had: each is as tall as before.
# Lists, trees and combo box lists need none: their min-height decides.
WINDOWS_FONT_KINDS = ("QAbstractItemView", "QMenu", "QMenuBar", "QTipLabel", "QStatusBar", "QMessageBox", "QDockWidgetTitle",
                      "QMdiSubWindowTitleBar", "QMenuItem", "QListView", "QHeaderView", "QComboMenuItem", "QComboLineEdit",
                      "QLabel", "QPushButton", "QCheckBox", "QRadioButton", "QToolButton", "QTabButton")


def keep_fonts(app: QApplication | None = None) -> None:
    """The app font's family (and OpenType features, such as tnum) for the kinds of widget Windows gives a font of
    their own (see WINDOWS_FONT_KINDS). apply() calls it after the style sheet, and again when Windows' settings change."""
    app = app or QApplication.instance()
    if app is None:
        return
    want = app.font()
    changed = []
    for kind in WINDOWS_FONT_KINDS:
        have = QApplication.font(kind)
        if have.families() != want.families():
            f = QFont(have)
            f.setFamilies(want.families())
            for tag in want.featureTags():
                f.setFeature(tag, want.featureValue(tag))
            app.setFont(f, kind)
            changed.append(kind)
    if changed:  # Qt tells the widgets inside windows, not windows of these kinds (menus, a list on its own): tell them
        e = QEvent(QEvent.Type.ApplicationFontChange)
        for w in app.topLevelWidgets():
            if any(w.inherits(k) for k in changed):
                QApplication.sendEvent(w, e)


class _FontKeeper(QObject):
    """Runs keep_fonts() again, once things have settled, after Windows' settings change (dark mode, colours, text):
    Qt may give those kinds Windows' fonts again. It watches QStyleHints, which Qt tells of each change and which gets
    few other events, so it costs nothing in between."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._due = False

    def eventFilter(self, o, e):
        if e.type() == QEvent.Type.ThemeChange and not self._due:
            self._due = True
            QTimer.singleShot(0, self._keep)
        return False

    def _keep(self):
        self._due = False
        keep_fonts()


_keeper: _FontKeeper | None = None


def tip(what: str, keys: str = "") -> str:
    return f"{what} ({keys})" if keys else what


def label(text: str, kind: str = "Body", role: str | None = None) -> QLabel:
    """role: "dim", "hint", "accent" or "panelTitle"."""
    lab = QLabel(text)
    lab.setFont(font(kind))
    if role:
        lab.setProperty("role", role)
    return lab


# ---------------------------------------------------------------- icons

GLYPHS = {
    "undo": 0xE7A7, "redo": 0xE7A6, "save": 0xE74E, "open": 0xE8E5, "folder": 0xE8B7, "folder_open": 0xE838,
    "folder_new": 0xE8F4, "delete": 0xE74D, "add": 0xE710, "edit": 0xE70F, "settings": 0xE713, "info": 0xE946,
    "check": 0xE73E, "zoom_in": 0xE8A3, "zoom_out": 0xE71F, "fit": 0xE9A6, "grid": 0xE80A, "play": 0xE768,
    "pause": 0xE769, "stop": 0xE71A, "close": 0xE711, "rename": 0xE8AC, "menu": 0xE700, "more": 0xE712, "down": 0xE70D,
    "up": 0xE70E, "left": 0xE76B, "right": 0xE76C, "search": 0xE721, "pin": 0xE718, "pinned": 0xE840, "eye": 0xE7B3,
    "eye_off": 0xED1A, "lock": 0xE72E, "unlock": 0xE785, "layers": 0xE81E, "game": 0xE7FC, "apps": 0xE71D, "pen": 0xE76D, "highlighter": 0xE7E6,
    "eraser": 0xE75C, "select": 0xE8B0, "image": 0xEB9F, "globe": 0xE774, "sticky": 0xE70B, "hand": 0xE7C2, "eyedropper": 0xEF3C,
    "code": 0xE943, "note": 0xE8A5, "copy": 0xE8C8, "bold": 0xE8DD, "italic": 0xE8DB, "underline": 0xE8DC,
    "align_left": 0xE8E4, "align_center": 0xE8E3, "align_right": 0xE8E2, "bullets": 0xE8FD, "terminal": 0xE756,
    "board": 0xEDC6, "monitor": 0xE7F4, "refresh": 0xE72C, "replace": 0xE8AB, "tools": 0xE90F, "palette": 0xE790,
    "book": 0xE82D, "puzzle": 0xEA86, "keyboard": 0xE765, "history": 0xE81C, "link": 0xE71B, "font": 0xE8D2,
    "home": 0xE80F, "download": 0xE896, "min": 0xE921, "max": 0xE922, "restore": 0xE923, "x": 0xE8BB,
    "warning": 0xE7BA, "error": 0xEA39, "cut": 0xE8C6, "paste": 0xE77F, "help": 0xE897, "print": 0xE749,
    "fullscreen": 0xE740, "accept": 0xE8FB, "minus": 0xE738, "sort": 0xE8CB, "moon": 0xE708, "sun": 0xE706,
    "math": 0xE8EF, "tag": 0xE8EC,
}
TINTS = ("auto", "dim", "accent", "onAccent", "good", "warn", "bad", "info")


def _icon_font(px: int) -> QFont:
    f = QFont()
    f.setFamilies(["Segoe Fluent Icons", "Segoe MDL2 Assets"])  # Windows 11, Windows 10
    # no searching other fonts for these characters (slow), no colour fringes
    f.setStyleStrategy(QFont.StyleStrategy(QFont.StyleStrategy.NoFontMerging | QFont.StyleStrategy.NoSubpixelAntialias))
    f.setPixelSize(max(1, px))
    return f


_GLYPH_PATHS: dict[tuple[str, int], tuple[QPainterPath, float, float]] = {}


def _glyph_path(ch: str, px: int) -> tuple[QPainterPath, float, float]:
    """The glyph's outline at this size, with its advance and its height (the font's ascent + descent), centred as the
    font centres it. Drawn as a shape, it's smoothed in grey on any background: drawn as text, Windows' DirectWrite gives
    it ClearType's orange and blue fringes, NoSubpixelAntialias or not."""
    key = (ch, px)
    got = _GLYPH_PATHS.get(key)
    if got is None:
        f = _icon_font(px)
        fm = QFontMetricsF(f)
        path = QPainterPath()
        path.addText(QPointF(0, fm.ascent()), f, ch)
        got = _GLYPH_PATHS[key] = (path, fm.horizontalAdvance(ch), fm.height())
    return got


def paint_icon(p: QPainter, r: QRectF, name: str, colour: QColor) -> None:
    paint_glyph(p, r, chr(GLYPHS.get(name, ord("?"))), colour, int(min(r.width(), r.height())))


def paint_glyph(p: QPainter, r: QRectF, ch: str, colour: QColor, px: int) -> None:
    """A Segoe Fluent Icons character, px tall, centred in r."""
    path, w, h = _glyph_path(ch, px)
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    # the glyph's box on whole device pixels, so its straight strokes stay sharp
    x = round((r.center().x() - w / 2) * dpr) / dpr
    y = round((r.center().y() - h / 2) * dpr) / dpr
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(x, y)
    p.fillPath(path, colour)
    p.restore()


class _GlyphEngine(QIconEngine):
    """Paints the glyph in the colour the state asks for, in whatever theme is current."""

    def __init__(self, name: str, tint: str):
        super().__init__()
        self._name, self._tint = name, tint

    def paint(self, painter, rect, mode, state):
        k = tokens()
        c = {"dim": k.text2, "accent": k.accentText, "onAccent": k.onAccent, "good": k.good, "warn": k.warn,
             "bad": k.bad, "info": k.info}.get(self._tint)
        if c is None:  # auto
            if state == QIcon.State.On:
                c = k.accentText
            elif mode in (QIcon.Mode.Active, QIcon.Mode.Selected):
                c = k.text
            else:
                c = blend(k.text, k.text2, .45)
        if mode == QIcon.Mode.Disabled:
            c = alpha(k.text3, .55)
        paint_icon(painter, QRectF(rect), self._name, c)

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm

    def clone(self):
        return _GlyphEngine(self._name, self._tint)


def icon(name: str, tint: str = "auto") -> QIcon:
    return QIcon(_GlyphEngine(name, tint))


def icon_button(name: str, tooltip: str = "", size: int = 16, checkable: bool = False, parent: QWidget | None = None) -> QToolButton:
    b = QToolButton(parent)
    b.setIcon(icon(name))
    b.setIconSize(QSize(size, size))
    b.setFixedSize(max(30, size + 14), max(30, size + 14))
    b.setToolTip(tooltip)
    b.setAccessibleName(tooltip.split(" (")[0] if tooltip else name)
    b.setCheckable(checkable)
    b.setAutoRaise(True)
    return b


def set_button_icon(b: QToolButton, name: str, tint: str = "auto") -> None:
    b.setIcon(icon(name, tint))


# ---------------------------------------------------------------- style sheet

STYLESHEET = """
* { outline: none; }
QMainWindow, QDialog { background: @window; }
QWidget { color: @text; }
QToolTip { background: @raised; color: @text; border: none; padding: 6px 8px; }
QMenuBar { background: @window; border: none; padding: 1px 6px; }
QMenuBar::item { padding: 5px 10px; background: transparent; border-radius: 5px; color: @text2; }
QMenuBar::item:selected { background: @hover; color: @text; }
QMenu { background: @raised; border: none; padding: 5px; }
QMenu::item { padding: 7px 28px 7px 12px; border-radius: 5px; margin: 0 1px; }
QMenu::item:selected { background: @accentSoft; color: @text; }
QMenu::item:disabled { color: @text3; background: transparent; }
QMenu::separator { height: 1px; background: @line; margin: 5px 6px; }
QMenu::icon { padding-left: 8px; }
QToolButton { border: none; border-radius: 6px; padding: 0; background: transparent; }
QToolButton:hover { background: @hover; }
QToolButton:pressed { background: @pressed; }
QToolButton:checked { background: @accentSoft; color: @accentText; }
QToolButton:disabled { color: @text3; }
QToolButton:focus { border: 1px solid @accent; }
QToolButton::menu-indicator { image: none; width: 0; }
QToolButton[kind="text"] { padding: 4px 10px; color: @text2; }
QToolButton[kind="text"]:hover { color: @text; }
QToolButton[kind="text"]:checked { color: @accentText; }
QPushButton { background: @raised; border: 1px solid @border; border-radius: 6px; padding: 5px 14px; min-height: 18px; }
QPushButton:hover { background: @raisedHover; }
QPushButton:pressed { background: @raised; color: @text2; }
QPushButton:focus { border-color: @accent; }
QPushButton[accent="true"] { background: @accent; color: @onAccent; border: 1px solid @accent; font-weight: 600; }
QPushButton[accent="true"]:hover { background: @accentHover; border-color: @accentHover; }
QPushButton[accent="true"]:disabled { background: @raised; color: @text3; border-color: @border; }
QPushButton[kind="ghost"] { background: transparent; border-color: transparent; color: @text2; }
QPushButton[kind="ghost"]:hover { background: @hover; color: @text; }
QPushButton[kind="link"] { background: transparent; border: none; color: @accentText; padding: 2px 0; text-align: left; }
QPushButton[kind="link"]:hover { text-decoration: underline; }
QPushButton:disabled { color: @text3; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background: @field; border: 1px solid @border; border-radius: 6px; padding: 4px 8px;
    selection-background-color: @selection; selection-color: @text;
}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover { border-color: @borderHover; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QComboBox:on { border-color: @accent; }
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled { color: @text3; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url(@img_down); width: 10px; height: 10px; }
QComboBox QAbstractItemView { background: @raised; border: none; padding: 4px; outline: none; selection-background-color: @accentSoft; selection-color: @text; }
QComboBox QAbstractItemView::item { min-height: 26px; border-radius: 5px; padding: 0 8px; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button { width: 0; border: none; }
QSlider::groove:horizontal { height: 4px; background: @track; border-radius: 2px; }
QSlider::sub-page:horizontal { background: @accent; border-radius: 2px; }
QSlider::handle:horizontal { background: @knob; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QSlider::handle:horizontal:hover { background: @knobHover; }
QSplitter::handle { background: @line; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }
QSplitter::handle:hover { background: @accent; }
QScrollBar:horizontal { height: 12px; background: transparent; margin: 0; }
QScrollBar:vertical { width: 12px; background: transparent; margin: 0; }
QScrollBar::handle { background: @scroll; border-radius: 3px; min-width: 28px; min-height: 28px; margin: 3px; }
QScrollBar::handle:hover { background: @scrollHover; border-radius: 4px; margin: 2px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QAbstractScrollArea::corner { background: transparent; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid @border; border-radius: 4px; background: @field; }
QCheckBox::indicator:hover { border-color: @accent; }
QCheckBox::indicator:checked { background: @accent; border: 1px solid @accent; image: url(@img_check); }
QLabel { background: transparent; }
QLabel[role="dim"], QLabel[role="panelTitle"] { color: @text2; }
QLabel[role="hint"] { color: @text3; }
QLabel[role="accent"] { color: @accentText; }
QLabel[role="good"] { color: @good; }
QLabel[role="warn"] { color: @warn; }
QLabel[role="bad"] { color: @bad; }
QLabel[role="info"] { color: @info; }
QTreeView, QListView { background: transparent; border: none; outline: none; }
QTreeView::item, QListView::item { min-height: 26px; border-radius: 5px; padding-left: 2px; color: @text; }
QListView::item:hover { background: @hover; }
QListView::item:selected { background: @accentSoft; color: @text; }
QTableView { background: @editor; alternate-background-color: @panel; color: @text; border: none; outline: none; gridline-color: @line; selection-background-color: @accentSoft; selection-color: @text; }
QTableView::item { padding: 3px 6px; }
QHeaderView { background: @panel; border: none; }
QHeaderView::section { background: @panel; color: @text2; border: none; border-right: 1px solid @line; border-bottom: 1px solid @line; padding: 6px 8px; }
QTabBar::tab { background: transparent; color: @text2; padding: 0 10px; margin: 6px 2px 5px 2px; height: 31px; border-radius: 7px; }
QTabBar::tab:hover { background: @hover; color: @text; }
QTabBar::tab:selected { background: @tabActive; color: @text; }
QScrollArea { background: transparent; border: none; }
QStatusBar { background: @window; color: @text2; border-top: 1px solid @line; }
QStatusBar::item { border: none; }
QFrame#vline { background: @line; max-width: 1px; min-width: 1px; margin: 7px 4px; border: none; }
QFrame#hline { background: @line; max-height: 1px; min-height: 1px; border: none; }
QFrame#card { background: @panel; border: 1px solid @line; border-radius: 10px; }
QWidget#sidebar { background: @panel; }
QWidget#toolBar { background: @editor; border-bottom: 1px solid @line; }
QToolButton#chip { background: @raised; color: @text2; border: 1px solid @border; border-radius: 11px; padding: 1px 9px; }
QToolButton#chip:checked { background: @accentSoft; color: @accentText; border-color: @accent; }
"""

_HIGH_CONTRAST_EXTRA = ("QMenu, QToolTip { border: 1px solid @border; } QToolButton:hover { border: 1px solid @border; }"
                        " QToolButton:checked { border: 1px solid @accent; } QMenu::item:selected { border: 1px solid @accent; }"
                        " QPushButton { border: 1px solid @border; } QListView::item:selected { border: 1px solid @accent; }"
                        " QScrollBar::handle { background: @border; } QSlider::groove:horizontal { background: @border; }")


class _Notifier(QObject):
    changed = Signal()


notifier = _Notifier()
_tokens = build()
_current = {"theme": "dark", "accent": "orange", "colours": ""}


def tokens() -> Tokens:
    return _tokens


def _images(k: Tokens) -> dict[str, str]:
    """The combo box arrow and the check mark, drawn for this theme (style sheets can only show pictures)."""
    folder = os.path.join(tempfile.gettempdir(), "eg_theme")
    os.makedirs(folder, exist_ok=True)
    out = {}
    for name in ("down", "check"):
        colour = k.text2 if name == "down" else k.onAccent
        path = os.path.join(folder, f"{name}-{colour.name()[1:]}.png").replace("\\", "/")
        if not os.path.exists(path):
            pm = QPixmap(40, 40)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if name == "down":
                p.drawPolyline([QPointF(8, 14), QPointF(20, 26), QPointF(32, 14)])
            else:
                p.drawPolyline([QPointF(8, 21), QPointF(16, 29), QPointF(32, 11)])
            p.end()
            pm.save(path)
        out[name] = path
    return out


def style_sheet(k: Tokens, high_contrast: bool = False) -> str:
    img = _images(k)
    v = {
        "@window": k.window, "@panel": k.panel, "@raisedHover": blend(k.raised, k.text, .07), "@raised": k.raised,
        "@editor": k.editor, "@field": k.field, "@line": k.line, "@borderHover": blend(k.border, k.text, .18),
        "@border": k.border, "@text2": k.text2, "@text3": k.text3, "@text": k.text, "@accentSoft": k.accentSoft,
        "@accentHover": k.accentHover, "@accentText": k.accentText, "@accent": k.accent, "@onAccent": k.onAccent,
        "@hover": k.hover, "@pressed": k.pressed,
        "@tabActive": blend(k.window, QColor("white"), .085) if k.dark else QColor("white"),
        "@selection": blend(k.field, k.accent, .42 if k.dark else .3), "@track": blend(k.panel, k.text, .16),
        "@knobHover": QColor("white") if k.dark else k.accentHover, "@knob": QColor("#e6e6ea") if k.dark else k.accent,
        "@scrollHover": alpha(k.text, .34), "@scroll": alpha(k.text, .18),
        "@good": k.good, "@warn": k.warn, "@bad": k.bad, "@info": k.info,
    }
    css = STYLESHEET + (_HIGH_CONTRAST_EXTRA if high_contrast else "")
    css = css.replace("@img_down", img["down"]).replace("@img_check", img["check"])
    for name in sorted(v, key=len, reverse=True):  # @text2 before @text
        c = v[name]
        css = css.replace(name, c.name() if c.alpha() == 255 else f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha()})")
    return css


def palette(k: Tokens) -> QPalette:
    pal = QPalette()
    R = QPalette.ColorRole
    for role, c in ((R.Window, k.window), (R.WindowText, k.text), (R.Base, k.editor), (R.AlternateBase, k.panel),
                    (R.ToolTipBase, k.raised), (R.ToolTipText, k.text), (R.Text, k.text), (R.Button, k.raised),
                    (R.ButtonText, k.text), (R.BrightText, QColor("white")), (R.Link, k.info),
                    (R.Highlight, blend(k.editor, k.accent, .42 if k.dark else .3)), (R.HighlightedText, k.text),
                    (R.PlaceholderText, k.text3), (R.Accent, k.accent)):
        pal.setColor(role, c)
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, k.text3)
    return pal


def windows_high_contrast() -> bool:
    """Whether Windows' contrast theme is on."""
    if sys.platform != "win32":
        return False

    class HIGHCONTRAST(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint), ("lpszDefaultScheme", ctypes.c_wchar_p)]

    hc = HIGHCONTRAST(ctypes.sizeof(HIGHCONTRAST), 0, None)
    ok = ctypes.windll.user32.SystemParametersInfoW(0x0042, ctypes.sizeof(hc), ctypes.byref(hc), 0)  # SPI_GETHIGHCONTRAST
    return bool(ok and hc.dwFlags & 1)


def animations_allowed() -> bool:
    """Windows' "Animation effects" setting."""
    if sys.platform != "win32":
        return True
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


def apply(app: QApplication, theme: str | None = None, accent: str | None = None, colours: str | None = None,
          follow_contrast: bool = True) -> Tokens:
    """Sets style, font, palette and style sheet; call again to switch live. Returns the tokens."""
    global _tokens
    if theme is not None:
        _current["theme"] = theme
    if accent is not None:
        _current["accent"] = accent
    if colours is not None:
        _current["colours"] = colours
    theme_id = _current["theme"]
    high = theme_id.startswith("contrast")
    if follow_contrast and not high and windows_high_contrast():
        theme_id, high = "contrast" if theme_id != "light" else "contrast_light", True
    _tokens = build(theme_id, _current["accent"], _current["colours"])
    app.setStyle("Fusion")
    app.setStyleSheet("")  # with a sheet set, a new font makes list rows forget their heights
    app.setFont(font("Body"))
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark if _tokens.dark else Qt.ColorScheme.Light)
    app.setPalette(palette(_tokens))
    app.setStyleSheet(style_sheet(_tokens, high))
    keep_fonts(app)  # after the sheet, which gives lists, menus and tooltips Windows' own font again
    global _keeper
    if _keeper is None:
        _keeper = _FontKeeper(app)
        app.styleHints().installEventFilter(_keeper)
    notifier.changed.emit()
    return _tokens


# ---------------------------------------------------------------- Windows: caption colour and rounded pop-ups

def set_caption_colour(w: QWidget, colour: QColor | None = None) -> None:
    """Colours a window's title bar (Windows 11) and makes it dark in dark themes."""
    if sys.platform != "win32":
        return
    k, hwnd = tokens(), int(w.winId())
    c = colour or k.panel
    dark = ctypes.c_int(1 if k.dark else 0)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)       # DWMWA_USE_IMMERSIVE_DARK_MODE
    ref = ctypes.c_uint(c.red() | c.green() << 8 | c.blue() << 16)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(ref), 4)        # DWMWA_CAPTION_COLOR


def round_popup(w: QWidget, small: bool = False) -> None:
    """Windows 11's rounded corners and the theme's border colour for a menu or pop-up window."""
    if sys.platform != "win32":
        return
    k, hwnd = tokens(), int(w.winId())
    pref = ctypes.c_int(3 if small else 2)                                             # ROUNDSMALL / ROUND
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)       # DWMWA_WINDOW_CORNER_PREFERENCE
    ref = ctypes.c_uint(k.border.red() | k.border.green() << 8 | k.border.blue() << 16)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(ref), 4)        # DWMWA_BORDER_COLOR


# ---------------------------------------------------------------- a floating panel

class FloatingPanel(QWidget):
    """A rounded, bordered bar with a soft shadow, floating over a canvas. Put content into .body.

    Its geometry includes SHADOW pixels on every side: place it with
    panel.setGeometry(x - SHADOW, y - (SHADOW - 4), w + 2 * SHADOW, h + 2 * SHADOW).
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.body = QWidget(self)
        notifier.changed.connect(self.update)

    def resizeEvent(self, e):
        self.body.setGeometry(self.rect().adjusted(SHADOW, SHADOW - 4, -SHADOW, -SHADOW - 4))

    def paintEvent(self, e):
        k = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.body.geometry()).adjusted(-.5, -.5, .5, .5)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(SHADOW - 2, 0, -2):  # a soft shadow from a few widening outlines
            c = QColor(k.shadow)
            c.setAlphaF(k.shadow.alphaF() * .11 * (1 - i / SHADOW))
            p.setBrush(c)
            p.drawRoundedRect(r.adjusted(-i, -i + 4, i, i + 3).intersected(QRectF(self.rect())), R_FLOAT + i, R_FLOAT + i)
        p.setBrush(k.raised)
        p.setPen(QPen(k.border, 1))
        p.drawRoundedRect(r, R_FLOAT, R_FLOAT)
