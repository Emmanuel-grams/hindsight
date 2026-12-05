"""Starts Hindsight: one copy at a time, the EG look before the first window, the engine, the tray icon."""
from __future__ import annotations

import ctypes
import os
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import eg_theme as theme
from . import look

INSTANCE = "Hindsight-" + os.environ.get("USERNAME", "user")
OLD_INSTANCE = "EG-Recorder-" + os.environ.get("USERNAME", "user")     # a copy still running under its old name


def _already_running(msg: bytes = b"show", name: str = INSTANCE) -> bool:
    """Another copy is open: ask it to come forward (or something else)."""
    s = QLocalSocket()
    s.connectToServer(name)
    if s.waitForConnected(300):
        s.write(msg)
        s.flush()
        s.waitForBytesWritten(300)
        s.disconnectFromServer()
        return True
    return False


def _quit_running(wait: float = 120.0, name: str = INSTANCE) -> None:
    """--quit: the running copy closes as if Quit was chosen (a recording is finished and saved first); returns once
    it has gone, or after `wait` seconds. The installer and uninstaller use it."""
    import time
    if not _already_running(b"quit", name):
        return
    end = time.monotonic() + wait
    while time.monotonic() < end:
        time.sleep(0.25)
        s = QLocalSocket()
        s.connectToServer(name)
        if not s.waitForConnected(250):
            return
        s.disconnectFromServer()


class Tray(QSystemTrayIcon):
    def __init__(self, app, engine, settings):
        super().__init__(look.app_icon(), app)
        self.engine, self.s = engine, settings
        self.window = None
        self.setToolTip("Hindsight")
        m = self.menu = QMenu()
        self.a_show = m.addAction("Open Hindsight")
        m.addSeparator()
        self.a_save = m.addAction("Save clip")
        self.a_rec = m.addAction("Start recording")
        self.a_rec_sound = m.addAction("Record sound only")
        self.a_replay = m.addAction("Instant replay")
        self.a_replay.setCheckable(True)
        self.a_pip = m.addAction("Picture in picture")
        self.a_pip.setCheckable(True)
        m.addSeparator()
        self.a_folder = m.addAction("Open the clips folder")
        m.addSeparator()
        self.a_quit = m.addAction("Quit Hindsight")
        self.setContextMenu(m)
        self.a_save.triggered.connect(lambda: engine.save_clip())
        self.a_rec.triggered.connect(lambda: engine.stop_recording() if engine.recording else engine.start_recording())
        self.a_rec_sound.triggered.connect(lambda: engine.start_recording(sound_only=True))
        self.a_replay.triggered.connect(lambda on: engine.start_replay() if on else engine.stop_replay())
        self.a_folder.triggered.connect(lambda: os.startfile(str(settings.output_folder())))
        m.aboutToShow.connect(self._update)
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        self.activated.connect(self._activated)
        engine.stateChanged.connect(self._update)
        self._update()

    def _update(self):
        e = self.engine
        self.a_save.setText(f"Save clip\t{self.s['hotkey_save']}")
        self.a_save.setEnabled(e.replay_active)
        self.a_rec.setText(("Stop recording" if e.recording else "Start recording") + f"\t{self.s['hotkey_record']}")
        self.a_rec_sound.setText(f"Record sound only\t{self.s['hotkey_record_sound']}")
        self.a_rec_sound.setVisible(not e.recording)
        self.a_replay.setChecked(e.replay_active or e.replay_starting)
        tip = "Hindsight"
        if e.recording:
            tip += " — recording"
        elif e.replay_active:
            tip += " — instant replay on"
        self.setToolTip(tip)

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) and self.window:
            self.window.bring_up()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Hindsight")
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName("Hindsight")
    app.setOrganizationName("EG")
    app.setQuitOnLastWindowClosed(False)
    if "--quit" in argv:
        _quit_running()
        _quit_running(name=OLD_INSTANCE)
        return 0
    if _already_running():
        return 0
    from . import crashlog, updates
    crashlog.setup(updates.VERSION)
    server = QLocalServer()
    QLocalServer.removeServer(INSTANCE)
    server.listen(INSTANCE)

    # the first start after the new name: a copy still open as EG Recorder closes (saving a recording that runs),
    # then its settings, cache and clips folder move across
    from . import paths
    _quit_running(60.0, OLD_INSTANCE)
    paths.migrate()

    from .settings import Settings
    settings = Settings()
    if "--theme" in argv:                       # for screenshots: --theme light
        settings.values["theme"] = argv[argv.index("--theme") + 1]
    look.setup(app, settings)
    app.setWindowIcon(look.app_icon())

    from .engine import Engine
    from .library import Library
    from .mainwindow import MainWindow
    engine = Engine(settings)
    library = Library(settings)
    # into the log: the warnings and errors Hindsight shows, and a note the first time Hindsight itself goes wrong
    engine.notice.connect(lambda text, kind, _path: crashlog.write(f"{kind}: {text}") if kind in ("warn", "bad")
                          else None)
    crashlog.on_fault = lambda: engine.notice.emit(
        "Something went wrong inside Hindsight. What happened is in its log (Settings › About › Open the log folder).",
        "bad", "")
    tray = Tray(app, engine, settings) if QSystemTrayIcon.isSystemTrayAvailable() else None
    win = MainWindow(settings, engine, library, tray)
    if tray:
        tray.window = win
        tray.a_show.triggered.connect(win.bring_up)
        tray.a_quit.triggered.connect(lambda: quit_app())
        tray.a_pip.triggered.connect(lambda _=False: win.toggle_pip())
        win.pipChanged.connect(tray.a_pip.setChecked)
        tray.show()

    def quit_app():
        win._quitting = True
        win.close()
        app.quit()

    win.quitRequested.connect(app.quit)
    server.newConnection.connect(lambda: _incoming(server, win, quit_app))
    app.aboutToQuit.connect(win.shutdown)
    app.aboutToQuit.connect(engine.shutdown)
    app.aboutToQuit.connect(settings.save)
    app.aboutToQuit.connect(crashlog.closed)

    if "--page" in argv and argv.index("--page") + 1 < len(argv):
        QTimer.singleShot(0, lambda: win.go_to(argv[argv.index("--page") + 1]))
    hidden = "--tray" in argv or (settings["start_minimized"] and "--startup" in argv)
    if not hidden or tray is None:
        win.show()
    return app.exec()


