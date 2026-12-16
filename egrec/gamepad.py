"""Controller buttons for the keys that work everywhere: Xbox controllers and others that speak XInput (a PlayStation
controller through Steam Input or DS4Windows too). Windows is asked for the buttons 30 times a second, only while a
button is set for something (or Settings waits for one); an empty slot is looked at again every 3 seconds, because asking
about a controller that isn't there is slow.

A binding is a set of buttons held together ("View + A"); it fires when the last of them goes down. Holding View (or
Menu) with another button keeps the game from acting on it too."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

BUTTONS = [(0x0020, "View"), (0x0010, "Menu"), (0x1000, "A"), (0x2000, "B"), (0x4000, "X"), (0x8000, "Y"),
           (0x0100, "LB"), (0x0200, "RB"), ("lt", "LT"), ("rt", "RT"), (0x0040, "LS"), (0x0080, "RS"),
           (0x0001, "Up"), (0x0002, "Down"), (0x0004, "Left"), (0x0008, "Right")]
ORDER = [n for _, n in BUTTONS]
TRIGGER = 128               # of 255: a trigger pulled past half counts as pressed


class _PAD(ctypes.Structure):
    _fields_ = [("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short), ("sThumbRX", ctypes.c_short),
                ("sThumbRY", ctypes.c_short)]


class _STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", _PAD)]


def _load():
    for name in ("xinput1_4", "xinput9_1_0", "xinput1_3"):
        try:
            dll = ctypes.WinDLL(name)
            dll.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(_STATE)]
            dll.XInputGetState.restype = wintypes.DWORD
            return dll
        except OSError:
            continue
    return None


def split(value: str) -> list[str]:
    """ "View + A" -> ["View", "A"] (in the usual order)."""
    names = [p.strip() for p in (value or "").split("+") if p.strip()]
    return sorted({n for n in names if n in ORDER}, key=ORDER.index)


def show(names) -> str:
    return " + ".join(sorted(set(names), key=ORDER.index))


class Gamepads(QObject):
    action = Signal(str)            # the setting whose buttons were pressed ("pad_hotkey_save")
    heard = Signal(str)             # Settings was waiting: the buttons pressed together, once they're let go
    held = Signal(str)              # Settings was waiting: the buttons held now (to show them as they're pressed)
    connected = Signal(bool)

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.dll = _load()
        self._timer = QTimer(self, interval=33, timeout=self._poll)
        self._slots = {i: 0.0 for i in range(4)}      # slot -> when to look again (0: connected, look every time)
        self._prev: set[str] = set()
        self._complete: set[str] = set()              # bindings whose buttons are all down now
        self._listening = False
        self._most: set[str] = set()
        self.any_connected = False
        settings.changed.connect(lambda k: k.startswith("pad_") and self.update())
        self.update()

    def bindings(self) -> dict[str, list[str]]:
        return {k: split(v) for k, v in self.s.values.items() if k.startswith("pad_") and isinstance(v, str) and split(v)}

    def update(self):
        want = self.dll is not None and (self._listening or bool(self.bindings()))
        if want and not self._timer.isActive():
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def listen(self, on: bool):
        """Settings waits for buttons (bindings don't fire meanwhile)."""
        self._listening = on
        self._most = set()
        self.update()

    def _read(self) -> tuple[set[str], bool]:
        down: set[str] = set()
        st = _STATE()
        now = time.monotonic()
        seen = False
        for i, again in self._slots.items():
            if again and now < again:
                continue
            if self.dll.XInputGetState(i, ctypes.byref(st)) != 0:
                self._slots[i] = now + 3.0                   # not connected: ask again in a while
                continue
            self._slots[i] = 0.0
            seen = True
            g = st.Gamepad
            for bit, name in BUTTONS:
                if bit == "lt":
                    if g.bLeftTrigger > TRIGGER:
                        down.add(name)
                elif bit == "rt":
                    if g.bRightTrigger > TRIGGER:
                        down.add(name)
                elif g.wButtons & bit:
                    down.add(name)
        return down, seen

    def _poll(self):
        down, seen = self._read()
        if seen != self.any_connected:
            self.any_connected = seen
            self.connected.emit(seen)
        if self._listening:
            if down:
                self._most |= down
                if down != self._prev:
                    self.held.emit(show(down))
            elif self._most:
                combo = show(self._most)
                self._most = set()
                self._listening = False
                self.update()
                self.heard.emit(combo)
            self._prev = down
            return
        complete = set()
        for key, names in self.bindings().items():
            if set(names) <= down:
                complete.add(key)
                # fires once, when the last of its buttons goes down (not while they stay held)
                if key not in self._complete and not set(names) <= self._prev:
                    self.action.emit(key)
        self._complete = complete
        self._prev = down
