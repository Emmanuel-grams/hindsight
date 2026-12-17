"""A video view for the clip editor: libmpv drawn into a QOpenGLWidget (EG Player's way), exact seeking that never
queues up while scrubbing, and the few properties the editor needs."""
from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from . import paths
from .i18n import tr

os.environ["PATH"] = str(paths.bin_dir()) + os.pathsep + os.environ.get("PATH", "")
import mpv  # noqa: E402

_gl = ctypes.WinDLL("opengl32")
_gl.wglGetProcAddress.argtypes = [ctypes.c_char_p]
_gl.wglGetProcAddress.restype = ctypes.c_void_p
_k32 = ctypes.WinDLL("kernel32")
_k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
_k32.GetProcAddress.restype = ctypes.c_void_p
_BAD = {1, 2, 3, ctypes.c_void_p(-1).value}


def _proc_address(_ctx, name):
    a = _gl.wglGetProcAddress(name)
    if not a or a in _BAD:
        a = _k32.GetProcAddress(_gl._handle, name)
    return a or 0


# None of mpv's own scripts (on-screen controls, stats, console, menus…): the editor draws its own, and without them mpv
# starts no Lua at all. LuaJIT raises Windows exceptions as part of its normal work; a crash logger that catches them
# (python -X faulthandler) reads every thread while they run and brings the program down. Each script has its own switch;
# a newer or older libmpv may lack some, so they're tried all together and then without the ones it doesn't know.
NO_SCRIPTS = {"load_scripts": "no", "config": "no", "load_stats_overlay": "no", "load_console": "no",
              "load_osd_console": "no", "load_auto_profiles": "no", "load_select": "no", "load_positioning": "no",
              "load_commands": "no", "load_context_menu": "no"}


def _make_mpv(**options) -> mpv.MPV:
    try:
        return mpv.MPV(**options, **NO_SCRIPTS)
    except Exception:
        pass
    m = mpv.MPV(**options, load_scripts="no", config="no")
    for name, value in NO_SCRIPTS.items():      # what this libmpv knows; scripts already started stop when switched off
        try:
            m[name.replace("_", "-")] = value
        except Exception:
            pass
    return m


def edl_url(path: str, pieces: list) -> str:
    """The pieces of a file played one after another, as one (mpv's EDL): seamless, and exact to the frame at each
    cut. Its time is the editor's timeline time. A piece: (start, end) of the file, or (another file, start, length)
    (a piece played another way, from a copy made so)."""
    def name(f: str) -> str:
        p = f.replace("\\", "/")
        return f"%{len(p.encode('utf-8'))}%{p}"

    segs = []
    for x in pieces:
        f, a, n = (x[0], float(x[1]), float(x[2])) if len(x) == 3 else (path, float(x[0]), float(x[1]) - float(x[0]))
        segs.append(f"{name(f)},{a:.6f},{max(0.001, n):.6f}")
    return "edl://" + ";".join(segs)


