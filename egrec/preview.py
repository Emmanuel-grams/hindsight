"""The live picture of what's captured, for the Capture page and the picture-in-picture window.

A small FFmpeg of its own (Windows Graphics Capture, scaled down on the graphics card) runs only while a preview is on
screen, so it costs nothing otherwise and doesn't touch the recording. Hindsight's own windows are left out of
captures, so the preview never shows itself.
"""
from __future__ import annotations

import ctypes
import msvcrt
import subprocess
import threading

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from . import audio
from . import children
from . import eg_theme as theme
from . import paths
from .i18n import tr

FPS = 120                     # the most; Settings › Video can make it 60 or 30. The preview is about 3 frames behind
MOST = (1280, 720)            # the largest picture asked for; the preview is never shown bigger than a corner of the screen


class Preview(QObject):
    frame = Signal()          # a new picture in .image
    changed = Signal()        # .message changed
    _got = Signal()
    _gone = Signal(object, str)

    def __init__(self, engine, settings):
        super().__init__()
        self.engine, self.s = engine, settings
        self.image = QImage()
        self.ratio = 16 / 9           # the shape of what's captured (width / height), once known
        self.message = ""
        self._viewers: dict[int, tuple[int, int]] = {}      # id(viewer) -> its size in device pixels
        self._proc: subprocess.Popen | None = None
        self._running: tuple | None = None                  # (kind, handle, width, height, cursor)
        self._lock = threading.Lock()
        self._latest: QImage | None = None
        self._waiting = False
        self._got.connect(self._take, Qt.ConnectionType.QueuedConnection)
        self._gone.connect(self._ended, Qt.ConnectionType.QueuedConnection)
        self._again = QTimer(self, singleShot=True, interval=300, timeout=self._update)
        engine.stateChanged.connect(self.refresh)
        settings.changed.connect(lambda k: k in ("source", "region", "card_device", "monitor", "window_title",
                                                 "window_exe", "cursor",
                                                 "game_only",
                                                 "preview_fps", "layout", "pip_main", "pip_swap", "pip_corner",
                                                 "resolution") and self.refresh())

    # ---------------------------------------------------------------- who is watching
    def watch(self, viewer: QObject, size: QSize | None):
        """A viewer is on screen at this size (device pixels), or not (None)."""
        key = id(viewer)
        if size is None:
            if self._viewers.pop(key, None) is None:
                return
        else:
            self._viewers[key] = (size.width(), size.height())
        self.refresh()

    def refresh(self):
        self._again.start()

    @property
    def active(self) -> bool:
        return bool(self._viewers)

    # ---------------------------------------------------------------- the capture
    def _update(self):
        if not self._viewers:
            self._stop()
            return
        if self.s["source"] == "card":                         # the recording has the card; there's no second look
            self._stop()
            self.image = QImage()
            self._say(tr("A capture card isn't shown here while it's captured. Its picture is in clips and recordings."))
            return
        t = self.engine.capture_target()
        if t is None:
            self._stop()
            self.image = QImage()
            self._say(tr("The part of the screen isn't on a connected screen.") if self.s["source"] == "region" else
                      tr("The window to capture isn't open."))
            return
        kind, handle, sw, sh = t
        sw, sh = max(2, sw), max(2, sh)
        self.ratio = sw / sh
        vw = max(w for w, h in self._viewers.values())
        vh = max(h for w, h in self._viewers.values())
        # Exactly the size it's shown at in the largest preview (device pixels; the graphics card scales it), so each
        # picture is copied to the screen as it comes: shrinking 120 pictures a second on the processor cost more
        # than everything else the window draws. Never bigger than what's captured, nor than MOST. (A resize starts
        # the capture again only once it stops: refresh() waits for that.)
        s = min(vw / sw, vh / sh, 1.0, MOST[0] / sw, MOST[1] / sh)
        w, h = max(2, int(sw * s) // 2 * 2), max(2, int(sh * s) // 2 * 2)
        fps = max(10, min(FPS, int(self.s["preview_fps"] or FPS)))
        want = (kind, handle, w, h, 1 if self.s["cursor"] else 0, fps)
        if want == self._running and self._proc is not None and self._proc.poll() is None:
            return
        self._stop()
        self._start(want)

    def _start(self, want: tuple):
        kind, handle, w, h, cursor, fps = want
        if kind == "layout":                                    # every screen at once, put together as it's recorded
            graphs = self.engine.preview_graph(w, h, fps, cursor)
        else:
            if kind == "region":                                # a part of a screen: (screen, its four crops)
                what = (f"hmonitor={handle[0]}:crop_left={handle[1]}:crop_top={handle[2]}:crop_right={handle[3]}"
                        f":crop_bottom={handle[4]}")
            else:
                what = f"hwnd={handle}" if kind == "window" else f"hmonitor={handle}"
            graphs = [f"gfxcapture={what}:max_framerate={fps}:capture_cursor={cursor}:capture_border=0:width={w}:height={h}"
                      f":resize_mode=scale_aspect,hwdownload,format=bgra"]
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
                *[a for g in graphs for a in ("-filter_complex", g)],
                "-c:v", "rawvideo", "-pix_fmt", "bgra", "-f", "rawvideo", "-flush_packets", "1", "pipe:1"]
        try:
            proc = children.adopt(subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                   stderr=subprocess.PIPE, bufsize=0, creationflags=paths.no_window()))
        except OSError as e:
            self._say(tr("The preview couldn't start: {e}", e=e))
            return
        self._proc, self._running = proc, want
        threading.Thread(target=self._read, args=(proc, w, h), daemon=True).start()

    def _stop(self):
        p, self._proc, self._running = self._proc, None, None
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def _read(self, proc: subprocess.Popen, w: int, h: int):
        """Each picture read straight into a new QImage: by the capture library in one call where it can (FFmpeg
        writes a picture 32 KB at a time, and 40 reads from Python for each, 120 times a second, kept the other
        threads waiting), and with no copy after."""
        n = w * h * 4
        try:
            d = audio.dll()
            handle = msvcrt.get_osfhandle(proc.stdout.fileno()) if d.read_full else None
        except (OSError, ValueError):
            d, handle = None, None
        while True:
            img = QImage(w, h, QImage.Format.Format_RGB32)
            if img.sizeInBytes() != n:                  # (no memory for it)
                break
            mem = img.bits()
            if handle is not None:
                got = d.egc_read_full(handle, ctypes.addressof((ctypes.c_char * n).from_buffer(mem)), n)
            else:
                got = 0
                while got < n:
                    k = proc.stdout.readinto(mem[got:])
                    if not k:
                        break
                    got += k
            del mem
            if got < n:
                break
            with self._lock:
                self._latest = img
                send = not self._waiting
                self._waiting = True
            if send:
                self._got.emit()
        # it ended: by _stop(), or by itself (the window closed, the graphics card was reset…)
        err = b""
        try:
            err = proc.stderr.read() or b""
        except (OSError, ValueError):
            pass
        self._gone.emit(proc, (err.decode("utf-8", "replace").strip().splitlines() or [""])[-1])

    def _ended(self, proc, text: str):
        if proc is not self._proc:
            return
        self._proc, self._running = None, None
        self._say(tr("The preview stopped. It tries again in a moment.") if not text else tr("The preview stopped: {text_}", text_=text))
        QTimer.singleShot(2000, self.refresh)

    def _take(self):
        with self._lock:
            img, self._latest = self._latest, None
            self._waiting = False
        if img is not None:
            self.image = img
            self._say("")
            self.frame.emit()

    def _say(self, text: str):
        if text != self.message:
            self.message = text
            self.changed.emit()

    def shutdown(self):
        self._viewers.clear()
        self._again.stop()
        self._stop()