DEV = not getattr(sys, "frozen", False)


def _dev_command(win, msg: str) -> bool:
    """tools/shot.py's commands for checking the design: pictures, themes, pressing buttons. Not in the packaged program."""
    if msg.startswith("shot "):                     # a picture of the window
        win.grab().save(msg[5:])
    elif msg.startswith("fonts "):                  # which typefaces the interface really uses (should be EG Tessel)
        from collections import Counter
        from PySide6.QtWidgets import QApplication, QMenu, QToolTip, QWidget
        used = Counter(w.fontInfo().family() for w in win.findChildren(QWidget))
        kinds = {k: QApplication.font(k).family() for k in ("QAbstractItemView", "QMenu", "QTipLabel", "QComboBox",
                                                             "QStatusBar", "QMessageBox")}
        lines = [f"{n:5}  {f}" for f, n in used.most_common()] + [f"{k}: {v}" for k, v in kinds.items()]
        lines.append(f"tooltip: {QToolTip.font().family()}  menu: {QMenu().fontInfo().family()}")
        open(msg[6:], "w", encoding="utf-8").write("\n".join(lines))
    elif msg.startswith("noteshot "):               # the saved-note (it is left out of screen captures on purpose)
        if win.note is not None:
            win.note.grab().save(msg[9:])
    elif msg.startswith("latency "):                # how long the preview takes to show a change (a test square flips colour)
        import time
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QWidget
        sq = QWidget(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                     Qt.WindowType.WindowDoesNotAcceptFocus)
        sq.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        sq.setGeometry(40, 40, 200, 200)
        sq.setStyleSheet("background:#ff0000")
        sq.show()
        st = {"want": None, "at": 0.0, "d": [], "n": 0, "frames": 0}
        pv = win.preview

        def seen():
            st["frames"] += 1
            img = pv.image
            if img.isNull() or st["want"] is None:
                return
            c = QColor(img.pixel(int(140 * img.width() / 1920), int(140 * img.width() / 1920)))
            if (c.green() > 200 and c.red() < 60) if st["want"] == "g" else (c.red() > 200 and c.green() < 60):
                st["d"].append(round((time.perf_counter() - st["at"]) * 1000))
                st["want"] = None

        def flip():
            st["n"] += 1
            g = st["n"] % 2 == 1
            sq.setStyleSheet(f"background:{'#00ff00' if g else '#ff0000'}")
            sq.repaint()
            st["want"], st["at"] = ("g" if g else "r"), time.perf_counter()

        def done():
            t.stop()
            pv.frame.disconnect(seen)
            sq.close()
            d = sorted(st["d"])
            open(msg[8:], "w").write(f"delays {st['d']} median {d[len(d) // 2] if d else None} missed {10 - len(d)} "
                                     f"frames/s {st['frames'] / 7.4:.1f}\n")
        pv.frame.connect(seen)
        t = QTimer(win, interval=700, timeout=flip)
        QTimer.singleShot(1000, t.start)
        QTimer.singleShot(1000 + 7400, done)
    elif msg.startswith("py "):                     # py <file> <expression>: its value, for finding faults
        path, expr = msg[3:].split(" ", 1)
        try:
            value = repr(eval(expr, {"win": win, "engine": win.engine, "s": win.s}))
        except Exception as e:                      # noqa: BLE001 - any fault is the answer here
            value = f"{type(e).__name__}: {e}"
        open(path, "w", encoding="utf-8").write(value)
    elif msg.startswith("pipshot "):                # picture in picture is left out of screen captures on purpose too
        if win.pip is not None:
            win.pip.grab().save(msg[8:])
    elif msg.startswith("theme "):
        win.s.set("theme", msg[6:])
    elif msg.startswith("set "):                    # set <setting> <JSON value>
        import json
        k, v = msg[4:].split(" ", 1)
        win.s.set(k, json.loads(v))
    elif msg.startswith("mictake "):                # show the microphone test of a known take
        win.mic.test_file(msg[8:])
    elif msg.startswith("size "):                   # resize the window for a picture
        w, h = (int(v) for v in msg[5:].split())
        win.showNormal()
        win.resize(w, h)
    elif msg.startswith("choose "):                 # choose this item in the visible list box that has it
        from PySide6.QtWidgets import QComboBox
        for b in win.findChildren(QComboBox):
            if b.isVisible() and b.findText(msg[7:]) >= 0:
                b.setCurrentIndex(b.findText(msg[7:]))
                break
    elif msg.startswith("press "):                  # press the visible button with this text
        from PySide6.QtWidgets import QAbstractButton
        for b in win.findChildren(QAbstractButton):
            if b.isVisible() and b.isEnabled() and msg[6:] in (b.text(), b.accessibleName()):
                b.click()
                break
    else:
        return False
    return True


def _incoming(server: QLocalServer, win, quit_app):
    c = server.nextPendingConnection()
    if c is None:
        return

    def read():
        msg = bytes(c.readAll()).decode("utf-8", "replace").strip()
        # what a second start (or the tray's jump list) asks for
        if msg == "quit":
            quit_app()
        elif msg.startswith("do "):                 # the same as pressing one of the keys that work everywhere
            win._hotkey(msg[3:])
        elif msg.startswith("open "):
            win.bring_up()
            win.open_clip(msg[5:])
        elif msg.startswith("page "):
            win.bring_up()
            win.go_to(msg[5:])
        elif DEV and _dev_command(win, msg):        # tools/shot.py, only when running from source
            pass
        else:
            win.bring_up()
    c.readyRead.connect(read)
    c.disconnected.connect(c.deleteLater)
