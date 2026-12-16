"""The window: no title bar, only Windows' three buttons at the top right; the pages on a left rail; a slim status bar."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import time
from ctypes import wintypes

from PySide6.QtCore import (QByteArray, QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation, QRectF, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QCursor, QGuiApplication, QPainter
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox,
                               QApplication, QComboBox, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QStackedWidget, QTextEdit,
                               QVBoxLayout, QWidget)

from . import eg_theme as theme
from . import look
from .capture_page import CapturePage
from .clips_page import ClipsPage
from .mic_page import MicPage
from .settings_page import SettingsPage
from .chrome import BAND, Chrome
from .engine import size_text
from . import hotkeys, sources
from .hotkeys import Bindings, Hotkeys
from .pip import PipWindow, leave_out_of_capture
from .preview import Preview
from .widgets import Rail, Segmented, Toast, ms
from .i18n import tr, trn

PAGES = [("record", tr("Capture"), tr("Capture")), ("clips", tr("Clips"), tr("Clips")), ("mic", tr("Microphone"), tr("Microphone"))]
BOTTOM = [("folder", "folder", tr("Open the folder with your clips")), ("settings", "settings", tr("Settings"))]
HOTKEYS = {"save": "hotkey_save", "save_30": "hotkey_save_30", "save_120": "hotkey_save_120",
           "record": "hotkey_record", "record_sound": "hotkey_record_sound",
           "replay": "hotkey_replay", "marker": "hotkey_marker",
           "screenshot": "hotkey_screenshot", "screenshot_area": "hotkey_screenshot_area", "pip": "hotkey_pip", "pause": "hotkey_pause", "mute": "hotkey_mute",
           "panel": "hotkey_panel", "fps": "hotkey_fps"}
INTERACTIVE = (QAbstractButton, QComboBox, QLineEdit, QAbstractSlider, QAbstractSpinBox, QAbstractItemView, QTextEdit,
               Segmented)


class Dot(QWidget):
    """The status bar's state light."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(10, 10)
        self.role = "dim"
        theme.notifier.changed.connect(self.update)

    def set_role(self, role: str):
        if role != self.role:
            self.role = role
            self.update()

    def paintEvent(self, e):
        k = theme.tokens()
        c = {"good": k.good, "bad": k.bad, "warn": k.warn, "info": k.info}.get(self.role, k.text3)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawEllipse(QRectF(1, 1, 8, 8))


