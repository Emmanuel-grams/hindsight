"""Sound devices, capture, meters, analysis and playback: a thin layer over the sound in bin\\egcore.dll
(native\\egcore, src\\sound)."""
from __future__ import annotations

import ctypes
import math
import os
import struct
import threading
import time
from ctypes import POINTER, byref, c_double, c_float, c_int, c_int64, c_void_p, c_wchar_p, create_string_buffer
from dataclasses import dataclass

from . import egcore, paths
from .i18n import tr, trn

NEG = -200.0
FORM_FACTORS = {0: "network", 1: "speakers", 2: "line", 3: "headphones", 4: "microphone", 5: "headset", 6: "handset",
                7: "digital", 8: "spdif", 9: "display", 10: "unknown"}

_dll = None


def dll():
    global _dll
    if _dll is None:
        d = ctypes.CDLL(str(paths.bin_dir() / "egcore.dll"))
        d.egx_version.restype = c_int
        if d.egx_version() != egcore.VERSION:     # one from another Hindsight: as if it weren't there
            raise OSError("bin\\egcore.dll is from another version of Hindsight")
        d.egc_devices.argtypes = [c_int, c_wchar_p, c_int]
        d.egc_devices.restype = c_int
        d.egc_open.argtypes = [c_wchar_p, c_int, c_int, POINTER(c_int), c_wchar_p, c_int]
        d.egc_open.restype = c_void_p
        d.egc_open_app.argtypes = [ctypes.c_ulong, c_int, POINTER(c_int), c_wchar_p, c_int]
        d.egc_open_app.restype = c_void_p
        d.egc_sessions.argtypes = [c_wchar_p, c_int]
        d.egc_sessions.restype = c_int
        d.egc_read.argtypes = [c_void_p, c_void_p, c_int, POINTER(c_int64)]
        d.egc_read.restype = c_int
        d.egc_status.argtypes = [c_void_p, POINTER(c_int64)]
        d.egc_clock.argtypes = [c_void_p, POINTER(c_int64), POINTER(c_double)]
        d.egc_now.restype = c_double
        d.egc_meter.argtypes = [c_void_p, POINTER(c_double)]
        d.egc_meter_reset.argtypes = [c_void_p]
        d.egc_spectrum.argtypes = [c_void_p, c_int, c_int, c_int, POINTER(c_float), POINTER(c_float), c_int, c_double, c_double]
        d.egc_spectrum.restype = c_int
        d.egc_close.argtypes = [c_void_p]
        d.egc_to_float.argtypes = [c_void_p, c_int64, c_int, c_int, c_int, POINTER(c_float)]
        d.egc_envelope.argtypes = [POINTER(c_float), c_int64, c_int, c_int, POINTER(c_float), POINTER(c_float)]
        d.egc_analyze.argtypes = [POINTER(c_float), c_int64, c_int, c_int, c_double, c_double, c_double, c_double, POINTER(c_double)]
        d.egc_analyze.restype = c_int
        d.egc_spectrum_of.argtypes = [POINTER(c_float), c_int64, c_int, c_int, c_double, c_double, c_int, POINTER(c_float), c_int,
                                      c_double, c_double]
        d.egc_spectrum_of.restype = c_int
        d.egc_play.argtypes = [POINTER(c_float), c_int64, c_int, c_int, c_double]
        d.egc_play.restype = c_int
        d.egc_play_pos.restype = c_double
        try:                        # programs' sound mixed here (a DLL from before it has none of these)
            d.egc_open_app_fmt.argtypes = [ctypes.c_ulong, c_int, c_int, c_int, POINTER(c_int), c_wchar_p, c_int]
            d.egc_open_app_fmt.restype = c_void_p
            d.egc_mix_add.argtypes = [c_void_p, c_void_p, c_int, c_double]
            d.egc_levels.argtypes = [c_void_p, c_int, c_int, POINTER(c_double)]
            d.mixing = True
        except AttributeError:
            d.mixing = False
        try:                        # hearing yourself, and programs starting their sound (a DLL from before has neither)
            d.egc_out_open.argtypes = [c_int]
            d.egc_out_open.restype = c_void_p
            d.egc_out_write.argtypes = [c_void_p, ctypes.c_char_p, c_int, c_int, c_int, c_int]
            d.egc_out_write.restype = c_int
            d.egc_out_volume.argtypes = [c_void_p, c_double]
            d.egc_out_state.argtypes = [c_void_p]
            d.egc_out_state.restype = c_int
            d.egc_out_close.argtypes = [c_void_p]
            d.egc_watch_sessions.argtypes = [c_int]
            d.egc_sessions_seen.restype = ctypes.c_long
            d.live = True
        except AttributeError:
            d.live = False
        try:                        # a whole picture from a pipe in one call (the preview; a DLL from before has none)
            d.egc_read_full.argtypes = [c_void_p, c_void_p, c_int]
            d.egc_read_full.restype = c_int
            d.read_full = True
        except AttributeError:
            d.read_full = False
        try:                        # filters on a source (a DLL from before has none)
            d.egc_fx_new.argtypes = [c_int]
            d.egc_fx_new.restype = c_void_p
            d.egc_fx_set.argtypes = [c_void_p, ctypes.c_char_p]
            d.egc_fx_set.restype = c_int
            d.egc_fx_run.argtypes = [c_void_p, c_void_p, c_int, c_int, c_int, c_int]
            d.egc_fx_levels.argtypes = [c_void_p, c_int, POINTER(c_double)]
            d.egc_fx_free.argtypes = [c_void_p]
            d.fx = True
        except AttributeError:
            d.fx = False
        try:                        # hearing yourself as the capture's own thread takes the sound (a DLL from before: no)
            d.egc_listen.argtypes = [c_void_p, c_void_p, c_void_p]
            d.egc_listen.restype = c_int
            d.egc_out_wait.argtypes = [c_void_p, c_int]
            d.egc_out_stats.argtypes = [c_void_p, POINTER(c_int64)]
            d.listen = True
        except AttributeError:
            d.listen = False
        _dll = d
    return _dll


