"""What Qt draws over the saved video, as the editor shows it: pictures of your own (stickers: still, or animated
GIFs) and words with emoji in them. libass, which draws the other words, has no colour emoji (they come out as white
outlines); Qt draws them as Windows shows them. The saved file gets them as a picture for each moment something
changes (shown in turn by FFmpeg's overlay, as the command history is): the same drawing as the editor's."""
from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QImageReader, QPainter, QPainterPath, QPen

# ---------------------------------------------------------------- emoji

_RANGES = ((0x1F000, 0x1FAFF), (0x2600, 0x27BF), (0x2B00, 0x2BFF), (0x2300, 0x23FF), (0x2190, 0x21FF),
           (0x3030, 0x3030), (0x303D, 0x303D), (0x3297, 0x3299), (0xE0020, 0xE007F))
_JOINS = {0x200D, 0xFE0F, 0xFE0E, 0x20E3}      # what joins emoji up or picks how one looks


def is_emoji(ch: str) -> bool:
    cp = ord(ch)
    return any(a <= cp <= b for a, b in _RANGES)


def has_emoji(text) -> bool:
    return any(is_emoji(c) for c in str(text or ""))


def runs(text: str) -> list[tuple[str, bool]]:
    """The text in runs of words and of emoji: [(text, emoji?)], an emoji's joiners and skin tones with it."""
    out: list[list] = []
    for ch in str(text):
        e = is_emoji(ch) or (ord(ch) in _JOINS and bool(out) and out[-1][1])
        if out and out[-1][1] == e:
            out[-1][0] += ch
        else:
            out.append([ch, e])
    return [(t, e) for t, e in out]


def line_width(fm: QFontMetricsF, line: str) -> float:
    return sum(fm.horizontalAdvance(t) for t, _e in runs(line))