class StatusBar(QWidget):
    """27 px: what is happening on the left; the encoder and the free space on the right."""

    def __init__(self, settings, engine):
        super().__init__()
        self.setObjectName("statusBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedHeight(27)
        self.s, self.engine = settings, engine
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(8)
        self.dot = Dot()
        self.state = theme.label("", "Caption")
        self.state.setFont(look.tabular("Caption"))
        self.encoder = theme.label("", "Caption")
        self.space = theme.label("", "Caption")
        lay.addWidget(self.dot)
        lay.addWidget(self.state)
        lay.addStretch(1)
        lay.addWidget(self.encoder)
        sep = QLabel("·")
        sep.setFont(theme.font("Caption"))
        lay.addWidget(sep)
        lay.addWidget(self.space)
        self._space_at = 0.0
        self._timer = QTimer(self, interval=1000, timeout=self.refresh)
        engine.stateChanged.connect(self.refresh)
        settings.changed.connect(lambda k: k in ("folder", "encoder", "codec") and self.refresh(True))
        self.refresh(True)

    def refresh(self, space: bool = False):
        e = self.engine
        if e.recording:
            t = int(e.recorded_seconds())
            self.dot.set_role("warn" if e.paused else "bad")
            text = f"{tr('Paused') if e.paused else tr('Recording')}  {t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}"
            if e.replay_active:
                text += tr("  ·  Instant replay on")
        elif e.busy_text:
            self.dot.set_role("warn")
            text = e.busy_text
        elif e.replay_starting:
            self.dot.set_role("warn")
            secs = int(e.buffered_seconds())
            text = tr("Instant replay starting again  ·  {value}:{value2:02d} kept", value=secs // 60, value2=secs % 60) if secs else                 tr("Starting instant replay…")
        elif e.replay_active:
            self.dot.set_role("good")
            secs = int(e.buffered_seconds())
            text = tr("Instant replay on  ·  {value}:{value2:02d} kept", value=secs // 60, value2=secs % 60)
        elif not e.ready:
            self.dot.set_role("dim")
            text = tr("Getting ready…")
        else:
            self.dot.set_role("dim")
            text = tr("Ready")
        self.state.setText(text)
        self.encoder.setText(e.encoder_summary())
        live = e.recording or e.replay_active or e.replay_starting or bool(e.busy_text) or not e.ready
        if live and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()              # nothing changes: no timer, no work
        if space or time.monotonic() - self._space_at > 30:
            self._space_at = time.monotonic()
            folder = self.s.output_folder()
            try:
                free = shutil.disk_usage(folder).free
                drive = os.path.splitdrive(str(folder))[0] or str(folder)
                self.space.setText(tr("{size_text} free on {drive}", size_text=size_text(free), drive=drive))
            except OSError:
                self.space.setText("")

    def showEvent(self, e):
        self.refresh()

    def hideEvent(self, e):
        self._timer.stop()


class MainWindow(QWidget):
    quitRequested = Signal()
    pipChanged = Signal(bool)              # picture in picture opened or closed

    def __init__(self, settings, engine, library, tray=None):
        super().__init__()
        self.s, self.engine, self.library = settings, engine, library
        self.tray = tray
        self.setObjectName("main")
        self.setWindowTitle(tr("Hindsight"))
        self.setWindowIcon(look.app_icon())
        self.setMinimumSize(980, 640)
        self.resize(1260, 820)
        self.hotkeys: Hotkeys | None = None
        self._told_tray = False
        self._snip = None                       # a screenshot of an area being taken (True: its pictures still coming)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.rail = Rail(PAGES, BOTTOM)
        root.addWidget(self.rail)
        right = QWidget()
        right.setObjectName("page")
        right.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.stack = QStackedWidget()
        rl.addWidget(self.stack, 1)
        self.status = StatusBar(settings, engine)
        rl.addWidget(self.status)
        root.addWidget(right, 1)

        self.preview = Preview(engine, settings)
        from .clickkeys import ClicksAndKeys
        self.clickkeys = ClicksAndKeys(settings, engine, self)      # Settings › Video › Show clicks and keys
        self.pip: PipWindow | None = None
        sources.include_own = not settings["hide_from_capture"]     # Record Hindsight's windows: they can be chosen
        self.capture = CapturePage(settings, engine, library, self.preview)
        self.capture.pipRequested.connect(self.toggle_pip)
        self.pipChanged.connect(self.capture.set_pip)
        self.toast = None
        self.clips = ClipsPage(settings, library, self.notify)
        self.clips.goCapture.connect(lambda: self.go(0))
        self.mic = MicPage(settings, library, self.notify)
        from .gamepad import Gamepads
        self.pads = Gamepads(settings)
        self.settings_page = SettingsPage(settings, engine, self.notify,
                                          lambda: self.hotkeys.failed if self.hotkeys is not None else [], self.pads)
        for w in (self.capture, self.clips, self.mic, self.settings_page):
            self.stack.addWidget(w)

        self.toast = Toast(self.stack)
        self.chrome = Chrome(self, self._drag_at)

        self.rail.changed.connect(self.go)
        self.rail.extra.connect(self._extra)
        self.capture.showClips.connect(lambda: self.go(1))
        self.capture.openClip.connect(self.open_clip)
        self.capture.latestMenu.connect(self.clips.menu_for_path)
        self.capture.hidden_paths = lambda: set(self.clips.pending)
        self.clips.pendingChanged.connect(self.capture.fill_latest)
        self.clips.goOpen.connect(self.open_clip)
        self.clips.editor.fullScreenWanted.connect(self.set_picture_only)
        self._before_full = None
        self.capture.showSettings.connect(self.show_settings)
        engine.notice.connect(self._notice)
        self.pads.action.connect(self._pad)
        engine.saved.connect(lambda path, kind: library.add(path))
        engine.saved.connect(self._announce)
        self.settings_page.library = library
        self.note = None
        self.panel = None                       # the panel over the game (Alt+F11), made when first opened
        from .fps import FpsCounter
        self.fps = FpsCounter(settings)
        from .padlog import Log
        self.inputs = Log(settings)             # the controller's command history, read only while it's on
        engine.inputs = self.inputs
        self.settings_page.inputs = self.inputs
        self.inputs.keep_from = engine.inputs_keep_from
        self._live_inputs = None
        self._inputs_live()
        settings.changed.connect(self._setting_changed)
        # clips and recordings kept under the size and time chosen in Settings › Files; and a newer version, if asked
        from .storage import Keeper
        self.keeper = Keeper(settings, library, self.notify,
                             lambda: {*self.clips.pending, self.clips.editor.item.path if self.clips.editor.item else ""})
        from . import updates
        self.updater = updates.updater = updates.Updater(settings, self.notify)
        QTimer.singleShot(8000, lambda: updates.daily(settings))

        self.page_keys = Bindings(settings, self, {"key_page_capture": lambda: self.go(0), "key_page_clips": lambda: self.go(1),
                                                   "key_page_mic": lambda: self.go(2),
                                                   "key_settings": lambda: self.show_settings("")},
                                  Qt.ShortcutContext.WindowShortcut)
        self.settings_page.listening.connect(self._keys_listening)
        self._rail_tips()
        self._restore_geometry()
        # the keys that work everywhere, from the start: also when Hindsight starts in the tray (with Windows) and its
        # window isn't shown until it's opened from there. Windows sends them to the window, which is made now without
        # being shown. (Once started: by then the tray is up and the window shown or not, for what's said if keys fail.)
        QTimer.singleShot(0, self._register_keys)

    # ---------------------------------------------------------------- pages
    def go(self, i: int):
        self.clips.editor.set_full(False)
        self.rail.set_current(i)
        self._show_page(self.stack.widget(i))

    def show_settings(self, section: str = ""):
        self.clips.editor.set_full(False)
        self.rail.choose_bottom("settings")
        self._show_page(self.settings_page)
        if hasattr(self.settings_page, "show_section") and section:
            self.settings_page.show_section(section)

    def go_to(self, where: str):
        """A page by number (0 Capture, 1 Clips, 2 Microphone) or "settings", "settings:keys" (a section)."""
        if where.isdigit():
            self.go(int(where))
        elif where.startswith("settings"):
            self.show_settings(where.partition(":")[2])

    def open_clip(self, path: str):
        self.go(1)
        self.clips.open(path)

    def _show_page(self, page: QWidget):
        if self.stack.currentWidget() is page:
            return
        self.stack.setCurrentWidget(page)
        d = ms(theme.NORMAL)
        if not d:
            return
        # Windows 11's page entrance: up from a little below, fading in
        fx = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(fx)
        fade = QPropertyAnimation(fx, b"opacity", page)
        fade.setDuration(d)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        rise = QPropertyAnimation(page, b"pos", page)
        rise.setDuration(theme.SLOW)
        c = QEasingCurve(QEasingCurve.Type.BezierSpline)
        x1, y1, x2, y2 = theme.EASE["enter"]
        c.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))
        rise.setEasingCurve(c)
        rise.setStartValue(QPoint(0, 24))
        rise.setEndValue(QPoint(0, 0))

        def done():
            if page.graphicsEffect() is fx:
                page.setGraphicsEffect(None)
            page.move(0, 0)
        fade.finished.connect(done)
        fade.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        rise.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _extra(self, key: str):
        if key == "settings":
            self.show_settings("")
        elif key == "folder":
            os.startfile(str(self.s.output_folder()))

    # ---------------------------------------------------------------- messages
    def _notice(self, text: str, kind: str, path: str):
        if path:
            self.toast.show_message(text, kind, tr("Show"), lambda: self.open_clip(path))
        else:
            self.toast.show_message(text, kind)

    def _announce(self, path: str, kind: str):
        """Something was saved: a chime, and a note on the screen when Hindsight isn't the window in front."""
        from . import overlay
        if self.s["notify_sound"]:
            overlay.play_chime()
        if not self.s["notify_overlay"] or (self.isVisible() and self.isActiveWindow()):
            return
        detail = {"clip": tr("In Clips"), "recording": tr("In Recordings"), "screenshot": tr("In Screenshots")}.get(kind, "")
        try:
            secs = float(json.loads(open(path + ".json", encoding="utf-8").read()).get("duration", 0))
            if secs > 0:
                s = int(round(secs))
                detail = f"{s // 60}:{s % 60:02d}  ·  {detail}"
        except (OSError, ValueError):
            pass
        if self.note is None:
            self.note = overlay.SavedNote()
        self.note.show_saved(kind, detail, QGuiApplication.screenAt(QCursor.pos()))

    def notify(self, text: str, kind: str = "info", action: str = "", callback=None):
        if self.toast is not None:
            self.toast.show_message(text, kind, action, callback)

    def toggle_panel(self):
        if self.panel is None:
            from .gamepanel import GamePanel
            self.panel = GamePanel(self)
        self.panel.toggle()

    def shutdown(self):
        self.fps.shutdown()
        if self._live_inputs is not None:
            self._live_inputs.close()
        self.inputs.shutdown()
        if self.panel is not None:
            self.panel.close_panel(False)
            self.panel.close()
        if self.pip is not None:
            self.pip.close()
        self.preview.shutdown()
        self.clips.shutdown()
        self.mic.shutdown()

    # ---------------------------------------------------------------- picture in picture
    def toggle_pip(self):
        if self.pip is not None:
            self.pip.close()
        else:
            self.pip = PipWindow(self.preview, self.engine, self.s)
            self.pip.openApp.connect(self.bring_up)
            self.pip.closed.connect(self._pip_closed)
            self.pip.show()
            self.pipChanged.emit(True)

    def _pip_closed(self):
        self.pip = None
        self.pipChanged.emit(False)

    # ---------------------------------------------------------------- keys that work everywhere
    def _register_keys(self):
        if self.hotkeys is None:
            self.hotkeys = Hotkeys(int(self.winId()), self._hotkey)
        failed = self.hotkeys.set({name: self.s[key] for name, key in HOTKEYS.items()})
        if not failed:
            return
        keys = ", ".join(failed)
        text = trn("{keys} is already used by another program, so it won't work here. Choose other keys in Settings.",
                   "{keys} are already used by another program, so they won't work here. Choose other keys in Settings.",
                   len(failed), keys=keys)
        if self.isVisible():
            if not self.settings_page.isVisible():      # on the settings page it's said beside the keys
                self.notify(text, "warn", tr("Settings"), lambda: self.show_settings("keys"))
        elif self.tray is not None and self.tray.isVisible():
            # started in the tray: a note in the window would wait unseen while the keys do nothing in the game
            self.tray.say(text, lambda: (self.show_settings("keys"), self.bring_up()))

    def _rail_tips(self):
        """The rail's tooltips, with the keys chosen in Settings."""
        keys = ("key_page_capture", "key_page_clips", "key_page_mic")
        self.rail.pages = [(g, t, theme.tip(t, hotkeys.tip(self.s, k))) for (g, t, _), k in zip(PAGES, keys)]
        self.rail.bottom = [BOTTOM[0], ("settings", "settings", theme.tip(tr("Settings"), hotkeys.tip(self.s, "key_settings")))]

    def _keys_listening(self, on: bool):
        """A key field in Settings waits for keys: let the keys that work everywhere go meanwhile, so they reach it."""
        if self.hotkeys is None:
            return
        if on:
            self.hotkeys.clear()
        else:
            self._register_keys()

    def _hotkey(self, name: str):
        e = self.engine
        if name == "save":
            e.save_clip()
        elif name == "save_30":
            e.save_clip(30)
        elif name == "save_120":
            e.save_clip(120)
        elif name == "record":
            e.stop_recording() if e.recording else e.start_recording()
        elif name == "record_sound":
            e.stop_recording() if e.recording else e.start_recording(sound_only=True)
        elif name == "replay":
            e.stop_replay() if e.replay_active or e.replay_starting else e.start_replay()
        elif name == "marker":
            e.add_marker()
        elif name == "screenshot":
            e.screenshot()
        elif name == "screenshot_area":
            self.shoot_area()
        elif name == "pip":
            self.toggle_pip()
        elif name == "pause":
            if e.recording:
                e.toggle_pause()
                self._note("paused" if e.paused else "resumed", "")
            else:
                e.toggle_pause()                        # says that pausing is for recordings
        elif name == "mute":
            e.toggle_mute()
            self._note("mic_off" if self.s["mic_muted"] else "mic_on",
                       tr("Silence on its track") if self.s["mic_muted"] else "")
        elif name == "panel":
            self.toggle_panel()
        elif name == "fps":
            self.s.set("fps_counter", not self.s["fps_counter"])

    def shoot_area(self):
        """A screenshot of an area: every screen held still (its picture), a part dragged out on one, kept."""
        if self._snip is not None:
            return
        self._snip = True
        self.engine.freeze(self._frozen)

    def _frozen(self, pictures: dict, name: str):
        from .region import SnipChooser
        c = SnipChooser(pictures) if pictures else None
        if c is None or not c.start():
            self._snip = None
            self.engine.notice.emit(tr("The screenshot couldn't be taken."), "bad", "")
            return
        self._snip = c
        c.chosen.connect(lambda dev, part: self._snipped(pictures, name, dev, part))

    def _snipped(self, pictures: dict, name: str, dev: int, part):
        self._snip = None
        if part is not None and dev in pictures:
            from . import shots
            self.engine.save_picture(shots.crop(pictures[dev], part), name)

    def _pad(self, setting: str):
        """A controller's buttons for one of the keys that work everywhere."""
        name = next((n for n, k in HOTKEYS.items() if "pad_" + k == setting), None)
        if name:
            self._hotkey(name)

    def _note(self, kind: str, detail: str):
        """The small note in the corner of the screen, for what a key did while a game is in front."""
        from . import overlay
        if not self.s["notify_overlay"] or (self.isVisible() and self.isActiveWindow()):
            return
        if self.note is None:
            self.note = overlay.SavedNote()
        self.note.show_saved(kind, detail, QGuiApplication.screenAt(QCursor.pos()))

    def _setting_changed(self, key: str):
        if key == "hide_from_capture":
            leave_out_of_capture(self, bool(self.s["hide_from_capture"]))
            sources.include_own = not self.s["hide_from_capture"]
        if key in ("inputs_on", "inputs_live"):
            self._inputs_live()
        if key in HOTKEYS.values() and self.hotkeys is not None:
            self._register_keys()
        elif key in self.page_keys.shortcuts:
            self._rail_tips()
        elif key in ("theme", "accent"):
            theme.apply(QApplication.instance(), theme=self.s["theme"], accent=self.s["accent"])
            self.chrome.colours()

    def _inputs_live(self):
        """The command history at the side of the screen while playing (Settings › Keys › Controller)."""
        want = bool(self.s["inputs_on"] and self.s["inputs_live"]) and self.inputs.available()
        if want and self._live_inputs is None:
            from .padview import LiveView
            self._live_inputs = LiveView(self.inputs, self.s)
        if self._live_inputs is not None:
            self._live_inputs.setVisible(want)

    # ---------------------------------------------------------------- the window
    def _drag_at(self, p: QPoint) -> bool:
        """Empty space that moves the window: the rail's, and the top band over anything that isn't a control."""
        rp = self.rail.mapFrom(self, p)
        if self.rail.rect().contains(rp):
            return self.rail.empty_at(QPointF(rp))
        if p.y() >= BAND:
            return False
        w = self.childAt(p)
        while w is not None and w is not self:
            if isinstance(w, INTERACTIVE) and w.isEnabled():
                return False
            if w.focusPolicy() != Qt.FocusPolicy.NoFocus and not isinstance(w, (QAbstractScrollArea, QStackedWidget)) \
                    and not (w.parentWidget() and isinstance(w.parentWidget(), QAbstractScrollArea)):
                return False
            w = w.parentWidget()
        return True

    def nativeEvent(self, event_type, message):
        if bytes(event_type) == b"windows_generic_MSG":
            addr = int(message)
            if self.hotkeys is not None and self.hotkeys.native(wintypes.MSG.from_address(addr)):
                return True, 0
            r = self.chrome.native(addr)
            if r is not None:
                return True, r
        return super().nativeEvent(event_type, message)

    def event(self, e):
        if e.type() == QEvent.Type.WinIdChange and self.hotkeys is not None:
            QTimer.singleShot(0, self._window_remade)
        return super().event(e)

    def _window_remade(self):
        """Qt made the window again (the editor's first video view turns on OpenGL drawing for it; see Chrome). The
        keys that work everywhere and leaving it out of captures belonged to the old one: Windows dropped both with it,
        so Alt+F10 and the others did nothing until Hindsight started again."""
        leave_out_of_capture(self, bool(self.s["hide_from_capture"]))
        self.hotkeys.clear()
        self.hotkeys.hwnd = int(self.winId())
        self._register_keys()

    def showEvent(self, e):
        super().showEvent(e)
        leave_out_of_capture(self, bool(self.s["hide_from_capture"]))
        if not self.chrome.framed:
            self.chrome.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.toast.isVisible():
            self.toast.place()

    def set_picture_only(self, on: bool):
        """The clip editor's full screen: the window covers its screen with the picture alone (no rail, status bar or
        window buttons), then goes back to the size and place it had."""
        if on:
            if self._before_full is None:
                self._before_full = (self.isMaximized(), self.geometry(),
                                     [(w, w.isVisible()) for w in (self.rail, self.status)])
                for w, _ in self._before_full[2]:
                    w.hide()
            self.showFullScreen()
            return
        if self._before_full is None:
            return
        maxed, geometry, shown = self._before_full
        self._before_full = None
        for w, was in shown:
            w.setVisible(was)
        if maxed:
            self.showMaximized()
        else:
            self.showNormal()
            if self.geometry() != geometry:
                self.setGeometry(geometry)

    def _restore_geometry(self):
        g = self.s["geometry"]
        if g:
            try:
                self.restoreGeometry(QByteArray.fromHex(g.encode("ascii")))
            except (ValueError, UnicodeError):
                pass

    def closeEvent(self, e):
        self.clips.editor.set_full(False)
        self.s.set("geometry", bytes(self.saveGeometry().toHex()).decode("ascii"))
        if self.s["close_to_tray"] and self.tray is not None and self.tray.isVisible() and not getattr(self, "_quitting", False):
            e.ignore()
            self._put_away()
            self.hide()
            if not self._told_tray:
                self._told_tray = True
                busy = self.engine.replay_active or self.engine.recording
                self.tray.say((tr("Instant replay keeps going. ") if busy else "") +
                              tr("Open it again from the notification area, or quit it there."),
                              title=tr("Hindsight is still running"), ms=4000)
            return
        e.accept()
        self.quitRequested.emit()

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self._put_away()
        super().changeEvent(e)

    def _put_away(self):
        """The window closed to the tray or minimized: a clip open in the editor stops (its changes kept) and the
        window comes back on Capture or the clips, as chosen in Settings › Startup; or it's left as it is."""
        where = self.s["hide_clip"]
        clips = self.clips
        if where == "stay" or clips.stack.currentWidget() is not clips.editor or clips.editor.item is None:
            return
        clips.editor.close_clip()                   # paused, the timeline kept, back to the list (which unloads it)
        if where != "clips" and self.stack.currentWidget() is clips:      # (Settings shown over it: stays shown)
            self.go(0)

    def bring_up(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