def available() -> bool:
    try:
        dll()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- devices

@dataclass
class Device:
    id: str
    name: str
    adapter: str
    default: bool
    default_comm: bool
    mix_rate: int
    mix_channels: int
    rate: int           # the converter's own format ("Default format" in the Sound control panel)
    channels: int
    bits: int
    valid_bits: int
    is_float: bool
    raw_supported: bool
    form_factor: str
    output: bool

    @property
    def format_text(self) -> str:
        bits = tr("32-bit float") if self.is_float else bits_text(self.valid_bits)
        return tr("{value:g} kHz · {bits} · {ch}", value=self.rate / 1000, bits=bits, ch=channels_text(self.channels))


def channels_text(n: int) -> str:
    """Mono, stereo or "6 channels", in the user's language."""
    return tr("mono") if n == 1 else tr("stereo") if n == 2 else trn("{n} channel", "{n} channels", n)


def bits_text(n: int) -> str:
    return tr("{n}-bit", n=n)


def devices(output: bool = False) -> list[Device]:
    """Active input devices (microphones), or output devices for capturing what they play."""
    try:
        d = dll()
    except OSError:
        return []
    size = 1 << 15
    for _ in range(3):
        buf = ctypes.create_unicode_buffer(size)
        n = d.egc_devices(1 if output else 0, buf, size)
        if n >= 0:
            break
        size = -n + 64
    else:
        return []
    out = []
    for line in buf.value.splitlines():
        f = line.split("\t")
        if len(f) < 15:
            continue
        try:
            out.append(Device(f[0], f[1] or tr("Unnamed device"), f[2], f[3] == "1", f[4] == "1", int(f[5]), int(f[6]), int(f[7]),
                              int(f[8]), int(f[9]), int(f[10]), f[11] == "1", f[12] == "1", FORM_FACTORS.get(int(f[13]), "unknown"),
                              output))
        except ValueError:
            continue
    out.sort(key=lambda x: (not x.default, x.name.lower()))
    return out


def default_device(output: bool = False) -> Device | None:
    ds = devices(output)
    return next((x for x in ds if x.default), ds[0] if ds else None)


# ---------------------------------------------------------------- capture

SHARED, RAW, EXCLUSIVE = 0, 1, 2
MODE_NAMES = {SHARED: tr("Shared"), RAW: tr("Raw (no Windows effects)"), EXCLUSIVE: tr("Exclusive")}


class CaptureError(Exception):
    pass


@dataclass
class Meter:
    momentary: float
    short: float
    integrated: float
    lra: float
    tp: tuple[float, float]
    tp_max: tuple[float, float]
    peak: tuple[float, float]
    peak_max: tuple[float, float]
    rms: tuple[float, float]
    corr: float
    balance: float
    seconds: float
    clips: tuple[int, int]


class Capture:
    """A running capture: bytes in the device's own format, read whenever convenient (8 s are kept)."""

    def __init__(self, device_id: str = "", loopback: bool = False, mode: int = SHARED, pid: int = 0,
                 fmt: tuple[int, int] | None = None, exclude: bool = False):
        """pid: one program's sound (with the programs it started) instead of a device, as float: 48 kHz stereo, or
        fmt (rate, channels). exclude (with fmt): everything the PC plays except that program."""
        # The handle is used on several threads (a recording's feed reads it, the window asks for levels) and closed on
        # another (a program quits, a device goes away). Every call on it holds this, so it's never freed while a call
        # is under way: that read freed memory and crashed Hindsight (an access violation in read, 2026-12-05).
        self._lock = threading.Lock()
        self._h = None
        info = (c_int * 8)()
        err = ctypes.create_unicode_buffer(300)
        if pid and fmt:
            self._h = dll().egc_open_app_fmt(pid, 1 if exclude else 0, fmt[0], fmt[1], info, err, 300)
        elif pid:
            self._h = dll().egc_open_app(pid, 0, info, err, 300)
        else:
            self._h = dll().egc_open(device_id or "", 1 if loopback else 0, mode, info, err, 300)
        if not self._h:
            raise CaptureError(err.value or "The device can't be opened.")
        self.device_id = device_id
        self.pid = pid
        self.loopback = loopback or bool(pid)
        self.rate, self.channels, self.bits, self.valid_bits = info[0], info[1], info[2], info[3]
        self.is_float = bool(info[4])
        self.align = info[5]
        self.mode = info[6]
        self.raw_accepted = bool(info[7])
        self._buf = create_string_buffer(1 << 20)
        self._first = c_int64(0)

    @property
    def handle(self) -> int:
        """The library's handle for it (a native feed reads it by this; once closed, the library refuses it), 0 once
        closed."""
        return self._h or 0

    @property
    def ffmpeg_format(self) -> str:
        if self.is_float:
            return "f32le"
        return {16: "s16le", 24: "s24le", 32: "s32le"}[self.bits]

    @property
    def format_text(self) -> str:
        bits = tr("32-bit float") if self.is_float else (bits_text(self.valid_bits) if self.valid_bits == self.bits else
                                                    tr("{valid_bits}-bit in {bits}", valid_bits=self.valid_bits, bits=self.bits))
        return tr("{value:g} kHz · {bits} · {ch}", value=self.rate / 1000, bits=bits, ch=channels_text(self.channels))

    def read(self) -> tuple[bytes, int]:
        """Everything waiting: (bytes, number of the first frame)."""
        parts, first = [], None
        with self._lock:
            while self._h:
                n = dll().egc_read(self._h, self._buf, len(self._buf), byref(self._first))
                if n <= 0:
                    break
                if first is None:
                    first = self._first.value
                parts.append(ctypes.string_at(self._buf, n))     # (not .raw[:n]: that copies the whole 1 MB first)
                if n < len(self._buf):
                    break
        return b"".join(parts), (first or 0)

    def status(self) -> dict:
        s = (c_int64 * 7)()
        with self._lock:
            if self._h:
                dll().egc_status(self._h, s)
        return {"frames": s[0], "glitches": s[1], "overrun": s[2], "silence": s[3], "lost": bool(s[4]), "packets": s[5],
                "waiting": s[6]}

    def clock(self) -> tuple[int, float, float, float]:
        """(frame of the newest packet, when it was recorded, when capture started, when the first packet came) in
        QPC seconds (time.perf_counter())."""
        f, t = c_int64(0), (c_double * 3)()
        with self._lock:
            if self._h:
                dll().egc_clock(self._h, byref(f), t)
        return f.value, t[0], t[1], t[2]

    def meter(self) -> Meter:
        v = (c_double * 40)()
        with self._lock:
            if self._h:
                dll().egc_meter(self._h, v)
        return Meter(v[0], v[1], v[2], v[3], (v[6], v[7]), (v[8], v[9]), (v[10], v[11]), (v[12], v[13]), (v[18], v[19]),
                     v[20], v[21], v[22], (int(v[23]), int(v[24])))

    def reset_meter(self):
        with self._lock:
            if self._h:
                dll().egc_meter_reset(self._h)

    def spectrum(self, cols: int, fmin: float = 20.0, fmax: float = 20000.0, n: int = 8192) -> list[float] | None:
        out = (c_float * cols)()
        with self._lock:
            got = bool(self._h) and dll().egc_spectrum(self._h, n, 0, 0, out, None, cols, fmin, min(fmax, self.rate / 2))
        return list(out) if got else None

    def listen(self, monitor: "Monitor | None", fx: "Fx | None" = None) -> bool:
        """Hearing it as it comes: each packet the capture takes, through fx's filters (None: as it is), written to
        monitor by the capture's own thread (the least delay there can be). None stops it. False: this sound helper
        can't (the page then writes what it reads instead)."""
        if not listen_possible():
            return False
        with self._lock:
            if not self._h:
                return False
            out = monitor.handle if monitor is not None else 0
            return bool(dll().egc_listen(self._h, out or None, (fx.h if fx is not None and out else 0) or None))

    def close(self):
        """Waits for a call under way on another thread, then frees the handle (later calls do nothing)."""
        with self._lock:
            h, self._h = self._h, None
            if h:
                if listen_possible():
                    dll().egc_listen(h, None, None)
                dll().egc_close(h)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