class PreviewView(QWidget):
    """The preview, filling the widget with the picture's shape kept (bars where it doesn't fit). Rounded corners are
    painted in the colour behind them (a theme colour's name: what it sits on), so the view is opaque: a picture
    120 times a second doesn't make what's behind it paint again too."""

    def __init__(self, preview: Preview, radius: float = 8, parent: QWidget | None = None, behind: str = "panel"):
        super().__init__(parent)
        self.p = preview
        self.radius = radius
        self.behind = behind
        self._corners: tuple | None = None          # (key, [the four corner pictures])
        self.badge = ""                 # a few words in the top-left corner ("● 1:23")
        self.badge_role = "accent"
        self._watching = None
        self.setMinimumSize(160, 90)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        preview.frame.connect(self.update)
        preview.changed.connect(self.update)

    def picture_rect(self) -> QRectF:
        img = self.p.image
        r = QRectF(self.rect())
        if img.isNull():
            return r
        s = min(r.width() / img.width(), r.height() / img.height())
        w, h = img.width() * s, img.height() * s
        return QRectF(r.x() + (r.width() - w) / 2, r.y() + (r.height() - h) / 2, w, h)

    # visible, and at which size: the preview runs only while it's seen
    def _report(self):
        on = self.isVisible() and not self.window().isMinimized() and self.width() > 0
        size = QSize(int(self.width() * self.devicePixelRatioF()), int(self.height() * self.devicePixelRatioF()))
        key = size if on else None
        if key != self._watching:
            self._watching = key
            self.p.watch(self, key)

    def showEvent(self, e):
        super().showEvent(e)
        self.window().removeEventFilter(self)
        self.window().installEventFilter(self)
        self._report()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._report()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._report()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.WindowStateChange, QEvent.Type.Hide, QEvent.Type.Show):
            QTimer.singleShot(0, self._report)
        return False

    def stop(self):
        """Gone for good (the window closes)."""
        self._watching = None
        self.p.watch(self, None)

    def _corner_pictures(self, dpr: float) -> list[QImage]:
        """The four corners: the colour behind, with the rounded edge cut out (smoothly), made once for each size,
        scaling and theme."""
        colour = QColor(getattr(theme.tokens(), self.behind, "#000000"))
        key = (self.radius, dpr, colour.rgba())
        if self._corners is None or self._corners[0] != key:
            n = max(1, int(-(-self.radius * dpr // 1)))
            tl = QImage(n, n, QImage.Format.Format_ARGB32_Premultiplied)
            tl.fill(Qt.GlobalColor.transparent)
            q = QPainter(tl)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            cut = QPainterPath()
            cut.addRect(QRectF(0, 0, n, n))
            round_ = QPainterPath()
            round_.addEllipse(QRectF(0, 0, 2 * self.radius * dpr, 2 * self.radius * dpr))
            q.fillPath(cut.subtracted(round_), colour)
            q.end()
            four = [tl, tl.mirrored(True, False), tl.mirrored(False, True), tl.mirrored(True, True)]
            for pic in four:
                pic.setDevicePixelRatio(dpr)
            self._corners = (key, four)
        return self._corners[1]

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        r = QRectF(self.rect())
        black = QColor("#000000")
        img = self.p.image
        dpr = self.devicePixelRatioF()
        pr = self.picture_rect()
        if img.isNull():
            p.fillRect(r, black)
        elif abs(pr.width() * dpr - img.width()) <= 2 and abs(pr.height() * dpr - img.height()) <= 2:
            # as big as it's shown (the preview asks for exactly that): copied pixel for pixel in the screen's own
            # pixels, the quickest way there is, and black only where the picture isn't
            W, H = round(self.width() * dpr), round(self.height() * dpr)
            x, y = round((W - img.width()) / 2), round((H - img.height()) / 2)
            p.save()
            p.resetTransform()
            p.scale(1 / dpr, 1 / dpr)
            for bar in ((0, 0, x, H), (x + img.width(), 0, W - x - img.width(), H), (x, 0, img.width(), y),
                        (x, y + img.height(), img.width(), H - y - img.height())):
                if bar[2] > 0 and bar[3] > 0:
                    p.fillRect(*bar, black)
            p.drawImage(QPointF(x, y), img)
            p.restore()
        else:                   # another size for a moment (just resized, or a second preview of another size)
            p.fillRect(r, black)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(pr, img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if img.isNull() or self.p.message:
            p.setPen(QColor(k.text2) if img.isNull() else QColor("#ffffff"))
            p.setFont(theme.font("Caption"))
            text = self.p.message or tr("Starting the preview…")
            box = r.adjusted(12, 8, -12, -8)
            if not img.isNull():
                p.fillRect(QRectF(r.left(), r.bottom() - 30, r.width(), 30), QColor(0, 0, 0, 170))
                box = QRectF(r.left() + 10, r.bottom() - 30, r.width() - 20, 30)
            p.drawText(box, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
        if self.badge:
            p.setFont(theme.font("Caption"))
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(self.badge) + 16
            chip = QRectF(r.left() + 8, r.top() + 8, w, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(chip, 6, 6)
            colour = {"bad": QColor("#ff6b5e"), "good": QColor("#56c28a")}.get(self.badge_role, QColor(k.accent))
            p.setPen(colour)
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, self.badge)
        if self.radius:
            tl, tr_, bl, br = self._corner_pictures(dpr)
            c = tl.width() / dpr
            for pic, at in ((tl, QPointF(0, 0)), (tr_, QPointF(r.width() - c, 0)), (bl, QPointF(0, r.height() - c)),
                            (br, QPointF(r.width() - c, r.height() - c))):
                p.drawImage(at, pic)
        p.end()
