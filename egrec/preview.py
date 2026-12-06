"""The live picture of what's captured, for the Capture page and the picture-in-picture window.

A small FFmpeg of its own (Windows Graphics Capture, scaled down on the graphics card) runs only while a preview is on
screen, so it costs nothing otherwise and doesn't touch the recording. Hindsight's own windows are left out of
captures, so the preview never shows itself.
"""
from __future__ import annotations

import subprocess
import threading

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from . import children
from . import eg_theme as theme
from . import paths
from .i18n import tr

FPS = 120                     # the most; Settings › Video can make it 60 or 30. The preview is about 3 frames behind
MOST = (1280, 720)            # the largest picture asked for; the preview is never shown bigger than a corner of the screen
STEP = 160                    # sizes go in steps, so resizing a preview doesn't start the capture again for every pixel


class Preview(QObject):
    frame = Signal()          # a new picture in .image
    changed = Signal()        # .message changed
    _got = Signal()
    _gone = Signal(object, str)

    def __init__(self, engine, settings):
        super().__init__()
        self.engine, self.s = engine, settings
        self.image = QImage()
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
        vw = max(w for w, h in self._viewers.values())
        vh = max(h for w, h in self._viewers.values())
        shown = min(vw / sw, vh / sh) * sw                      # the picture's width in the largest preview
        w = min(sw, MOST[0], -(-int(shown) // STEP) * STEP)
        h = int(w * sh / sw) // 2 * 2
        if h > MOST[1]:
            h = MOST[1]
            w = int(h * sw / sh)
        w = max(2, w // 2 * 2)
        fps = max(10, min(FPS, int(self.s["preview_fps"] or FPS)))
        want = (kind, handle, w, max(2, h), 1 if self.s["cursor"] else 0, fps)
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
        n = w * h * 4
        buf = bytearray(n)
        view = memoryview(buf)
        while True:
            got = 0
            while got < n:
                k = proc.stdout.readinto(view[got:])
                if not k:
                    break
                got += k
            if got < n:
                break
            img = QImage(buf, w, h, w * 4, QImage.Format.Format_RGB32).copy()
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
    """The preview, filling the widget with the picture's shape kept (bars where it doesn't fit)."""

    def __init__(self, preview: Preview, radius: float = 8, parent: QWidget | None = None):
        super().__init__(parent)
        self.p = preview
        self.radius = radius
        self.badge = ""                 # a few words in the top-left corner ("● 1:23")
        self.badge_role = "accent"
        self._watching = None
        self.setMinimumSize(160, 90)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, radius == 0)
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

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        if self.radius:
            path = QPainterPath()
            path.addRoundedRect(r, self.radius, self.radius)
            p.setClipPath(path)
        p.fillRect(r, QColor("#000000"))
        img = self.p.image
        if not img.isNull():
            p.drawImage(self.picture_rect(), img)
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
        p.end()