# ---------------------------------------------------------------- programs' own sound

APP_FORMAT = (48000, 2, 32, True, 8)        # what a program's sound comes as: rate, channels, bits, float, bytes per frame
_k32 = ctypes.WinDLL("kernel32")
_k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
_k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
_k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [ctypes.c_void_p, c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.OpenProcess.restype = ctypes.c_void_p
_k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
_k32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, c_wchar_p, POINTER(ctypes.c_ulong)]
SHELL = {"explorer.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe", "searchhost.exe", "textinputhost.exe",
         "lockapp.exe", "applicationframehost.exe", "systemsettings.exe", "taskmgr.exe", "audiodg.exe"}


class _Entry(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong), ("pid", ctypes.c_ulong),
                ("heap", ctypes.c_size_t), ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong),
                ("parent", ctypes.c_ulong), ("priority", ctypes.c_long), ("flags", ctypes.c_ulong),
                ("exe", ctypes.c_wchar * 260)]


def processes() -> dict[int, tuple[int, str]]:
    """Every process: pid -> (parent's pid, program file name)."""
    out: dict[int, tuple[int, str]] = {}
    h = _k32.CreateToolhelp32Snapshot(2, 0)                       # TH32CS_SNAPPROCESS
    if not h or h == ctypes.c_void_p(-1).value:
        return out
    e = _Entry()
    e.dwSize = ctypes.sizeof(_Entry)
    ok = _k32.Process32FirstW(h, byref(e))
    while ok:
        out[e.pid] = (e.parent, e.exe)
        ok = _k32.Process32NextW(h, byref(e))
    _k32.CloseHandle(h)
    return out


def root(pid: int, procs: dict[int, tuple[int, str]]) -> int:
    """The program's first process: up the parents while they're the same program (Discord's and Chrome's sound comes
    from helpers they started, and capturing the first takes them all in)."""
    exe = procs.get(pid, (0, ""))[1].lower()
    seen = {pid}
    while True:
        parent = procs.get(pid, (0, ""))[0]
        if not parent or parent in seen or procs.get(parent, (0, ""))[1].lower() != exe:
            return pid
        seen.add(parent)
        pid = parent


def exe_path(pid: int) -> str:
    h = _k32.OpenProcess(0x1000, 0, pid)                          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.c_ulong(1024)
    ok = _k32.QueryFullProcessImageNameW(h, 0, buf, byref(n))
    _k32.CloseHandle(h)
    return buf.value if ok else ""


_names: dict[str, str] = {}


def app_name(exe: str, path: str = "") -> str:
    """What people call the program: its file description ("Discord", "Spotify"), else its file name without .exe."""
    key = exe.lower()
    if key in _names:
        return _names[key]
    name = ""
    if path:
        try:
            ver = ctypes.WinDLL("version")
            size = ver.GetFileVersionInfoSizeW(path, None)
            if size:
                data = ctypes.create_string_buffer(size)
                if ver.GetFileVersionInfoW(path, 0, size, data):
                    p, n = c_void_p(), ctypes.c_uint()
                    if ver.VerQueryValueW(data, "\\VarFileInfo\\Translation", byref(p), byref(n)) and n.value >= 4:
                        lang, cp = struct.unpack("<HH", ctypes.string_at(p, 4))
                        q = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileDescription"
                        if ver.VerQueryValueW(data, q, byref(p), byref(n)) and n.value > 1:
                            name = ctypes.wstring_at(p).strip()      # up to its end: some programs give a wrong length
        except (OSError, struct.error):
            name = ""
    if not name or len(name) > 40:
        name = exe[:-4] if exe.lower().endswith(".exe") else exe
    _names[key] = name
    return name


