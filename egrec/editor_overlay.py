"""Over the clip editor's picture, where and as big as the save will have them: the boxes that hide parts of it, the
free crop, the two parts of a split layout (each box dragged to move it, a corner or an edge to size it, clicked to
choose it), the picture put on top, the controller's command history, and the words on the video (titles, captions
word by word), drawn as libass draws them in the saved file.

It only takes the mouse while something is being placed (mode "hide", "crop", "split" or "text"); otherwise clicks
go to the player."""
from __future__ import annotations

import struct

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QRawFont
from PySide6.QtWidgets import QWidget

from . import eg_theme as theme
from .i18n import tr

HANDLE = 10                 # a corner's or an edge's grip, in pixels
MIN = 0.03                  # a box's smallest side, as a share of the picture
CORNERS = (0, 1, 2, 3)      # top left, top right, bottom left, bottom right
SAFE = (0.06, 0.1, 0.84, 0.76)  # an upright video: where the apps' own buttons and words don't go (left, top, right, bottom)
_ratio: dict[tuple, float] = {}
FONT = "EG Tessel"


def text_font(px: float, family: str = "", bold: bool = True) -> QFont:
    """The font as libass sizes it: its letters' height (ascent and descent) px pixels, not its em. family "":
    Hindsight's own."""
    family = family or FONT
    key = (family, bold)
    if key not in _ratio:
        f = QFont(family)
        f.setBold(bold)
        f.setPixelSize(100)
        _ratio[key] = max(0.3, min(3.0, _em_share(f)))
    f = QFont(family)
    f.setBold(bold)
    f.setPixelSize(max(1, round(px / _ratio[key])))
    return f


def _em_share(f: QFont) -> float:
    """The height libass makes a font's size (as VSFilter: the OS/2 table's Windows ascent and descent), over its em
    (f at 100 pixels). Qt's own ascent and descent, which are the same for most fonts, when the table can't be read:
    for some (Gabriola) they're half of it, and their words would show twice as big as they're saved."""
    try:
        raw = QRawFont.fromFont(f)
        os2, head = bytes(raw.fontTable("OS/2")), bytes(raw.fontTable("head"))
        if len(os2) >= 78 and len(head) >= 20:
            em = struct.unpack(">H", head[18:20])[0]
            up, down = struct.unpack(">HH", os2[74:78])
            if em and up + down:
                return (up + down) / em
    except Exception:
        pass
    fm = QFontMetricsF(f)
    return (fm.ascent() + fm.descent()) / 100.0


def wrap(text: str, size: float, aspect: float, family: str = "", bold: bool = True) -> tuple:
    """Words broken into lines that fit 92 % of a video of this shape (width over height), at a size that's a share of
    its shorter side; the same lines the saved file has."""
    W = 1000.0 * max(1.0, aspect)
    fm = QFontMetricsF(text_font(size * 1000.0, family, bold))
    room = W * 0.92
    lines, cur = [], ""
    for w in str(text).split():
        t = f"{cur} {w}" if cur else w
        if cur and fm.horizontalAdvance(t) > room:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return tuple(lines)


