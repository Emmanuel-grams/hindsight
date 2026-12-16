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
from .i18n import tr

INSTANCE = "Hindsight-" + os.environ.get("USERNAME", "user")
OLD_INSTANCE = "EG-Recorder-" + os.environ.get("USERNAME", "user")     # a copy still running under its old name


# started with one of these (a Stream Deck button, a shortcut, a script), Hindsight does what the key would, in the copy
# that's running (or in a new one in the tray): Hindsight.exe --save-clip
COMMANDS = {"--save-clip": "save", "--save-30": "save_30", "--save-120": "save_120", "--record": "record",
            "--record-sound": "record_sound", "--replay": "replay", "--marker": "marker", "--screenshot": "screenshot",
            "--screenshot-area": "screenshot_area",
            "--pause": "pause", "--mute": "mute", "--panel": "panel", "--fps": "fps", "--pip": "pip"}


def command_of(argv: list[str]) -> str | None:
    """What the command line asks for ("save", "record_for 1800"), or None."""
    for i, a in enumerate(argv[1:], 1):
        if a in COMMANDS:
            return COMMANDS[a]
        if a == "--record-for" and i + 1 < len(argv):         # --record-for 30: minutes, then it stops by itself
            try:
                return f"record_for {max(1.0, float(argv[i + 1])) * 60:g}"
            except ValueError:
                return None
    return None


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
        self.setToolTip(tr("Hindsight"))
        m = self.menu = QMenu()
        self.a_show = m.addAction(tr("Open Hindsight"))
        m.addSeparator()
        self.a_save = m.addAction(tr("Save clip"))
        self.a_rec = m.addAction(tr("Start recording"))
        self.a_rec_sound = m.addAction(tr("Record sound only"))
        self.a_replay = m.addAction(tr("Instant replay"))
        self.a_replay.setCheckable(True)
        self.a_pip = m.addAction(tr("Picture in picture"))
        self.a_pip.setCheckable(True)
        m.addSeparator()
        self.a_folder = m.addAction(tr("Open the clips folder"))
        m.addSeparator()
        self.a_quit = m.addAction(tr("Quit Hindsight"))
        self.setContextMenu(m)
        self.a_save.triggered.connect(lambda: engine.save_clip())
        self.a_rec.triggered.connect(lambda: engine.stop_recording() if engine.recording else engine.start_recording())
        self.a_rec_sound.triggered.connect(lambda: engine.start_recording(sound_only=True))
        self.a_replay.triggered.connect(lambda on: engine.start_replay() if on else engine.stop_replay())
        self.a_folder.triggered.connect(lambda: os.startfile(str(settings.output_folder())))
        m.aboutToShow.connect(self._update)
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        self.activated.connect(self._activated)
        self._clicked = None                    # what a click on the last notification does
        self.messageClicked.connect(lambda: self._clicked and self._clicked())
        engine.stateChanged.connect(self._update)
        self._update()

    def say(self, text: str, clicked=None, title: str = "", ms: int = 6000):
        """A notification from the tray icon. clicked: what clicking it does (nothing if None)."""
        self._clicked = clicked
        self.showMessage(title or tr("Hindsight"), text, look.app_icon(), ms)

    def _update(self):
        e = self.engine
        self.a_save.setText(tr("Save clip\t{s}", s=self.s['hotkey_save']))
        self.a_save.setEnabled(e.replay_active)
        self.a_rec.setText((tr("Stop recording") if e.recording else tr("Start recording")) + f"\t{self.s['hotkey_record']}")
        self.a_rec_sound.setText(tr("Record sound only\t{s}", s=self.s['hotkey_record_sound']))
        self.a_rec_sound.setVisible(not e.recording)
        self.a_replay.setChecked(e.replay_active or e.replay_starting)
        tip = "Hindsight"
        if e.recording:
            tip += tr(" — recording")
        elif e.replay_active:
            tip += tr(" — instant replay on")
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
    if "--restart" in argv:                     # started again by Hindsight itself (a new language): the old one goes
        _quit_running(30.0)
    command = command_of(argv)
    if _already_running(f"do {command}".encode() if command else b"show"):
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
    hidden = "--tray" in argv or (settings["start_minimized"] and "--startup" in argv) or command is not None
    updated_page = updates.after_update(settings) if "--updated" in argv else ""
    if not updated_page and updates.at_start(settings, hidden):
        return 0                                # a newer version is being installed; it starts Hindsight again
    from . import i18n
    i18n.use(settings["language"])
    _qt_words(app, i18n.code)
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
        tr("Something went wrong inside Hindsight. What happened is in its log (Settings › About › Open the log folder)."),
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

    installing = []

    def update_now():
        """Restart now: the update downloaded is installed, and Hindsight comes back as it is."""
        got = updates.pending(settings)
        if engine.recording:
            win.notify(tr("Stop the recording first; then Restart now installs the update."), "warn")
        elif got and updates.install(got, "window" if win.isVisible() else "tray"):
            installing.append(got)
            quit_app()
        else:
            win.notify(tr("The update couldn't be started. It's downloaded again next time."), "warn")
            settings.set("update_ready", {})

    win.updater.quit_for_update = update_now

    def restart_now():
        """Restart now: Hindsight closes and starts again on Settings (a new language shows only after a start)."""
        if engine.recording:
            win.notify(tr("Stop the recording first; then Hindsight can start again."), "warn")
            return
        settings.save()
        import subprocess
        try:
            subprocess.Popen(_start_command(["--restart", "--page", "settings:appearance"]), cwd=str(paths.root()),
                             creationflags=0x00000008 | 0x00000200)     # on its own, not a child of this one
        except OSError:
            win.notify(tr("Hindsight couldn't start again. Quit it from the tray and open it again."), "warn")
            return
        quit_app()

    win.settings_page.restart = restart_now
    user_quit = []
    if tray:
        tray.a_quit.triggered.disconnect()
        tray.a_quit.triggered.connect(lambda: (user_quit.append(1), quit_app()))
    win.quitRequested.connect(lambda: user_quit.append(1))
    win.quitRequested.connect(app.quit)
    server.newConnection.connect(lambda: _incoming(server, win, quit_app))
    app.aboutToQuit.connect(win.shutdown)
    app.aboutToQuit.connect(engine.shutdown)
    app.aboutToQuit.connect(settings.save)
    app.aboutToQuit.connect(crashlog.closed)

    if "--page" in argv and argv.index("--page") + 1 < len(argv):
        QTimer.singleShot(0, lambda: win.go_to(argv[argv.index("--page") + 1]))
    if command:                                 # started by a command: done once capture is ready
        def when_ready():
            if engine.ready:
                run_command(win, command)
            else:
                QTimer.singleShot(250, when_ready)
        QTimer.singleShot(250, when_ready)
    if not hidden or tray is None:
        win.show()
    if updated_page:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QTimer.singleShot(1500, lambda: win.notify(tr("Hindsight {VERSION} is installed.", VERSION=updates.VERSION), "good", tr("See what's new"),
                                                   lambda: QDesktopServices.openUrl(QUrl(updated_page))))
    code = app.exec()
    # quit by the person (not by an installer's --quit): an update that's ready goes in now, Hindsight stays closed
    got = updates.pending(settings) if user_quit and not installing and settings["update_auto"] else None
    if got and not got.get("tried") and updates.can_install():
        settings.set("update_ready", {**got, "tried": True})
        settings.save()
        updates.install(got, "none")
    return code


def _start_command(extra: list[str]) -> list[str]:
    """How to start Hindsight again: the program when packaged, Python with it from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra]
    first = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if not first or first.endswith("__main__.py") or not os.path.exists(first):
        return [sys.executable, "-m", "egrec", *extra]
    return [sys.executable, first, *extra]


def _qt_words(app, code: str):
    """Qt's own words (its standard buttons and dialogs) in the same language, when Qt has them."""
    if code == "en":
        return
    from PySide6.QtCore import QLibraryInfo, QTranslator
    t = QTranslator(app)
    if t.load(f"qtbase_{code.replace('-', '_')}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)) or \
            t.load(f"qtbase_{code.split('-')[0]}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(t)
        app._qt_words = t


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


def run_command(win, command: str):
    name, _, arg = command.partition(" ")
    if name == "record_for":
        try:
            win.engine.record_for(float(arg))
        except ValueError:
            pass
    elif name in COMMANDS.values():
        win._hotkey(name)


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
            run_command(win, msg[3:])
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