@dataclass
class AppSound:
    pid: int            # the program's first process
    exe: str            # "Discord.exe"
    name: str           # "Discord"
    playing: bool       # sound right now


def app_sessions() -> list[AppSound]:
    """The programs that have sound on the PC's outputs, once each, the ones playing now first."""
    try:
        d = dll()
    except OSError:
        return []
    buf = ctypes.create_unicode_buffer(32768)
    if d.egc_sessions(buf, 32768) < 0:
        return []
    procs = processes()
    own = os.getpid()
    found: dict[str, AppSound] = {}
    for line in buf.value.splitlines():
        try:
            pid, playing = (int(v) for v in line.split("\t"))
        except ValueError:
            continue
        if pid not in procs or pid == own:
            continue
        exe = procs[pid][1]
        if exe.lower() in SHELL:
            continue
        r = root(pid, procs)
        a = found.get(exe.lower())
        if a is None:
            found[exe.lower()] = AppSound(r, exe, app_name(exe, exe_path(r)), bool(playing))
        elif playing:
            a.playing = True
    return sorted(found.values(), key=lambda a: (not a.playing, a.name.lower()))


def session_pids() -> list[tuple[int, bool]]:
    """The processes with sound sessions on the PC's outputs (Windows' own system sounds left out): (pid, playing now)."""
    try:
        d = dll()
    except OSError:
        return []
    buf = ctypes.create_unicode_buffer(32768)
    if d.egc_sessions(buf, 32768) < 0:
        return []
    out = []
    for line in buf.value.splitlines():
        try:
            pid, playing = (int(v) for v in line.split("\t"))
        except ValueError:
            continue
        out.append((pid, bool(playing)))
    return out


_k32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [POINTER(ctypes.c_ulonglong)] * 4


def _created(pid: int) -> int:
    """When a process started (0 if it can't be asked)."""
    h = _k32.OpenProcess(0x1000, 0, pid)
    if not h:
        return 0
    t = [ctypes.c_ulonglong(0) for _ in range(4)]
    ok = _k32.GetProcessTimes(h, *[byref(x) for x in t])
    _k32.CloseHandle(h)
    return t[0].value if ok else 0


def sound_programs(procs: dict[int, tuple[int, str]] | None = None) -> dict[int, str]:
    """The programs with sound on the PC's outputs, each by its first process (a capture of it takes in the processes it
    started): {pid: program file}. Left out: Hindsight, Windows' own parts, and a program that started another one with
    sound (a launcher such as Steam): capturing it would take that one in a second time."""
    procs = processes() if procs is None else procs
    own = os.getpid()
    roots: dict[int, str] = {}
    for pid, _ in session_pids():
        if pid == own or pid not in procs or procs[pid][1].lower() in SHELL:
            continue
        r = root(pid, procs)
        roots[r] = procs[r][1]
    born: dict[int, int] = {}

    def started(pid: int) -> int:
        if pid not in born:
            born[pid] = _created(pid)
        return born[pid]

    above: set[int] = set()
    for q in roots:
        pid, seen = q, {q}
        for _ in range(64):
            parent = procs.get(pid, (0, ""))[0]
            if not parent or parent in seen or parent not in procs:
                break
            a, b = started(parent), started(pid)
            if a and b and a > b:                       # a newer process with an old parent's number: not its parent
                break
            above.add(parent)
            seen.add(parent)
            pid = parent
    return {r: exe for r, exe in roots.items() if r not in above}


def find_app(exe: str, procs: dict[int, tuple[int, str]] | None = None) -> int:
    """The first process of a running program with this file name (0 if it isn't running)."""
    procs = processes() if procs is None else procs
    want = exe.lower()
    for pid, (_, name) in procs.items():
        if name.lower() == want:
            return root(pid, procs)
    return 0


def now() -> float:
    """QPC seconds, the clock of Capture.clock()."""
    return dll().egc_now()


# ---------------------------------------------------------------- takes: floats, analysis, playback

class Take:
    """Samples in memory as floats (all channels), made from the device's own bytes without any change."""

    def __init__(self, raw: bytes, rate: int, channels: int, bits: int, is_float: bool, valid_bits: int | None = None):
        self.rate, self.channels, self.bits, self.is_float = rate, channels, bits, is_float
        self.valid_bits = valid_bits or bits
        align = bits // 8 * channels
        self.frames = len(raw) // align
        self.samples = (c_float * (self.frames * channels))()
        if self.frames:
            dll().egc_to_float(raw, self.frames, channels, bits, 1 if is_float else 0, self.samples)

    @property
    def seconds(self) -> float:
        return self.frames / self.rate if self.rate else 0.0

    def envelope(self, cols: int) -> tuple[list[float], list[float]]:
        lo, hi = (c_float * cols)(), (c_float * cols)()
        if self.frames:
            dll().egc_envelope(self.samples, self.frames, self.channels, cols, lo, hi)
        return list(lo), list(hi)

    def analyze(self, quiet: tuple[float, float], talk: tuple[float, float]) -> "Analysis":
        out = (c_double * 64)()
        dll().egc_analyze(self.samples, self.frames, self.channels, self.rate, quiet[0], quiet[1], talk[0], talk[1], out)
        return Analysis(list(out), self.channels, self.rate)

    def spectrum(self, a: float, b: float, cols: int, fmin: float = 20.0, fmax: float = 20000.0, n: int = 8192) -> list[float] | None:
        out = (c_float * cols)()
        if dll().egc_spectrum_of(self.samples, self.frames, self.channels, self.rate, a, b, n, out, cols, fmin,
                                 min(fmax, self.rate / 2)):
            return list(out)
        return None

    def play(self, start: float = 0.0) -> bool:
        return bool(dll().egc_play(self.samples, self.frames, self.channels, self.rate, start))


