"""Hindsight's log: what went wrong, kept on this PC (%LOCALAPPDATA%\\Hindsight\\logs\\hindsight.log) so a problem can be
looked into afterwards, and attached to a report by the person it happened to. Nothing is sent anywhere.

It holds one line at each start and close (the version, Windows), faults in Hindsight itself (a Python error with where
it happened; a hard crash of the whole process, with the module it happened in and the Python stacks), FFmpeg's last
words when it stops, and the warnings and errors Hindsight showed. Kept small: past 1 MB at a start, the log becomes
hindsight.1.log (the one before that goes)."""
from __future__ import annotations

import faulthandler
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path

MAX_BYTES = 1 << 20
NAME = "hindsight.log"

on_fault = None                 # called once (from any thread) after the first fault is written: Hindsight says so
_file = None                    # the open log; egcapture.dll writes into it on a hard crash (_last_chance)
_lock = threading.Lock()
_told = False


def folder() -> Path:
    from . import paths
    d = paths.cache_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write(text: str):
    """One entry, with the time. Nothing happens before setup() (or if the log couldn't be opened)."""
    if _file is None:
        return
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text.rstrip()}\n"
    with _lock:
        try:
            _file.write(line)
            _file.flush()
        except (OSError, ValueError):
            pass


def fault(kind, value, tb, where: str = ""):
    """A Python error, written with its traceback; the first one is also said (on_fault)."""
    global _told
    text = "".join(traceback.format_exception(kind, value, tb)).rstrip()
    write(f"Fault{where}:\n{text}")
    if on_fault is not None and not _told:
        _told = True
        try:
            on_fault()
        except Exception:                       # noqa: BLE001 - the log must never be the next fault
            pass


def _last_chance(f) -> bool:
    """A hard crash is written by egcapture.dll's handler for an exception nothing handled (egc_crash_log), not by
    faulthandler.enable: on Windows that one is a first-chance handler, so it wrote every access violation that a driver
    or a shell extension raised and handled itself (the folder picker's, say) as fatal, reading every thread's stack
    while they ran. That read crashed Hindsight in python312.dll (2026-12-06, choosing a folder and saving a clip)."""
    try:
        import ctypes
        import msvcrt
        from . import paths
        fn = ctypes.CDLL(str(paths.bin_dir() / "egcapture.dll")).egc_crash_log
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        fn.restype = ctypes.c_int
        api = ctypes.pythonapi

        def address(name):
            return ctypes.cast(getattr(api, name), ctypes.c_void_p).value
        fd = f.fileno()
        return bool(fn(msvcrt.get_osfhandle(fd), fd, address("_Py_DumpTraceback"),
                       address("_Py_DumpTracebackThreads"), address("PyGILState_GetThisThreadState")))
    except (OSError, AttributeError, ValueError):
        return False


def setup(version: str):
    """Opens the log and catches what would otherwise be lost: in the installed program there's no console, so an
    error in Hindsight would leave no trace at all."""
    global _file
    if _file is not None:
        return
    p = folder() / NAME
    try:
        if p.exists() and p.stat().st_size > MAX_BYTES:
            os.replace(p, p.with_name("hindsight.1.log"))
        _file = open(p, "a", encoding="utf-8-sig", errors="replace")   # a BOM in a new log: Notepad and PowerShell read it right
    except OSError:
        return
    how = "installed" if getattr(sys, "frozen", False) else "from source"
    write(f"Hindsight {version} started ({how}; Windows {platform.version()}, Python {platform.python_version()})")
    if not _last_chance(_file):
        faulthandler.enable(_file, all_threads=False)    # without the DLL: this thread's stack only (see _last_chance)

    before = sys.excepthook

    def hook(kind, value, tb):
        if not issubclass(kind, KeyboardInterrupt):
            fault(kind, value, tb)
        try:
            before(kind, value, tb)             # still printed where there's a console
        except Exception:                       # noqa: BLE001
            pass
    sys.excepthook = hook

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "a thread"
        fault(args.exc_type, args.exc_value, args.exc_traceback, f" in {name}")
    threading.excepthook = thread_hook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def qt_message(kind, _context, message):
            if kind in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                write(f"Qt: {message}")
        qInstallMessageHandler(qt_message)
    except ImportError:
        pass


def closed():
    write("Hindsight closed")