def moving(move: str, age: float, length: float) -> tuple[float, float, float]:
    """How a title moves in (and out), as the saved file has it: (how solid 0…1, its scale, how far below where it
    ends up, as a share of the height)."""
    ms, a = max(0.0, length) * 1000, age * 1000
    left = (length - age) * 1000
    if move == "fade":
        f = min(250, ms // 3) or 1
        return max(0.0, min(1.0, a / f, left / f)), 1.0, 0.0
    if move == "pop":
        p1, p2, f = min(150, ms // 3) or 1, min(250, ms // 2) or 1, min(100, ms // 4) or 1
        k = 0.4 + 0.7 * a / p1 if a < p1 else 1.1 - 0.1 * (a - p1) / max(1, p2 - p1) if a < p2 else 1.0
        return max(0.0, min(1.0, a / f)), k, 0.0
    if move == "slide":
        d, fi, fo = min(300, ms // 2) or 1, min(200, ms // 3) or 1, min(150, ms // 3) or 1
        return max(0.0, min(1.0, a / fi, left / fo)), 1.0, 0.06 * (1 - min(1.0, a / d))
    return 1.0, 1.0, 0.0
EDGES = (4, 5, 6, 7)        # left, right, top, bottom


def draw_title(p: QPainter, r: QRectF, d: dict) -> QRectF | None:
    """A title as libass draws it in the saved file (emoji in colour, as the layer of pictures draws them): its
    middle at (x, y) of the picture r, coming in as chosen at its age. Returns where it is (None: nothing drawn)."""
    from .pic_layer import draw_line, line_width
    side = min(r.width(), r.height())
    fs = max(4.0, float(d.get("size", 0.07)) * side)
    alpha, scale, below = moving(d.get("move", "none"), float(d.get("age", 9.0)), float(d.get("length", 9.0)))
    if alpha <= 0.01:
        return None
    lines = [x for x in (d.get("lines") or (d.get("text", ""),)) if str(x).strip()]
    if not lines:
        return None
    f = text_font(fs, d.get("font") or "", bool(d.get("bold", True)))
    fm = QFontMetricsF(f)
    lh = fm.ascent() + fm.descent()
    cx, cy = r.left() + float(d.get("x", 0.5)) * r.width(), r.top() + (float(d.get("y", 0.5)) + below) * r.height()
    colour = QColor(d.get("colour", "#FFFFFF"))
    edge = QColor(255, 255, 255) if _dark(colour) else QColor(0, 0, 0)
    look = d.get("look", "outline")
    top = cy - lh * len(lines) / 2
    p.save()
    p.setOpacity(alpha)
    p.translate(cx, cy)
    p.scale(scale, scale)
    p.translate(-cx, -cy)
    rect = QRectF()
    for n, line in enumerate(lines):
        w = line_width(fm, line)
        x, base = cx - w / 2, top + n * lh + fm.ascent()
        rect = rect.united(QRectF(x, top + n * lh, w, lh))
        outline = shadow = None
        if look == "box":
            b = fs * 0.22
            p.fillRect(QRectF(x - b, top + n * lh - b, w + 2 * b, lh + 2 * b), QColor(0, 0, 0, 175))
        elif look == "shadow":
            c = QColor(edge)
            c.setAlpha(207)
            shadow = (c, fs * 0.07, fs * 0.07)
        elif look == "outline":
            outline = (edge, fs * 0.18)
        draw_line(p, x, base, f, line, colour, outline, shadow)
    p.restore()
    return rect


def draw_words(p: QPainter, r: QRectF, d: dict):
    """Captions word by word, the word being said in colour, as the saved file has them."""
    from .pic_layer import draw_line, line_width
    side = min(r.width(), r.height())
    fs = max(4.0, float(d.get("size", 0.085)) * side)
    f = text_font(fs, d.get("font") or "")
    fm = QFontMetricsF(f)
    words = list(d.get("words") or [])
    k = int(d.get("k", -1))
    gap = fm.horizontalAdvance(" ")
    w = sum(line_width(fm, x) for x in words) + gap * max(0, len(words) - 1)
    cx, cy = r.left() + r.width() / 2, r.top() + float(d.get("y", 0.7)) * r.height()
    x0, base = cx - w / 2, cy - (fm.ascent() + fm.descent()) / 2 + fm.ascent()
    age = float(d.get("age", 9.0))
    scale = 0.85 + 0.15 * min(1.0, age / 0.09) if k == 0 else 1.0
    p.save()
    p.translate(cx, cy)
    p.scale(scale, scale)
    p.translate(-cx, -cy)
    x = x0
    hi = QColor(d.get("colour", "#FFD400"))
    for i, word in enumerate(words):
        x += draw_line(p, x, base, f, word, hi if i == k else QColor(255, 255, 255), (QColor(0, 0, 0), fs * 0.2),
                       (QColor(0, 0, 0, 191), fs * 0.05, fs * 0.05)) + gap
    p.restore()


class PictureOverlay(QWidget):
    changed = Signal()                      # a box moved or sized (on letting go)
    chosen = Signal(int)                    # a box clicked: its number

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.aspect = 16 / 9                # the picture's shape as shown (cropped or not)
        self.mode = ""                      # what's being placed: "" | "hide" | "crop" | "split"
        self.boxes: list[list] = []         # parts hidden: [x, y, w, h, style], shares of the picture
        self.current = -1                   # the hidden part chosen
        self.crop_box = [0.0, 0.0, 1.0, 1.0]    # the free crop, shares of the picture
        self.crop_lock = 0.0                # its shape held (width over height, in pixels), 0 any
        self.crop_label = ""                # its size in pixels, shown under it
        self.split_boxes = [[0.0, 0.0, 0.3, 0.3], [0.2, 0.2, 0.6, 0.6]]     # top part, bottom part
        self.split_locks = [16 / 9, 16 / 9]                                 # each one's shape (its slot's)
        self.split_current = 1
        self.logo: QPixmap | None = None
        self.logo_where, self.logo_size, self.logo_opacity = "br", 0.15, 0.9
        self.inputs = None                  # the command history: (lines, kind, padview.Style, padview.Look)
        self.pics: list[dict] = []          # every picture of your own (the editor's): placed in mode "pics"
        self.pic_current = -1
        self.pics_shown: list[dict] = []    # the pictures drawn now: their keys, and "i", "age", "length"
        self._pic_rects: list = []          # (picture, where it's drawn), for the mouse
        self.titles: list[dict] = []        # every title (the editor's own): placed in mode "text"
        self.title_current = -1
        self.shown: list[dict] = []         # the titles drawn now: the title's keys, and "i", "age", "length"
        self.words_now: dict | None = None  # captions word by word: "words", "k", "size", "y", "colour", "age"
        self.safe = False                   # an upright video being placed: where the apps' buttons are
        self._title_rects: list = []        # (title, where it's drawn), for the mouse
        self.flash: tuple | None = None     # a cut's flash or dip now: (QColor, how solid 0…1)
        self.bar: tuple | None = None       # the bar that fills as it plays: (colour, how full 0…1)
        self._drag = None                   # (handle: "move" | 0…7, box number, start point, box as it was)
        self.set_mode("")
        self.setGeometry(view.rect())
        view.installEventFilter(self)

    def eventFilter(self, obj, e):
        if obj is self.view and e.type() == e.Type.Resize:
            self.setGeometry(self.view.rect())
            self.raise_()
        return False

    # ---------------------------------------------------------------- what's shown
    @property
    def editing(self) -> bool:
        return bool(self.mode)

    def set_mode(self, mode: str):
        self.mode = mode
        self._drag = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not mode)
        if not mode:
            self.unsetCursor()
        self.update()

    def set_editing(self, on: bool):
        """The hidden parts being placed (Hide parts open), or not: another mode under way is left alone."""
        if on:
            self.set_mode("hide")
        elif self.mode == "hide":
            self.set_mode("")

    def set_logo(self, pix: QPixmap | None, where: str = "br", size: float = 0.15, opacity: float = 0.9):
        self.logo, self.logo_where, self.logo_size, self.logo_opacity = pix, where, size, opacity
        self.update()

    def set_inputs(self, inputs):
        self.inputs = inputs
        self.update()

    def set_bar(self, bar):
        if bar != self.bar:
            self.bar = bar
            self.update()

    def set_flash(self, flash):
        if flash != self.flash:
            self.flash = flash
            self.update()

    def set_words(self, shown: list[dict], words: dict | None):
        if shown != self.shown or words != self.words_now:
            self.shown, self.words_now = shown, words
            self.update()

    def set_pics(self, shown: list[dict]):
        if shown != self.pics_shown:
            self.pics_shown = shown
            self.update()

    def picture_rect(self) -> QRectF:
        """Where the picture is in the view (it keeps its shape: bars at the sides or above and below)."""
        w, h = max(1, self.width()), max(1, self.height())
        if self.aspect > w / h:
            ph = w / self.aspect
            return QRectF(0, (h - ph) / 2, w, ph)
        pw = h * self.aspect
        return QRectF((w - pw) / 2, 0, pw, h)

    def _box_rect(self, b) -> QRectF:
        r = self.picture_rect()
        return QRectF(r.left() + b[0] * r.width(), r.top() + b[1] * r.height(), b[2] * r.width(), b[3] * r.height())

    # ---------------------------------------------------------------- the boxes of the mode
    def _editables(self) -> list:
        return self.boxes if self.mode == "hide" else [self.crop_box] if self.mode == "crop" else \
            self.split_boxes if self.mode == "split" else []

    def _chosen(self) -> int:
        return self.current if self.mode == "hide" else 0 if self.mode == "crop" else \
            self.split_current if self.mode == "split" else -1

    def _lock(self, i: int) -> float:
        """Box i's shape held, as width over height in shares of the picture (0: any)."""
        px = self.crop_lock if self.mode == "crop" else self.split_locks[i] if self.mode == "split" else 0.0
        return px / max(1e-6, self.aspect) if px > 0 else 0.0

    def _handles(self, i: int) -> tuple:
        return CORNERS if self.mode == "split" else CORNERS + EDGES

    @staticmethod
    def _points(br: QRectF) -> list[QPointF]:
        """Where each handle is: the corners, then the middle of each edge."""
        return [br.topLeft(), br.topRight(), br.bottomLeft(), br.bottomRight(),
                QPointF(br.left(), br.center().y()), QPointF(br.right(), br.center().y()),
                QPointF(br.center().x(), br.top()), QPointF(br.center().x(), br.bottom())]

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = theme.tokens()
        r = self.picture_rect()
        if self.flash is not None and self.flash[1] > 0.01 and self.mode not in ("crop", "split", "hide"):
            c = QColor(self.flash[0])
            c.setAlphaF(min(1.0, self.flash[1]))
            p.fillRect(r, c)
        if self.logo is not None and not self.logo.isNull() and self.mode not in ("crop", "split"):
            lw = max(8.0, r.width() * self.logo_size)
            lh = lw * self.logo.height() / max(1, self.logo.width())
            m = min(r.width(), r.height()) * 0.04
            x = r.left() + m if self.logo_where in ("tl", "bl") else r.right() - m - lw
            y = r.top() + m if self.logo_where in ("tl", "tr") else r.bottom() - m - lh
            p.setOpacity(self.logo_opacity)
            p.drawPixmap(QRectF(x, y, lw, lh), self.logo, QRectF(self.logo.rect()))
            p.setOpacity(1.0)
        if self.inputs is not None and self.mode not in ("crop", "split"):
            from . import padview
            lines, kind, st, look = self.inputs
            g = padview.geometry(r.width(), r.height(), st)
            p.save()
            padview.draw(p, r.left() + g["x"], r.top() + g["y"], g, lines, look, st, kind)
            p.restore()
        self._title_rects = []
        self._pic_rects = []
        if self.mode not in ("crop", "split", "hide"):          # pictures of your own, under the words
            from .pic_layer import draw_sticker
            for d in self.pics_shown:
                br = draw_sticker(p, r, d)
                if br is not None and "i" in d:
                    self._pic_rects.append((d["i"], br))
        if self.bar is not None and self.mode not in ("crop", "split", "hide"):
            bh = max(2.0, r.height() * 0.008)
            c = QColor(self.bar[0])
            c.setAlphaF(0.95)
            p.fillRect(QRectF(r.left(), r.bottom() - bh, max(1.0, r.width() * min(1.0, self.bar[1])), bh), c)
        if self.mode not in ("crop", "split", "hide"):
            for d in self.shown:
                self._draw_title(p, r, d)
            if self.words_now:
                self._draw_words(p, r, self.words_now)
        if self.mode == "pics":
            for i, br in self._pic_rects:
                pen = QPen(k.accent if i == self.pic_current else QColor(255, 255, 255, 170), 1.5)
                pen.setStyle(Qt.PenStyle.SolidLine if i == self.pic_current else Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(br.adjusted(-3, -3, 3, 3))
                if i == self.pic_current:                   # a corner to drag: bigger or smaller
                    p.setPen(QPen(QColor(0, 0, 0, 160), 1))
                    p.setBrush(k.accent)
                    c = br.bottomRight() + QPointF(3, 3)
                    p.drawRect(QRectF(c.x() - HANDLE / 2, c.y() - HANDLE / 2, HANDLE, HANDLE))
            return
        if self.mode == "text":
            if self.safe:
                g = QRectF(r.left() + SAFE[0] * r.width(), r.top() + SAFE[1] * r.height(),
                           (SAFE[2] - SAFE[0]) * r.width(), (SAFE[3] - SAFE[1]) * r.height())
                pen = QPen(QColor(255, 255, 255, 120), 1)
                pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(g)
                self._tag(p, QRectF(g.left(), g.bottom() - 2, g.width(), 0), tr("Clear of the apps' buttons"), False,
                          below=True)
            for i, br in self._title_rects:
                pen = QPen(k.accent if i == self.title_current else QColor(255, 255, 255, 170), 1.5)
                pen.setStyle(Qt.PenStyle.SolidLine if i == self.title_current else Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(br.adjusted(-4, -4, 4, 4))
            return
        if not self.mode:
            return
        boxes = self._editables()
        chosen = self._chosen()
        if self.mode in ("crop", "split"):             # what isn't kept, darker
            outside = QPainterPath()
            outside.addRect(r)
            for b in boxes:
                inner = QPainterPath()
                inner.addRect(self._box_rect(b))
                outside = outside.subtracted(inner)
            p.fillPath(outside, QColor(0, 0, 0, 150))
        for i, b in enumerate(boxes):
            br = self._box_rect(b)
            sel = i == chosen
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 160), 3))
            p.drawRect(br)
            pen = QPen(k.accent if sel else QColor(255, 255, 255, 220), 1.5)
            pen.setStyle(Qt.PenStyle.SolidLine if sel or self.mode != "hide" else Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(br)
            if self.mode == "crop":                     # thirds, to line things up
                p.setPen(QPen(QColor(255, 255, 255, 70), 1))
                for f in (1 / 3, 2 / 3):
                    p.drawLine(QPointF(br.left() + br.width() * f, br.top()), QPointF(br.left() + br.width() * f, br.bottom()))
                    p.drawLine(QPointF(br.left(), br.top() + br.height() * f), QPointF(br.right(), br.top() + br.height() * f))
            if self.mode == "split":
                self._tag(p, br, tr("Top") if i == 0 else tr("Bottom"), sel)
            if sel or self.mode == "crop":
                p.setPen(QPen(QColor(0, 0, 0, 160), 1))
                p.setBrush(k.accent)
                pts = self._points(br)
                for h in self._handles(i):
                    c = pts[h]
                    p.drawRect(QRectF(c.x() - HANDLE / 2, c.y() - HANDLE / 2, HANDLE, HANDLE))
        if self.mode == "crop" and self.crop_label and boxes:
            self._tag(p, self._box_rect(boxes[0]), self.crop_label, True, below=True)

    # ---------------------------------------------------------------- words, as libass draws them
    def _draw_title(self, p: QPainter, r: QRectF, d: dict):
        rect = draw_title(p, r, d)
        if rect is not None and "i" in d:
            self._title_rects.append((d["i"], rect))

    def _draw_words(self, p: QPainter, r: QRectF, d: dict):
        draw_words(p, r, d)

    def _tag(self, p: QPainter, br: QRectF, text: str, sel: bool, below: bool = False):
        """A small label on a box: its name, or its size under it."""
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setBold(True)
        p.setFont(f)
        fm = p.fontMetrics()
        tw, th = fm.horizontalAdvance(text) + 12, fm.height() + 4
        x = br.center().x() - tw / 2 if below else br.left() + 6
        y = min(br.bottom() + 6, self.height() - th - 2) if below else br.top() + 6
        box = QRectF(x, y, tw, th)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.tokens().accent if sel else QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(QColor(23, 18, 15) if sel else QColor(255, 255, 255))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    # ---------------------------------------------------------------- moving and sizing
    def _hit(self, pos: QPointF):
        """("handle", box, which) | ("move", box) | None, the chosen box first."""
        boxes = self._editables()
        chosen = self._chosen()
        order = ([chosen] if 0 <= chosen < len(boxes) else []) + \
            [i for i in range(len(boxes) - 1, -1, -1) if i != chosen]
        for i in order:
            br = self._box_rect(boxes[i])
            if i == chosen or self.mode == "crop":
                pts = self._points(br)
                for h in self._handles(i):
                    if abs(pos.x() - pts[h].x()) <= HANDLE and abs(pos.y() - pts[h].y()) <= HANDLE:
                        return ("handle", i, h)
            if br.contains(pos):
                return ("move", i)
        return None

    def _pic_hit(self, pos: QPointF) -> tuple[int, bool]:
        """(the picture under the pointer or -1, on its corner to size it)."""
        for i, br in reversed(self._pic_rects):
            c = br.bottomRight() + QPointF(3, 3)
            if i == self.pic_current and abs(pos.x() - c.x()) <= HANDLE and abs(pos.y() - c.y()) <= HANDLE:
                return i, True
            if br.adjusted(-4, -4, 4, 4).contains(pos):
                return i, False
        return -1, False

    def _title_hit(self, pos: QPointF) -> int:
        for i, br in reversed(self._title_rects):
            if br.adjusted(-6, -6, 6, 6).contains(pos):
                return i
        return -1

    def mousePressEvent(self, e):
        if self.mode == "pics":
            i, corner = self._pic_hit(e.position())
            if i < 0 or e.button() != Qt.MouseButton.LeftButton or i >= len(self.pics):
                e.ignore()
                return
            if i != self.pic_current:
                self.pic_current = i
                self.chosen.emit(i)
            d = self.pics[i]
            rect = next((br for j, br in self._pic_rects if j == i), QRectF())
            self._drag = ("pic_size" if corner else "pic", i, e.position(),
                          [float(d.get("x", 0.5)), float(d.get("y", 0.5)), float(d.get("size", 0.3)), rect])
            self.update()
            return
        if self.mode == "text":
            i = self._title_hit(e.position())
            if i < 0 or e.button() != Qt.MouseButton.LeftButton or i >= len(self.titles):
                e.ignore()
                return
            if i != self.title_current:
                self.title_current = i
                self.chosen.emit(i)
            t = self.titles[i]
            self._drag = ("title", i, e.position(), [float(t.get("x", 0.5)), float(t.get("y", 0.5))])
            self.update()
            return
        hit = self._hit(e.position())
        if hit is None or e.button() != Qt.MouseButton.LeftButton:
            e.ignore()                                  # the player's: play or pause
            return
        i = hit[1]
        if self.mode == "hide" and i != self.current:
            self.current = i
            self.chosen.emit(i)
        elif self.mode == "split" and i != self.split_current:
            self.split_current = i
            self.chosen.emit(i)
        self._drag = (hit[0] if hit[0] == "move" else hit[2], i, e.position(), list(self._editables()[i]))
        self.update()

    def mouseMoveEvent(self, e):
        if self._drag is not None and self._drag[0] in ("pic", "pic_size"):
            what, i, start, was = self._drag
            r = self.picture_rect()
            d = self.pics[i]
            dx, dy = e.position().x() - start.x(), e.position().y() - start.y()
            if what == "pic":
                d["x"] = round(min(1.0, max(0.0, was[0] + dx / max(1.0, r.width()))), 4)
                d["y"] = round(min(1.0, max(0.0, was[1] + dy / max(1.0, r.height()))), 4)
            else:                                       # the corner: from the middle, both ways
                rect = was[3]
                grow = max(dx / max(1.0, rect.width() / 2), dy / max(1.0, rect.height() / 2)) if rect.width() else 0.0
                d["size"] = round(min(1.0, max(0.03, was[2] * (1 + grow))), 4)
            for x in self.pics_shown:
                if x.get("i") == i:
                    x["x"], x["y"], x["size"] = d["x"], d["y"], d["size"]
            self.update()
            return
        if self._drag is None and self.mode == "pics":
            i, corner = self._pic_hit(e.position())
            if corner:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif i >= 0:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.unsetCursor()
            return
        if self._drag is not None and self._drag[0] == "title":
            _w, i, start, was = self._drag
            r = self.picture_rect()
            t = self.titles[i]
            t["x"] = round(min(1.0, max(0.0, was[0] + (e.position().x() - start.x()) / max(1.0, r.width()))), 4)
            t["y"] = round(min(1.0, max(0.0, was[1] + (e.position().y() - start.y()) / max(1.0, r.height()))), 4)
            for d in self.shown:
                if d.get("i") == i:
                    d["x"], d["y"] = t["x"], t["y"]
            self.update()
            return
        if self._drag is None and self.mode == "text":
            if self._title_hit(e.position()) >= 0:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.unsetCursor()
            return
        if self._drag is None:
            hit = self._hit(e.position()) if self.mode else None
            if hit is None:
                self.unsetCursor()
            elif hit[0] == "move":
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            elif hit[2] in (4, 5):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif hit[2] in (6, 7):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if hit[2] in (0, 3) else Qt.CursorShape.SizeBDiagCursor)
            return
        what, i, start, was = self._drag
        r = self.picture_rect()
        dx = (e.position().x() - start.x()) / max(1.0, r.width())
        dy = (e.position().y() - start.y()) / max(1.0, r.height())
        box = self._editables()[i]
        box[:4] = moved(was[:4], what, dx, dy, self._lock(i))
        self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None and self._drag[0] in ("pic", "pic_size"):
            i, was = self._drag[1], self._drag[3]
            self._drag = None
            d = self.pics[i] if i < len(self.pics) else {}
            if [d.get("x"), d.get("y"), d.get("size")] != was[:3]:
                self.changed.emit()
            return
        if self._drag is not None and self._drag[0] == "title":
            i, was = self._drag[1], self._drag[3]
            self._drag = None
            t = self.titles[i] if i < len(self.titles) else {}
            if [t.get("x"), t.get("y")] != was:
                self.changed.emit()
            return
        if self._drag is not None:
            boxes = self._editables()
            i = self._drag[1]
            changed = i < len(boxes) and boxes[i][:4] != self._drag[3][:4]
            self._drag = None
            if changed:
                self.changed.emit()
            return
        e.ignore()

    def keyPressEvent(self, e):
        e.ignore()


def moved(box, what, dx: float, dy: float, lock: float = 0.0) -> list[float]:
    """A box [x, y, w, h] (shares of the picture) dragged by (dx, dy): "move", a corner (0…3) or an edge (4…7: left,
    right, top, bottom). lock: its width over height held (in shares), 0 for any. It stays inside the picture, no
    smaller than MIN a side."""
    x, y, w, h = (float(v) for v in box[:4])
    if what == "move":
        return [min(max(0.0, x + dx), 1 - w), min(max(0.0, y + dy), 1 - h), w, h]
    left, top, right, bottom = x, y, x + w, y + h
    if not lock:
        if what in (0, 2, 4):                   # (the picture's edge last: a box can't leave it)
            left = max(0.0, min(left + dx, right - MIN))
        if what in (1, 3, 5):
            right = min(1.0, max(right + dx, left + MIN))
        if what in (0, 1, 6):
            top = max(0.0, min(top + dy, bottom - MIN))
        if what in (2, 3, 7):
            bottom = min(1.0, max(bottom + dy, top + MIN))
        return [left, top, right - left, bottom - top]
    least_w = max(MIN, MIN * lock)
    if what in CORNERS:                         # the opposite corner stays; the width leads, the height follows
        ax = right if what in (0, 2) else left
        ay = bottom if what in (0, 1) else top
        sx = -1 if what in (0, 2) else 1
        sy = -1 if what in (0, 1) else 1
        nw = max(least_w, w + sx * dx, (h + sy * dy) * lock)
        room_w = ax if sx < 0 else 1 - ax
        room_h = ay if sy < 0 else 1 - ay
        nw = max(1e-4, min(nw, room_w, room_h * lock))        # inside first, then as big as asked
        nh = nw / lock
        nx = ax - nw if sx < 0 else ax
        ny = ay - nh if sy < 0 else ay
        return [nx, ny, nw, nh]
    cx, cy = x + w / 2, y + h / 2               # an edge: that side moves, the other way grows about the middle
    if what in (4, 5):
        nw = w - dx if what == 4 else w + dx
        ax = right if what == 4 else left
        room = ax if what == 4 else 1 - ax
        nw = max(1e-4, min(max(least_w, nw), room, 2 * min(cy, 1 - cy) * lock))
        nh = nw / lock
        return [ax - nw if what == 4 else ax, cy - nh / 2, nw, nh]
    nh = h - dy if what == 6 else h + dy
    ay = bottom if what == 6 else top
    room = ay if what == 6 else 1 - ay
    nh = max(1e-4, min(max(least_w / lock, nh), room, 2 * min(cx, 1 - cx) / lock))
    nw = nh * lock
    return [cx - nw / 2, ay - nh if what == 6 else ay, nw, nh]


def _dark(c: QColor) -> bool:
    return 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue() < 90