def play_position() -> float:
    """Seconds into the take being played, -1 when nothing plays."""
    return dll().egc_play_pos()


def stop_playing():
    dll().egc_play_stop()


_heard_here = False


def set_heard_here(on: bool):
    """The Microphone page plays the microphone back (Hear yourself) on Windows' default output, or stopped."""
    global _heard_here
    _heard_here = bool(on)


def heard_here() -> bool:
    """The Microphone page is playing the microphone back on Windows' default output: PC sound recorded from it would
    have the voice in it a second time, unless it leaves Hindsight's own sound out."""
    return _heard_here


def listen_possible() -> bool:
    """The sound helper can play a capture back from its own thread, packet by packet (Capture.listen)."""
    try:
        return bool(getattr(dll(), "listen", False))
    except OSError:
        return False


def live_possible() -> bool:
    """The sound helper can play a capture back as it comes, and say when programs open sound."""
    try:
        return bool(getattr(dll(), "live", False))
    except OSError:
        return False


class Monitor:
    """Hearing yourself: a capture's blocks written in as they come, played on Windows' default output a moment later
    (about 25 to 70 ms after they arrive)."""

    def __init__(self, rate: int):
        if not live_possible():
            raise CaptureError("This sound helper can't play the microphone back.")
        self.rate = rate
        self._lock = threading.Lock()           # as Capture's: never freed while a call on it is under way
        self._h = dll().egc_out_open(rate)
        if not self._h:
            raise CaptureError("The sound output can't be opened.")

    def write(self, data: bytes, cap: "Capture"):
        if not data:
            return
        with self._lock:
            if self._h:
                dll().egc_out_write(self._h, bytes(data), len(data) // cap.align, cap.channels, cap.bits,
                                    1 if cap.is_float else 0)

    def volume(self, v: float):
        with self._lock:
            if self._h:
                dll().egc_out_volume(self._h, v)

    def wait(self, ms: int):
        """How much sound comes before it plays (again): 25 ms as opened; a steady writer (Capture.listen) can take
        less, and is heard sooner."""
        with self._lock:
            if self._h and listen_possible():
                dll().egc_out_wait(self._h, int(ms))

    def stats(self) -> dict:
        """Frames written and played, times it ran dry while playing, frames waiting."""
        v = (c_int64 * 4)()
        with self._lock:
            if self._h and listen_possible():
                dll().egc_out_stats(self._h, v)
        return {"written": v[0], "played": v[1], "gaps": v[2], "waiting": v[3]}

    @property
    def handle(self) -> int:
        """The library's handle for it (a native feed writes to it by this), 0 once closed."""
        return self._h or 0

    def ended(self) -> bool:
        """The output went away (another default, unplugged) or never opened."""
        with self._lock:
            return not self._h or dll().egc_out_state(self._h) < 0

    def close(self):
        with self._lock:
            h, self._h = self._h, None
            if h:
                dll().egc_out_close(h)


def watch_sessions(on: bool) -> bool:
    """Has Windows say when a program opens sound on an output (sessions_seen() counts them). False if it can't."""
    if not live_possible():
        return False
    dll().egc_watch_sessions(1 if on else 0)
    return True


def sessions_seen() -> int:
    return int(dll().egc_sessions_seen()) if live_possible() else 0


class Analysis:
    """What egc_analyze measured (indices as in native/egcore/src/sound/dsp.rs)."""

    def __init__(self, v: list[float], channels: int, rate: int):
        self.v, self.channels, self.rate = v, channels, rate
        self.seconds = v[0]
        self.peak, self.peak_l, self.peak_r = v[1], v[2], v[3]
        self.true_peak = v[4]
        self.rms = v[5]
        self.lufs = v[6]        # a mono take is measured as one channel (BS.1770)
        self.lufs_max = v[7]
        self.lra = v[8]
        self.noise = v[9]
        self.talk_level = v[10]
        self.snr = v[11]
        self.clipped = int(v[12])
        self.clip_events = int(v[13])
        self.dc = (v[14], v[15])
        self.correlation = v[16]
        self.balance = v[17]
        self.talk_rms = (v[18], v[19])
        self.bandwidth = v[20]
        self.hum_hz, self.hum_db = v[21], v[22]
        self.resolution = int(v[23])
        self.crest = v[24]
        self.noise_lr = (v[25], v[26])
        self.zeros = v[27]
        self.talk_share = v[28]
        self.talk_peak = v[29]
        self.noise_peak = v[30]


# ---------------------------------------------------------------- WAV files

def wav_header(rate: int, channels: int, bits: int, valid_bits: int, is_float: bool, data_bytes: int) -> bytes:
    """WAVE_FORMAT_EXTENSIBLE header that says exactly what the bytes are (float or integer, valid bits, channel mask)."""
    align = bits // 8 * channels
    mask = {1: 0x4, 2: 0x3, 4: 0x33, 6: 0x3F, 8: 0x63F}.get(channels, 0)
    sub = (b"\x03\x00\x00\x00" if is_float else b"\x01\x00\x00\x00") + b"\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * align, align, bits, 22, valid_bits, mask) + sub
    riff_size = 4 + (8 + len(fmt)) + (8 + data_bytes) + (data_bytes & 1)
    return b"RIFF" + struct.pack("<I", min(riff_size, 0xFFFFFFFF)) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + \
        b"data" + struct.pack("<I", min(data_bytes, 0xFFFFFFFF))