def draw_line(p: QPainter, x: float, base: float, f, line: str, fill: QColor, outline: tuple | None = None,
              shadow: tuple | None = None) -> float:
    """A line of words from x on the baseline: the words as shapes (filled, with an outline (colour, width) or a
    shadow (colour, dx, dy) as libass draws them), the emoji as Windows draws them, in colour. Returns its width."""
    fm = QFontMetricsF(f)
    path = QPainterPath()
    emoji = []
    at = x
    for text, e in runs(line):
        if e:
            emoji.append((at, text))
        else:
            path.addText(at, base, f, text)
        at += fm.horizontalAdvance(text)
    if shadow is not None:
        col, dx, dy = shadow
        p.fillPath(path.translated(dx, dy), col)
    if outline is not None:
        col, w = outline
        p.strokePath(path, QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.fillPath(path, fill)
    if emoji:
        p.save()
        p.setFont(f)
        p.setPen(fill)
        for ex, text in emoji:
            p.drawText(QPointF(ex, base), text)
        p.restore()
    return at - x


# ---------------------------------------------------------------- pictures of your own

PICTURE_FILES = "*.png *.jpg *.jpeg *.gif *.webp *.bmp"
_frames: OrderedDict = OrderedDict()            # path -> [(QImage, seconds shown)], the last few used
FRAMES_BYTES = 256 << 20                        # an animation's frames kept at most (a long GIF: its start)
CACHE_BYTES = 512 << 20                         # all the pictures kept at most
_lock = threading.Lock()                        # (the editor and a save in the background both read them)


def frames(path: str) -> list[tuple[QImage, float]]:
    """A picture's frames, each with how long it shows (one, for a still picture); [] if it can't be read. Big ones
    are made smaller (a still picture at most 1080 pixels across, an animation's frames 720): they're never shown
    bigger than the video, and a long animation's frames would fill the memory (its first 256 MB are kept)."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return []
    with _lock:
        if key in _frames:
            _frames.move_to_end(key)
            return _frames[key]
    r = QImageReader(path)
    r.setAutoTransform(True)
    out: list[tuple[QImage, float]] = []
    moving = r.supportsAnimation() and r.imageCount() != 1
    most = 720 if moving else 1080
    size = 0
    while len(out) < 600 and size < FRAMES_BYTES:       # (600 frames at most)
        img = r.read()
        if img.isNull():
            break
        if img.width() > most or img.height() > most:
            img = img.scaled(most, most, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        delay = r.nextImageDelay() if moving else 0
        out.append((img, max(0.02, delay / 1000.0) if delay > 0 else 0.1))
        size += img.sizeInBytes()
        if not moving:
            break
    with _lock:
        _frames[key] = out
        while len(_frames) > 1 and (len(_frames) > 12 or sum(i.sizeInBytes() for v in _frames.values()
                                                               for i, _d in v) > CACHE_BYTES):
            _frames.popitem(last=False)
    return out


def frame_at(fr: list, age: float) -> QImage | None:
    if not fr:
        return None
    if len(fr) == 1:
        return fr[0][0]
    ms = [max(1, round(d * 1000)) for _i, d in fr]          # whole milliseconds: 0.6 s is 0.6 s, not 0.59999…
    t = round(max(0.0, age) * 1000) % sum(ms)
    for (img, _d), d in zip(fr, ms):
        if t < d:
            return img
        t -= d
    return fr[-1][0]


def changes(fr: list, start: float, end: float) -> list[float]:
    """When an animated picture shown from start to end changes frame (seconds of the video)."""
    if len(fr) < 2:
        return []
    ms = [max(1, round(d * 1000)) for _i, d in fr]
    out, t, k = [], 0, 0
    while True:
        t += ms[k % len(ms)]
        if start + t / 1000 >= end - 1e-6:
            return out
        out.append(start + t / 1000)
        k += 1
        if len(out) > 20000:
            return out


def sticker_rect(r: QRectF, d: dict, img: QImage, scale: float = 1.0, below: float = 0.0) -> QRectF:
    """Where a picture goes: its middle at (x, y), its height size × the shorter side (its shape kept)."""
    side = min(r.width(), r.height())
    h = max(2.0, float(d.get("size", 0.3)) * side) * scale
    w = h * img.width() / max(1, img.height())
    cx = r.left() + float(d.get("x", 0.5)) * r.width()
    cy = r.top() + (float(d.get("y", 0.5)) + below) * r.height()
    return QRectF(cx - w / 2, cy - h / 2, w, h)


def draw_sticker(p: QPainter, r: QRectF, d: dict) -> QRectF | None:
    """A picture of your own at its age (seconds since it came up) of its length, coming in as chosen."""
    from .editor_overlay import moving
    img = frame_at(frames(d.get("path", "")), float(d.get("age", 0.0)))
    if img is None:
        return None
    alpha, scale, below = moving(d.get("move", "none"), float(d.get("age", 9.0)), float(d.get("length", 9.0)))
    br = sticker_rect(r, d, img, scale, below)
    if alpha > 0.01:
        p.save()
        p.setOpacity(alpha * float(d.get("opacity", 1.0)))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(br, img)
        p.restore()
    return sticker_rect(r, d, img)


# ---------------------------------------------------------------- the saved file's pictures

def _moves(move: str, length: float) -> tuple[float, float]:
    """How long a thing takes to come in, and to go (seconds), as editor_overlay.moving has it."""
    ms = max(0.0, length) * 1000
    if move == "fade":
        f = min(250, ms // 3) / 1000
        return f, f
    if move == "pop":
        return min(250, ms // 2) / 1000, 0.0
    if move == "slide":
        return min(300, ms // 2) / 1000, min(150, ms // 3) / 1000
    return 0.0, 0.0


def items(edit, parts, speed: float, W: int, H: int, kept: float) -> list[tuple[float, float, str, dict]]:
    """What the layer draws: [(from, to (the saved video's seconds), kind, what)]: the pictures, the titles with emoji,
    and the captions word by word that have emoji, in the order they're drawn (pictures under words)."""
    from . import edits
    from .editor_overlay import wrap
    speed = speed or 1.0
    out = []
    for s in getattr(edit, "stickers", []) or []:
        a = max(0.0, float(s.start))
        b = min(float(s.end) if s.end and s.end > a else kept, kept)
        if b - a >= 0.05 and os.path.exists(s.path):
            out.append((a / speed, b / speed, "pic", {"path": s.path, "x": s.x, "y": s.y, "size": s.size,
                                                     "move": s.move, "opacity": s.opacity}))
    aspect = W / max(1, H)
    for t in edit.titles:
        text = " ".join(x for x in (t.lines or (t.text,)))
        if not has_emoji(text) or not text.strip():
            continue
        a = max(0.0, float(t.start))
        b = min(float(t.end) if t.end and t.end > a else kept, kept)
        if b - a < 0.05:
            continue
        out.append((a / speed, b / speed, "title", {"text": t.text, "x": t.x, "y": t.y, "size": t.size,
                                                   "lines": tuple(t.lines or wrap(t.text, t.size, aspect, t.font, t.bold)),
                                                   "colour": t.colour, "look": t.look, "move": t.move,
                                                   "font": t.font, "bold": t.bold}))
    if edit.captions and edit.caption_look == "words":
        most = edits.word_chars(aspect, edit.caption_size)
        for a, b, words, k in edits.word_events(edits.captions_out(edit, parts), most):
            if any(has_emoji(w) for w in words):
                out.append((a / speed, b / speed, "words", {"words": list(words), "k": k, "size": edit.caption_size,
                                                           "y": edit.caption_y, "colour": edit.caption_colour,
                                                           "font": edit.caption_font}))
    return out


def burn(edit, parts, speed: float, W: int, H: int, kept: float, length: float, fps: float, folder: str) -> str | None:
    """The layer's pictures for a save, in folder, and an FFmpeg concat list of them with their times (its path), or
    None when there's nothing to draw. length: the saved video's seconds; fps: its frame rate."""
    from . import padview
    from .editor_overlay import draw_title, draw_words
    todo = items(edit, parts, speed, W, H, kept)
    if not todo:
        return None
    fps = max(1.0, float(fps or 60.0))
    step = 1.0 / fps
    marks = {0.0}
    for a, b, kind, d in todo:
        marks.update((a, b))
        if kind == "pic":
            for t in changes(frames(d["path"]), a, b):
                marks.add(t)
        come, go = _moves(d.get("move", "none"), b - a) if kind != "words" else ((0.09, 0.0) if d["k"] == 0 else (0, 0))
        n = int(come * fps) + 1 if come else 0
        marks.update(a + i * step for i in range(n))
        n = int(go * fps) + 1 if go else 0
        marks.update(b - i * step for i in range(1, n))
    marks = sorted({round(m * fps) / fps for m in marks if 0.0 <= m < length})
    os.makedirs(folder, exist_ok=True)
    made: dict[str, str] = {}
    shown: list[tuple[float, str]] = []
    r = QRectF(0, 0, W, H)
    for t in marks:
        img = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        now = [(a, b, kind, d) for a, b, kind, d in todo if a - 1e-6 <= t < b - 1e-6]
        if now:
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            for a, b, kind, d in now:
                dd = {**d, "age": t - a, "length": b - a}
                if kind == "pic":
                    draw_sticker(p, r, dd)
                elif kind == "title":
                    draw_title(p, r, dd)
                else:
                    draw_words(p, r, dd)
            p.end()
        key = hashlib.sha1(bytes(img.constBits())).hexdigest()
        name = made.get(key)
        if name is None:
            name = f"l{len(made)}.png"
            if not img.save(os.path.join(folder, name), "PNG", 1):
                raise OSError("The pictures over the video couldn't be written.")
            made[key] = name
        if not shown or shown[-1][1] != name:
            shown.append((t, name))
    return padview._concat(folder, "l.txt", shown, length)