def _num(x) -> float:
    try:
        x = float(x or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return x if x == x else 0.0


class VideoView(QOpenGLWidget):
    _render = Signal()
    _prop = Signal(str, object)
    _event = Signal(int)
    _refilter = Signal()

    timeChanged = Signal(float)
    durationChanged = Signal(float)
    pauseChanged = Signal(bool)
    loaded = Signal()
    failed = Signal(str)
    clicked = Signal()
    doubleClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ctx = None
        self.closed = False
        self.path = ""
        self.time = 0.0
        self.duration = 0.0
        self.paused = True
        self.fps = 60.0
        self.error = ""
        self._pending: tuple | None = None
        self._busy = False
        self._next: float | None = None
        self._guard = QTimer(self, singleShot=True, interval=350, timeout=self._unstick)
        self.m = _make_mpv(log_handler=self._log, loglevel="warn", vo="libmpv", hwdec="auto-safe", keep_open="yes",
                           idle="yes", osc="no", osd_level="0", input_default_bindings="no", input_vo_keyboard="no",
                           hr_seek="yes", hr_seek_framedrop="no", ytdl="no", audio_pitch_correction="yes",
                           scale="spline36", dscale="spline36", cscale="spline36", image_display_duration="inf",
                           demuxer_max_back_bytes="256MiB")
        # Shrinking the picture to fit (a 1080p clip shows at about half its size beside the timeline): spline36 over
        # every pixel it covers, in the file's own brightness steps as other players do. Measured on sharp text at
        # 50 %: as near a proper shrink as any filter (FFmpeg's lanczos), and a third more fine detail than mitchell.
        # (Linear light, libmpv's default, makes light text on dark thicker and brighter than it is.)
        # EG Tessel for text and captions, on a soft box, as in the saved file
        for name, value in (("correct-downscaling", "yes"), ("linear-downscaling", "no"),
                            ("osd-fonts-dir", str(paths.fonts_dir())), ("sub-fonts-dir", str(paths.fonts_dir())),
                            ("sub-font", "EG Tessel"), ("sub-bold", "yes"), ("sub-font-size", "36"),
                            ("sub-border-style", "background-box"), ("sub-back-color", "0.0/0.0/0.0/0.56"),
                            ("sub-margin-y", "40")):
            try:
                self.m[name] = value
            except Exception:
                if name == "sub-border-style":
                    try:
                        self.m[name] = "opaque-box"
                    except Exception:
                        pass
        self._fn = mpv.MpvGlGetProcAddressFn(_proc_address)
        self._render.connect(self._on_render, Qt.ConnectionType.QueuedConnection)
        self._prop.connect(self._on_prop, Qt.ConnectionType.QueuedConnection)
        self._event.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        self._refilter.connect(self._filters_again, Qt.ConnectionType.QueuedConnection)
        for name in ("time-pos", "duration", "pause", "container-fps"):
            self.m.observe_property(name, lambda n, v: (not self.closed) and self._prop.emit(n, v))
        self.m.register_event_callback(self._mpv_event)

    # ---------------------------------------------------------------- mpv's thread -> ours
    def _log(self, level, prefix, text):
        if "Disabling filter" in text and getattr(self, "_vf", ""):
            self._refilter.emit()               # it met a picture still on the graphics card: once more
            return
        if level in ("error", "fatal") and prefix not in ("ffmpeg", "lavfi", "vf"):
            self.error = text.strip()

    def _mpv_event(self, event):
        if self.closed:
            return
        eid = event.event_id.value
        if eid in (mpv.MpvEventID.FILE_LOADED, mpv.MpvEventID.PLAYBACK_RESTART):
            self._event.emit(eid)
        elif eid == mpv.MpvEventID.END_FILE and event.data.reason == mpv.MpvEventEndFile.ERROR:
            self._event.emit(-1)

    def _on_prop(self, name, value):
        if self.closed:
            return
        if name == "time-pos" and value is not None:
            self.time = _num(value)
            self.timeChanged.emit(self.time)
        elif name == "duration":
            self.duration = max(0.0, _num(value))
            self.durationChanged.emit(self.duration)
        elif name == "pause":
            self.paused = bool(value)
            self.pauseChanged.emit(self.paused)
        elif name == "container-fps" and value:
            self.fps = _num(value) or 60.0

    def _on_event(self, eid):
        if eid == mpv.MpvEventID.PLAYBACK_RESTART:
            self._busy = False
            self._guard.stop()
            if self._next is not None:
                self._seek_now()
        elif eid == mpv.MpvEventID.FILE_LOADED:
            self._busy = False
            self.loaded.emit()
        elif eid == -1:
            self.failed.emit(self.error or tr("This file can't be played."))

    # ---------------------------------------------------------------- drawing
    def initializeGL(self):
        self.ctx = mpv.MpvRenderContext(self.m, "opengl", opengl_init_params={"get_proc_address": self._fn})
        self.ctx.update_cb = self._render.emit
        if self._pending:
            args, self._pending = self._pending, None
            QTimer.singleShot(0, lambda: self.load(*args))

    def _on_render(self):
        if self.ctx is not None and not self.closed and self.ctx.update():
            self.update()

    def paintGL(self):
        if self.ctx is None or self.closed:
            return
        r = self.devicePixelRatioF()
        w, h = max(1, round(self.width() * r)), max(1, round(self.height() * r))
        self.ctx.render(flip_y=True, block_for_target_time=False,
                        opengl_fbo={"w": w, "h": h, "fbo": self.defaultFramebufferObject()})

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def mouseDoubleClickEvent(self, e):
        """The second press of a double click: clicked isn't sent again (the first one was)."""
        if e.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()

    # ---------------------------------------------------------------- commands
    def load(self, path: str, start: float = 0.0, paused: bool = True, pieces: list | None = None):
        """The file, or pieces of it one after another (the editor's timeline)."""
        if self.ctx is None:
            self._pending = (path, start, paused, pieces)
            return
        self.path = path
        self.error = ""
        self.time, self.duration = 0.0, 0.0
        self.m.pause = paused
        self.set_sound(1)                   # a mix set for the last file may name tracks this one hasn't
        try:
            self.m.command("loadfile", edl_url(path, pieces) if pieces else path, "replace", "-1",
                           f"start={start:.3f}")
        except (mpv.ShutdownError, SystemError) as e:
            self.failed.emit(str(e))

    def unload(self):
        try:
            self.m.command("stop")
        except Exception:
            pass
        self.path = ""

    def set_paused(self, paused: bool):
        try:
            self.m.pause = paused
        except Exception:
            pass

    def toggle(self):
        self.set_paused(not self.paused)

    def seek(self, t: float):
        """Exact seek; while one is under way only the newest wish is kept, so scrubbing never falls behind."""
        if not self.path:
            return
        self._next = max(0.0, min(t, self.duration or t))
        if not self._busy:
            self._seek_now()

    def _seek_now(self):
        t, self._next = self._next, None
        if t is None:
            return
        self._busy = True
        self._guard.start()
        try:
            self.m.command("seek", f"{max(0.0, t - 0.0005):.6f}", "absolute+exact")
        except Exception:
            self._busy = False

    def _unstick(self):
        self._busy = False
        if self._next is not None:
            self._seek_now()

    def step(self, frames: int):
        try:
            self.m.command("frame-step" if frames > 0 else "frame-back-step")
        except Exception:
            pass

    def set_sound(self, track: int | None, graph: str = ""):
        """track: mpv's audio id (1, 2, 3…) or None for no sound; or graph: tracks mixed by libavfilter, from [aid1]…
        to [ao] (each at its own volume). A change takes effect as it plays: the picture goes on."""
        try:
            if graph:
                if self.m["lavfi-complex"] != graph:
                    self.m["lavfi-complex"] = graph
                return
            if self.m["lavfi-complex"]:
                self.m["lavfi-complex"] = ""
                self.m.aid = "no"           # mpv still holds the track chosen before the mix: same again would do nothing
            self.m.aid = "no" if track is None else str(track)
        except Exception:
            pass

    def set_speed(self, v: float):
        try:
            if abs(float(self.m.speed or 1.0) - v) > 1e-6:
                self.m.speed = v
        except Exception:
            pass

    def set_volume(self, v: float):
        try:
            self.m.volume = max(0.0, min(150.0, v))
        except Exception:
            pass

    def set_crop(self, rect: str):
        """Show only part of the picture ("607x1080+656+0", in the video's pixels), as an upright export will be;
        "" shows all of it."""
        try:
            if self.m["video-crop"] != rect:
                self.m["video-crop"] = rect
        except Exception:
            pass

    # ---------------------------------------------------------------- the editor's changes, seen and heard as it plays
    def _external(self, kind: str, path: str) -> int | None:
        """The id mpv gave a file added as an extra track."""
        want = os.path.normcase(os.path.normpath(path))
        try:
            for t in self.m.track_list or []:
                if t.get("type") == kind and t.get("external") and \
                        os.path.normcase(os.path.normpath(str(t.get("external-filename", "")))) == want:
                    return int(t["id"])
        except Exception:
            pass
        return None

    def add_audio(self, path: str) -> int | None:
        """Another sound file beside the clip's tracks (music under it): its audio id, for a mix to name."""
        if not self.path or not path:
            return None
        aid = self._external("audio", path)
        if aid is not None:
            return aid
        try:
            self.m.command("audio-add", path, "auto")
        except Exception:
            return None
        return self._external("audio", path)

    def remove_audio(self, aid: int | None):
        if aid is not None:
            try:
                self.m.command("audio-remove", str(aid))
            except Exception:
                pass

    def set_subtitles(self, path: str):
        """Captions from an SRT file, in the clip's time ("" for none). Added again each time: the file changes."""
        try:
            for t in self.m.track_list or []:
                if t.get("type") == "sub" and t.get("external"):
                    self.m.command("sub-remove", str(t["id"]))
            if path and self.path:
                self.m.command("sub-add", path, "select", "Captions")
        except Exception:
            pass

    def set_sub_font(self, family: str, folder: str = ""):
        """The captions' font (a line at a time), and the folder of fonts added to Hindsight it may be in."""
        for name, value in (("sub-fonts-dir", folder), ("sub-font", family or "EG Tessel")):
            try:
                if value and str(self.m[name] or "") != value:
                    self.m[name] = value
            except Exception:
                pass

    def set_colour(self, bright: int, contrast: int, sat: int):
        """As the saved file's colour will be, near enough (mpv's own scale)."""
        for name, v in (("brightness", bright * 0.25), ("contrast", contrast * 0.5), ("saturation", sat)):
            try:
                if abs(float(self.m[name] or 0) - v) > 0.01:
                    self.m[name] = max(-100.0, min(100.0, v))
            except Exception:
                pass

    def set_zoom(self, factor: float):
        """The picture shown a little closer (a zoom punch at a cut), 1 as it is."""
        z = 0.0 if factor <= 1.0005 else __import__("math").log2(factor)
        if abs(getattr(self, "_zoom", 0.0) - z) < 1e-4:
            return
        try:
            self.m["video-zoom"] = z
            self._zoom = z
        except Exception:
            pass

    def set_filters(self, graph: str):
        """Picture filters from libavfilter (a colour look, sharper, parts hidden), "" for none.

        They take pictures in memory, not on the graphics card: while any are on, the decoder copies its pictures
        back (a little more work), and when they're off again it keeps them on the card."""
        want = f"lavfi=[{graph}]" if graph else ""
        if getattr(self, "_vf", "") == want:
            return
        self._hw_copy(bool(graph))
        try:
            self.m["vf"] = want
            self._vf = want
            self._vf_tries = 0
        except Exception:
            self._vf = ""

    def _hw_copy(self, on: bool):
        if getattr(self, "_copying", False) == on:
            return
        for mode in (("auto-copy-safe", "auto-copy") if on else ("auto-safe",)):
            try:
                self.m["hwdec"] = mode
                self._copying = on
                return
            except Exception:
                continue

    def _filters_again(self):
        """The filters were put on while the decoder still gave pictures on the card: they're set again (a few times
        at most) once it gives them in memory."""
        want = getattr(self, "_vf", "")
        if self.closed or not want or getattr(self, "_vf_tries", 0) >= 3:
            return
        self._vf_tries = getattr(self, "_vf_tries", 0) + 1

        def again():
            if self.closed or getattr(self, "_vf", "") != want:
                return
            try:
                self.m["vf"] = ""
                self.m["vf"] = want
            except Exception:
                pass
        QTimer.singleShot(150, again)

    def set_text(self, text: str, where: str = "bottom", aspect: float = 16 / 9):
        """Words on the picture, where and as big as Text puts them in the saved file (aspect: the picture's shape,
        cropped or not, to find it in the window); "" takes them away."""
        self._text = (text, where, aspect)
        try:
            if not text:
                self.m.command("osd-overlay", 63, "none", "")
                return
            wa = max(0.1, self.width() / max(1, self.height()))
            ry = 720.0
            rx = ry * wa
            if aspect > wa:                             # the picture fills the width, bars above and below
                vw, vh = rx, rx / aspect
            else:
                vw, vh = ry * aspect, ry
            left, top = (rx - vw) / 2, (ry - vh) / 2
            size, m = vh * 0.055, vh * 0.05
            an, x, y = {"top": (8, left + vw / 2, top + m), "bottom": (2, left + vw / 2, top + vh - m),
                        "tl": (7, left + m, top + m), "tr": (9, left + vw - m, top + m),
                        "bl": (1, left + m, top + vh - m), "br": (3, left + vw - m, top + vh - m)}.get(
                where, (2, left + vw / 2, top + vh - m))
            safe = text.replace("\\", "⧵").replace("{", "(").replace("}", ")").replace("\n", " ")
            data = (f"{{\\an{an}\\pos({x:.1f},{y:.1f})\\fnEG Tessel\\b1\\fs{size:.1f}\\bord{size * 0.12:.1f}"
                    f"\\shad0\\1c&HFFFFFF&\\3c&H000000&\\3a&H40&}}{safe}")
            self.m.command("osd-overlay", 63, "ass-events", data, 0, int(ry), 0, "no", "no")
        except Exception:
            pass

    def resizeGL(self, w, h):
        t = getattr(self, "_text", None)
        if t and t[0]:
            self.set_text(*t)

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.makeCurrent()
            if self.ctx is not None:
                self.ctx.free()
                self.ctx = None
            self.doneCurrent()
        except Exception:
            pass
        try:
            self.m.terminate()
        except Exception:
            pass