class WavWriter:
    """Streams bytes to a WAV file; the header is rewritten with the sizes on close.

    24-bit samples in 32-bit words (what exclusive mode gives for most 24-bit microphones) are stored as plain packed
    24-bit: the low byte is only padding, and many programs, FFmpeg among them, misread the 24-in-32 kind."""

    def __init__(self, path: str, rate: int, channels: int, bits: int, valid_bits: int, is_float: bool):
        self.path = path
        self.pack24 = bits == 32 and valid_bits == 24 and not is_float
        if self.pack24:
            bits = 24
        self.fmt = (rate, channels, bits, valid_bits, is_float)
        self.n = 0
        self.f = open(path, "wb")
        self.f.write(wav_header(*self.fmt, 0))

    def write(self, data: bytes):
        if data and self.f:
            if self.pack24:
                data = pack24(data)
            self.f.write(data)
            self.n += len(data)

    def close(self):
        if not self.f:
            return
        if self.n & 1:
            self.f.write(b"\x00")
        self.f.seek(0)
        self.f.write(wav_header(*self.fmt, self.n))
        self.f.close()
        self.f = None


def pack24(data: bytes) -> bytes:
    """32-bit words holding 24-bit samples (in the top three bytes) -> packed 24-bit, without any change to the samples."""
    n = len(data) // 4
    src = memoryview(data)[:n * 4]
    out = bytearray(n * 3)
    out[0::3] = src[1::4]
    out[1::3] = src[2::4]
    out[2::3] = src[3::4]
    return bytes(out)


def read_wav(path: str) -> tuple[bytes, int, int, int, int, bool]:
    """(data, rate, channels, bits, valid bits, float) of a PCM or float WAV."""
    with open(path, "rb") as f:
        b = f.read()
    if b[:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos, fmt, data = 12, None, b""
    while pos + 8 <= len(b):
        cid, size = b[pos:pos + 4], struct.unpack("<I", b[pos + 4:pos + 8])[0]
        body = b[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            data = body
        pos += 8 + size + (size & 1)
    if not fmt:
        raise ValueError("no format")
    tag, ch, rate, _, _, bits = struct.unpack("<HHIIHH", fmt[:16])
    valid, flt = bits, tag == 3
    if tag == 0xFFFE and len(fmt) >= 40:
        valid = struct.unpack("<H", fmt[18:20])[0] or bits
        flt = fmt[24:26] == b"\x03\x00"
    return data, rate, ch, bits, valid, flt


def wav_info(path: str) -> tuple[int, int, int, int, int, int, bool]:
    """(where the data starts, its size, rate, channels, bits, valid bits, float) without reading the samples."""
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("not a WAV file")
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                raise ValueError("no data")
            cid, size = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"fmt ":
                fmt = f.read(size + (size & 1))
            elif cid == b"data":
                if not fmt:
                    raise ValueError("no format")
                tag, ch, rate, _, _, bits = struct.unpack("<HHIIHH", fmt[:16])
                valid, flt = bits, tag == 3
                if tag == 0xFFFE and len(fmt) >= 40:
                    valid = struct.unpack("<H", fmt[18:20])[0] or bits
                    flt = fmt[24:26] == b"\x03\x00"
                return f.tell(), size, rate, ch, bits, valid, flt
            else:
                f.seek(size + (size & 1), 1)


def wav_to_flac(path: str, own_bits: int = 0) -> str | None:
    """Makes a FLAC of a WAV and keeps it only if it decodes to exactly the same bytes; then the WAV is removed.

    FLAC holds whole numbers, so a float recording (what Windows shares) is stored at the microphone's own detail
    (own_bits, 16 or 24): exact when Windows didn't change the samples. If anything differs, even one sample, the FLAC is
    deleted and the WAV stays. Returns the FLAC's path, or None."""
    import os
    import subprocess
    start, size, rate, ch, bits, valid, flt = wav_info(path)
    target = (own_bits or 24) if flt else valid
    target = 16 if target <= 16 else 24
    out = path[:-4] + ".flac"
    enc = ["-sample_fmt", "s16"] if target == 16 else ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
    r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-v", "error", "-nostdin", "-y", "-i", path, "-c:a", "flac", *enc,
                        "-compression_level", "8", out], capture_output=True, creationflags=paths.no_window())
    if r.returncode or not os.path.exists(out):
        return None
    back = "f32le" if flt else {16: "s16le", 24: "s24le", 32: "s32le"}.get(bits, "")
    same = bool(back)
    if same:
        p = subprocess.Popen([paths.ffmpeg(), "-hide_banner", "-v", "error", "-nostdin", "-i", out, "-f", back, "-"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=paths.no_window())
        with open(path, "rb") as f:
            f.seek(start)
            left = size
            while left > 0 and same:
                chunk = p.stdout.read(min(left, 1 << 20))
                if not chunk:
                    same = False
                    break
                if f.read(len(chunk)) != chunk:
                    same = False
                left -= len(chunk)
            if same and p.stdout.read(1):            # the FLAC must not be longer either
                same = False
        p.stdout.close()
        p.kill()
        p.wait()
    if not same:
        try:
            os.remove(out)
        except OSError:
            pass
        return None
    os.remove(path)
    return out


def process(data: bytearray | bytes, cap: "Capture", gain: float, chan: int = 0) -> bytes:
    """Volume and channel choice applied to bytes in the capture's own format (see egc_process)."""
    if (gain == 1.0 and chan == 0) or not data:
        return bytes(data)
    d = dll()
    if not hasattr(d.egc_process, "_set"):
        d.egc_process.argtypes = [c_void_p, c_int, c_int, c_int, c_int, c_double, c_int]
        d.egc_process._set = True
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    d.egc_process(buf, len(data) // cap.align, cap.channels, cap.bits, 1 if cap.is_float else 0, gain, chan)
    return bytes(buf)

# ---------------------------------------------------------------- programs' sound, each at its own volume

class ProgramLevels:
    """How loud each program with sound is, for meters: a capture of each (Windows hands each program's sound over by
    itself), open while the meters show and closed after. Nothing is read from them: the helper keeps the levels."""

    def __init__(self):
        self.caps: dict[int, tuple[str, Capture]] = {}      # first process -> (program file, capture)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._retry: dict[int, float] = {}
        threading.Thread(target=self._find, daemon=True, name="program-levels").start()

    def _find(self):
        """Every second and a half: a capture for each program with sound, none for those gone."""
        while not self._stop.is_set():
            try:
                want = sound_programs()
                with self._lock:
                    old = [self.caps.pop(pid)[1] for pid in [p for p in self.caps if p not in want]]
                for cap in old:
                    cap.close()
                for pid, exe in want.items():
                    if self._stop.is_set():
                        break
                    if pid in self.caps or time.monotonic() < self._retry.get(pid, 0):
                        continue
                    try:
                        cap = Capture(pid=pid, fmt=(48000, 2))
                    except (CaptureError, OSError):
                        self._retry[pid] = time.monotonic() + 10
                        continue
                    with self._lock:
                        if self._stop.is_set():
                            cap.close()
                            break
                        self.caps[pid] = (exe, cap)
            except Exception:                           # noqa: BLE001 - it keeps looking
                pass
            self._stop.wait(1.5)

    def levels(self) -> dict[str, Meter]:
        """Each program's level (the loudest of its processes), by its file name in lower case."""
        out: dict[str, Meter] = {}
        with self._lock:
            for exe, cap in self.caps.values():
                m = cap.meter()
                k = exe.lower()
                if k not in out or max(m.peak) > max(out[k].peak):
                    out[k] = m
        return out

    def close(self):
        self._stop.set()
        with self._lock:
            caps = [c for _, c in self.caps.values()]
            self.caps.clear()
        for c in caps:
            c.close()


def filters_possible() -> bool:
    try:
        return bool(getattr(dll(), "fx", False))
    except OSError:
        return False


@dataclass
class FxLevel:
    peak: tuple[float, float]
    rms: tuple[float, float]
    clipped: bool


class Fx:
    """A source's filters (egrec/filters.py), run in the sound helper on its sound as it's recorded, in place. The chain
    can be changed while it runs; a filter that stays keeps its state. `late`: how many frames later the sound comes out
    (noise suppression), to be put back where it belongs."""

    def __init__(self, rate: int):
        self.rate = int(rate)
        self.h = dll().egc_fx_new(self.rate)
        self.spec: str | None = None
        self.late = 0
        self._lv = (c_double * 4)()
        self._lock = threading.Lock()           # levels are asked from another thread than the one that closes it

    def set(self, spec: str):
        if spec != self.spec and self.h:
            self.late = int(dll().egc_fx_set(self.h, spec.encode("ascii", "replace")))
            self.spec = spec

    def run(self, data: bytes, channels: int, bits: int, is_float: bool) -> bytes:
        if not data or not self.h:
            return data
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        dll().egc_fx_run(self.h, buf, len(data) // (channels * bits // 8), channels, bits, 1 if is_float else 0)
        return bytes(buf)

    def levels(self, reader: int = 0) -> "FxLevel | None":
        """How loud it came out of the filters since this reader (0: the Capture page, 1: the Filters window) last
        asked (dB), or None."""
        with self._lock:
            if not self.h:
                return None
            dll().egc_fx_levels(self.h, reader, self._lv)
            v = list(self._lv)
        db = [20 * math.log10(x) if x > 1e-10 else -200.0 for x in v]
        return FxLevel((db[0], db[1]), (db[2], db[3]), max(v[0], v[1]) >= 1.0)

    def close(self):
        with self._lock:
            h, self.h = self.h, None
        if h:
            dll().egc_fx_free(h)


def mixing_possible() -> bool:
    try:
        return bool(getattr(dll(), "mixing", False)) and egcore.lib() is not None
    except OSError:
        return False


class _Source:
    def __init__(self, cap: Capture, exe: str):
        self.cap, self.exe = cap, exe
        self.fx: Fx | None = None       # the program's own filters (Capture page › ⋯ › Filters)
        self.fx_spec = ""
        self.told = None                # what the native mix was last told of it

    def close(self):
        self.cap.close()
        if self.fx is not None:
            self.fx.close()


class AppMix:
    """The PC's sound made of every program's own sound (Windows hands each over by itself: process loopback), mixed
    at the volume chosen for each, so a program can be turned up or down in recordings alone; what you hear doesn't
    change. It stands in for the PC's sound: the same format, and blocks numbered on one clock as Capture gives them,
    so a Feed takes it the same way. Windows' own system sounds aren't in it.

    The mixing is native (native/egcore, sound/mix.rs: every 10 ms, each program's sound put where its stamps say and
    given out 0.1 s behind the present); here the programs with sound are found once a second and a capture opened
    for each, and the mix is told each one's volume and filters (refresh)."""
    DELAY = 0.1             # seconds behind the present that sound is given out: a program's later than that is cut

    def __init__(self, rate: int, channels: int, gain_of, device_id: str = "", fx_of=None):
        """gain_of(program file) -> volume, 1.0 as it is; fx_of(program file) -> its filters (filters.spec), "" none."""
        if not mixing_possible():
            raise CaptureError("The sound helper is too old to turn programs up or down. Run setup.ps1 again.")
        self._lib = egcore.lib()
        self.rate, self.channels = int(rate), int(channels)
        self.bits = self.valid_bits = 32
        self.is_float, self.loopback, self.raw_accepted = True, True, False
        self.mode, self.pid, self.device_id = SHARED, 0, device_id
        self.align = 4 * self.channels
        self.gain_of = gain_of
        self.fx_of = fx_of
        self.t0 = now()
        self.native = self._lib.egs_mix_new(self.rate, self.channels, self.t0)
        if not self.native:
            raise CaptureError("The programs' sound can't be mixed.")
        self.sources: dict[int, _Source] = {}
        self._src_lock = threading.Lock()
        self._buf = create_string_buffer(1 << 18)
        self._first = c_int64(0)
        self._retry: dict[int, float] = {}
        self._stop = threading.Event()
        self._finder = threading.Thread(target=self._find, daemon=True, name="appmix-find")
        self._finder.start()

    # what a Feed asks
    @property
    def ffmpeg_format(self) -> str:
        return "f32le"

    @property
    def format_text(self) -> str:
        return tr("{value:g} kHz · 32-bit float · {channels} channels", value=self.rate / 1000, channels=self.channels)

    def programs(self) -> list[str]:
        with self._src_lock:
            return [src.exe for src in self.sources.values()]

    def _find(self):
        """Every second: a capture for each program with sound, none for those gone (or that became launchers)."""
        while not self._stop.is_set():
            try:
                procs = processes()
                want = sound_programs(procs)
                with self._src_lock:
                    gone = [pid for pid in self.sources if pid not in want]
                    old = [self.sources.pop(pid) for pid in gone]
                for src in old:
                    self._lib.egs_mix_drop(self.native, src.cap.handle)     # the mix lets go of it first
                    src.close()
                for pid, exe in want.items():
                    if self._stop.is_set():
                        break
                    if pid in self.sources or time.monotonic() < self._retry.get(pid, 0):
                        continue
                    try:
                        cap = Capture(pid=pid, fmt=(self.rate, self.channels))
                    except (CaptureError, OSError):
                        self._retry[pid] = time.monotonic() + 10
                        continue
                    if (cap.rate, cap.channels) != (self.rate, self.channels):
                        cap.close()
                        self._retry[pid] = time.monotonic() + 60
                        continue
                    with self._src_lock:                    # (looked at under the lock close() takes)
                        if not self._stop.is_set():
                            self.sources[pid] = _Source(cap, exe)
                            cap = None
                    if cap is not None:                     # closed while it opened
                        cap.close()
                        break
                self.refresh()
            except Exception:                           # noqa: BLE001 - it keeps looking
                pass
            self._stop.wait(1.0)

    def refresh(self):
        """Each program's volume and filters, as the settings have them now, to the native mix."""
        with self._src_lock:
            if self._stop.is_set():
                return
            for src in self.sources.values():
                fx = self._filters(src)
                told = (float(self.gain_of(src.exe)), fx.h if fx is not None and fx.h else 0,
                        fx.late if fx is not None else 0)
                if told != src.told:
                    src.told = told
                    self._lib.egs_mix_source(self.native, src.cap.handle, *told)

    def _filters(self, src: _Source) -> Fx | None:
        spec = self.fx_of(src.exe) if self.fx_of else ""
        if spec != src.fx_spec:
            src.fx_spec = spec
            if spec and src.fx is None and filters_possible():
                src.fx = Fx(self.rate)
            if src.fx is not None:
                src.fx.set(spec)
        return src.fx if src.fx is not None and src.fx_spec else None

    def fx_levels(self, exe: str, reader: int = 0):
        """How loud a program comes out of its filters (audio.FxLevel), or None (no filters, or not playing)."""
        e = exe.lower()
        with self._src_lock:
            fxs = [s.fx for s in self.sources.values() if s.exe.lower() == e and s.fx is not None and s.fx_spec]
        return fxs[0].levels(reader) if fxs else None

    def read(self) -> tuple[bytes, int]:
        """What's been given out since the last read, as one block in a row: (bytes, number of its first frame)."""
        parts, first = [], None
        while True:
            n = self._lib.egs_mix_read(self.native, self._buf, len(self._buf), byref(self._first))
            if n <= 0:
                break
            if first is None:
                first = self._first.value
            parts.append(ctypes.string_at(self._buf, n))
            if n < len(self._buf):
                break
        return b"".join(parts), (first or 0)

    def clock(self) -> tuple[int, float, float, float]:
        return 0, self.t0, self.t0, self.t0

    def _levels(self, reset: bool) -> list[float]:
        lv = (c_double * 6)()                   # (its own: meters and feeds ask from different threads)
        self._lib.egs_mix_levels(self.native, lv, 1 if reset else 0)
        return list(lv)

    def status(self) -> dict:
        return {"frames": int(self._levels(False)[5]), "glitches": 0, "overrun": 0, "silence": 0, "lost": False,
                "packets": 0, "waiting": 0}

    def meter(self) -> Meter:
        db = lambda x: 20 * math.log10(x) if x > 1e-10 else NEG          # noqa: E731
        dbp = lambda x: 10 * math.log10(x) if x > 1e-20 else NEG         # noqa: E731
        self.refresh()                          # (a volume changed on the Capture page: heard on its meter at once)
        v = self._levels(True)
        peak = (db(v[0]), db(v[1]))
        rms = (dbp(v[2]), dbp(v[3]))
        clips = (int(v[0] >= 1.0), int(v[1] >= 1.0))
        return Meter(NEG, NEG, NEG, 0.0, peak, peak, peak, peak, rms, 0.0, 0.0, 0.0, clips)

    def reset_meter(self):
        self._levels(True)

    def loudness(self) -> float:
        """How loud the mix is now (dB, over about 0.4 s), read without resetting meter()'s."""
        ms = self._levels(False)[4]
        return 10 * math.log10(ms) if ms > 1e-20 else NEG

    def spectrum(self, cols: int, fmin: float = 20.0, fmax: float = 20000.0, n: int = 8192):
        return None

    def close(self):
        self._stop.set()
        if self._finder.is_alive() and self._finder is not threading.current_thread():
            self._finder.join(0.5)
        with self._src_lock:
            srcs = list(self.sources.values())
            self.sources.clear()
            native, self.native = self.native, 0
        if native:
            self._lib.egs_mix_close(native)     # the pass under way finished: the captures are free to close
        for src in srcs:
            src.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
