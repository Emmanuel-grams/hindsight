"""What can be captured: the displays (as DXGI sees them, which is how FFmpeg's ddagrab counts them) and the open windows."""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtGui import QIcon, QImage, QPixmap
from .i18n import tr

_u = ctypes.WinDLL("user32", use_last_error=True)
_k = ctypes.WinDLL("kernel32", use_last_error=True)
_dwm = ctypes.WinDLL("dwmapi")

_u.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
_u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.IsWindowVisible.argtypes = [wintypes.HWND]
_u.IsIconic.argtypes = [wintypes.HWND]
_u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
_u.GetWindow.restype = wintypes.HWND
_u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_u.MonitorFromWindow.restype = ctypes.c_void_p
_u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_size_t)]
_u.GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_u.GetClassLongPtrW.restype = ctypes.c_size_t
_u.GetForegroundWindow.restype = wintypes.HWND
_u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
_u.FindWindowExW.restype = wintypes.HWND
_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.DWORD)]
_adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
_adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
_adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
_k.GetCurrentProcess.restype = wintypes.HANDLE
_u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k.OpenProcess.restype = wintypes.HANDLE
_k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_k.CloseHandle.argtypes = [wintypes.HANDLE]
_dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


# ---------------------------------------------------------------- displays

class _DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", ctypes.c_wchar * 32), ("DesktopCoordinates", wintypes.RECT), ("AttachedToDesktop", wintypes.BOOL),
                ("Rotation", ctypes.c_int), ("Monitor", wintypes.HANDLE)]


class _DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", wintypes.UINT), ("DeviceId", wintypes.UINT),
                ("SubSysId", wintypes.UINT), ("Revision", wintypes.UINT), ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t), ("SharedSystemMemory", ctypes.c_size_t), ("Luid", ctypes.c_int64),
                ("Flags", wintypes.UINT)]


def _release(obj):
    if obj:
        vt = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(obj)


@dataclass
class Monitor:
    adapter: int          # which graphics adapter shows it (ddagrab can only take adapter 0's)
    output: int           # its number on that adapter: ddagrab's output_idx
    name: str             # \\.\DISPLAY1
    friendly: str         # the screen's model, when Windows knows it
    x: int
    y: int
    width: int
    height: int
    primary: bool
    hmonitor: int
    gpu: str
    refresh: float = 0.0

    @property
    def label(self) -> str:
        n = self.friendly or self.name.replace("\\\\.\\", "")
        hz = f" · {self.refresh:.0f} Hz" if self.refresh else ""
        return f"{n} — {self.width} × {self.height}{hz}" + (tr(" (main)") if self.primary else "")


def _screens() -> list[tuple[int, int, str, float]]:
    """Qt's screens: (left, top in Windows' pixels, the monitor's name, refresh rate). Qt reads the names from Windows'
    display configuration, and keeps each screen's top left corner as Windows has it (only sizes are scaled)."""
    out = []
    try:
        from PySide6.QtGui import QGuiApplication
        for s in QGuiApplication.screens():
            g = s.geometry()
            out.append((g.x(), g.y(), (s.model() or s.name() or "").strip(), s.refreshRate()))
    except Exception:
        pass
    return out


def monitors() -> list[Monitor]:
    found: list[Monitor] = []
    try:
        dxgi = ctypes.WinDLL("dxgi")
    except OSError:
        return found
    # IID_IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
    import uuid
    g = uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le
    iid = (ctypes.c_ubyte * 16).from_buffer_copy(g)
    factory = ctypes.c_void_p()
    if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
        return found
    screens = _screens()
    try:
        a = 0
        while True:
            adapter = ctypes.c_void_p()
            vt = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            enum_adapters1 = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(vt[12])
            if enum_adapters1(factory, a, ctypes.byref(adapter)) != 0:
                break
            avt = ctypes.cast(adapter, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            desc1 = _DXGI_ADAPTER_DESC1()
            ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_DXGI_ADAPTER_DESC1))(avt[10])(adapter, ctypes.byref(desc1))
            o = 0
            while True:
                output = ctypes.c_void_p()
                enum_outputs = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(avt[7])
                if enum_outputs(adapter, o, ctypes.byref(output)) != 0:
                    break
                ovt = ctypes.cast(output, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                d = _DXGI_OUTPUT_DESC()
                ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_DXGI_OUTPUT_DESC))(ovt[7])(output, ctypes.byref(d))
                r = d.DesktopCoordinates
                if d.AttachedToDesktop:
                    near = min(screens, key=lambda q: abs(q[0] - r.left) + abs(q[1] - r.top), default=None)
                    name, hz = (near[2], near[3]) if near and abs(near[0] - r.left) + abs(near[1] - r.top) < 64 else ("", 0.0)
                    found.append(Monitor(a, o, d.DeviceName, name, r.left, r.top, r.right - r.left, r.bottom - r.top,
                                         r.left == 0 and r.top == 0, int(d.Monitor or 0), desc1.Description, hz))
                _release(output)
                o += 1
            _release(adapter)
            a += 1
    finally:
        _release(factory)
    found.sort(key=lambda m: (not m.primary, m.adapter, m.output))
    for m in found:
        if not m.refresh:
            m.refresh = refresh_rate(m.name)
    return found


class _DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD), ("dmDriverVersion", wintypes.WORD),
                ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long), ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD), ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD)]


def refresh_rate(device: str) -> float:
    """The display's refresh rate in Hz (device as in Monitor.name), from its current mode; 0 when Windows doesn't say."""
    d = _DEVMODEW()
    d.dmSize = ctypes.sizeof(_DEVMODEW)
    if _u.EnumDisplaySettingsW(device, -1, ctypes.byref(d)) and d.dmDisplayFrequency > 1:   # ENUM_CURRENT_SETTINGS
        return float(d.dmDisplayFrequency)
    return 0.0


# HDR: Windows' display configuration says, for each display, whether it can show HDR and whether HDR is on
class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", ctypes.c_long)]


class _PATH_SOURCE(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32), ("statusFlags", ctypes.c_uint32)]


class _RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class _PATH_TARGET(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32), ("rotation", ctypes.c_uint32), ("scaling", ctypes.c_uint32),
                ("refreshRate", _RATIONAL), ("scanLineOrdering", ctypes.c_uint32), ("targetAvailable", wintypes.BOOL),
                ("statusFlags", ctypes.c_uint32)]


class _PATH(ctypes.Structure):
    _fields_ = [("sourceInfo", _PATH_SOURCE), ("targetInfo", _PATH_TARGET), ("flags", ctypes.c_uint32)]


class _MODE(ctypes.Structure):
    _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapterId", _LUID), ("data", ctypes.c_byte * 48)]


class _COLOR_INFO(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("value", ctypes.c_uint32), ("colorEncoding", ctypes.c_uint32), ("bitsPerColorChannel", ctypes.c_uint32)]


class _SOURCE_NAME(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("viewGdiDeviceName", wintypes.WCHAR * 32)]


def hdr_states() -> dict[str, tuple[bool, bool]]:
    """{device name, as in Monitor.name: (can show HDR, HDR is on)} for every display in use."""
    out: dict[str, tuple[bool, bool]] = {}
    n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
    try:
        if _u.GetDisplayConfigBufferSizes(2, ctypes.byref(n_paths), ctypes.byref(n_modes)):     # QDC_ONLY_ACTIVE_PATHS
            return out
        paths_, modes = (_PATH * n_paths.value)(), (_MODE * n_modes.value)()
        if _u.QueryDisplayConfig(2, ctypes.byref(n_paths), paths_, ctypes.byref(n_modes), modes, None):
            return out
        for p in paths_[:n_paths.value]:
            name = _SOURCE_NAME(1, ctypes.sizeof(_SOURCE_NAME), p.sourceInfo.adapterId, p.sourceInfo.id)
            info = _COLOR_INFO(9, ctypes.sizeof(_COLOR_INFO), p.targetInfo.adapterId, p.targetInfo.id)   # ADVANCED_COLOR
            if _u.DisplayConfigGetDeviceInfo(ctypes.byref(name)) or _u.DisplayConfigGetDeviceInfo(ctypes.byref(info)):
                continue
            out[name.viewGdiDeviceName] = (bool(info.value & 1), bool(info.value & 2))
    except (OSError, AttributeError):
        pass
    return out


def hdr_on(m: Monitor) -> bool:
    return hdr_states().get(m.name, (False, False))[1]


class _SDR_WHITE(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("SDRWhiteLevel", ctypes.c_uint32)]


def sdr_white(m: Monitor) -> float:
    """How bright Windows shows ordinary (SDR) white on this screen while it's in HDR, in nits: Settings › Display ›
    HDR › SDR content brightness. 203 (the usual reference white) when Windows doesn't say."""
    n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
    try:
        if _u.GetDisplayConfigBufferSizes(2, ctypes.byref(n_paths), ctypes.byref(n_modes)):
            return 203.0
        paths_, modes = (_PATH * n_paths.value)(), (_MODE * n_modes.value)()
        if _u.QueryDisplayConfig(2, ctypes.byref(n_paths), paths_, ctypes.byref(n_modes), modes, None):
            return 203.0
        for p in paths_[:n_paths.value]:
            name = _SOURCE_NAME(1, ctypes.sizeof(_SOURCE_NAME), p.sourceInfo.adapterId, p.sourceInfo.id)
            if _u.DisplayConfigGetDeviceInfo(ctypes.byref(name)) or name.viewGdiDeviceName != m.name:
                continue
            w = _SDR_WHITE(11, ctypes.sizeof(_SDR_WHITE), p.targetInfo.adapterId, p.targetInfo.id)   # SDR_WHITE_LEVEL
            if not _u.DisplayConfigGetDeviceInfo(ctypes.byref(w)) and w.SDRWhiteLevel:
                return max(40.0, min(1000.0, w.SDRWhiteLevel * 80.0 / 1000.0))     # 1000 is 80 nits
    except (OSError, AttributeError):
        pass
    return 203.0


def monitor_index_of(hwnd: int, mons: list[Monitor]) -> int:
    """Which of these displays the window is mostly on (-1: none)."""
    return next((i for i, m in enumerate(mons) if hwnd and on_monitor(hwnd, m)), -1)


def webcams() -> list[str]:
    """The cameras DirectShow offers (FFmpeg's dshow input names them). Takes about half a second."""
    import re
    import subprocess
    from . import paths
    try:
        r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                           capture_output=True, timeout=10, creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        return []
    text = r.stderr.decode("utf-8", "replace")
    # cameras say "(video)"; a virtual camera that isn't running yet says "(none)" (microphones say "(audio)")
    return [m.group(1) for m in re.finditer(r'"([^"]+)" \((?:video|none)\)', text)]


RAW_ORDER = ("nv12", "yuyv422", "uyvy422", "yuv420p", "bgr24", "bgr0", "rgb24")     # pictures a card sends, best first


def parse_modes(text: str) -> list[tuple[int, int, float, str]]:
    """The pictures in DirectShow's list of a device's options (FFmpeg's -list_options): (width, height, frames a
    second, pixel format or "mjpeg"), each size at its most frames a second, best first: the most frames a second (up
    to 60), then the largest, then sent as it is (no JPEG to unpack), in the order of RAW_ORDER."""
    import re
    found: dict[tuple, float] = {}
    for m in re.finditer(r"(vcodec|pixel_format)=(\S+)\s+min s=(\d+)x(\d+) fps=([\d.]+)\s+max s=(\d+)x(\d+) "
                         r"fps=([\d.]+)", text):
        kind, fmt = m.group(1), m.group(2)
        if kind == "vcodec" and fmt != "mjpeg":
            continue                                    # H.264 from the device and the like: not taken
        w, h, fps = int(m.group(6)), int(m.group(7)), float(m.group(8))
        fps = round(fps, 2)
        key = (w, h, fmt)
        found[key] = max(found.get(key, 0.0), fps)

    def rank(k):
        (w, h, fmt), fps = k
        raw = RAW_ORDER.index(fmt) if fmt in RAW_ORDER else len(RAW_ORDER) + (1 if fmt == "mjpeg" else 0)
        return (-min(round(fps), 60), -(w * h), raw, -fps)
    return [(w, h, fps, fmt) for (w, h, fmt), fps in sorted(found.items(), key=rank)]


def card_modes(name: str) -> list[tuple[int, int, float, str]]:
    """A capture card's pictures (parse_modes). Takes about a second; [] when it can't be asked (in use, gone)."""
    import subprocess
    from . import paths
    try:
        r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-f", "dshow", "-list_options", "true", "-i", f"video={name}"],
                           capture_output=True, timeout=15, creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_modes(r.stderr.decode("utf-8", "replace"))


def mode_key(m: tuple[int, int, float, str]) -> str:
    return f"{m[0]}x{m[1]}@{m[2]:g}/{m[3]}"


def mode_label(m: tuple[int, int, float, str]) -> str:
    return f"{m[0]} × {m[1]}, {m[2]:g} fps" + (" (JPEG)" if m[3] == "mjpeg" else "")


def card_sound_for(card: str, devices) -> str:
    """The recording device a capture card's sound most likely comes in on: the one whose name shares a word with the
    card's ("Cam Link 4K" and "Digital Audio Interface (Cam Link 4K)"). "" when none does."""
    import re
    common = {"usb", "video", "audio", "device", "capture", "digital", "interface", "input", "microphone", "line",
              "the", "and", "hd", "hdmi", "camera", "webcam"}
    words = {w for w in re.findall(r"[a-z0-9]+", card.lower()) if len(w) >= 3 and w not in common}
    best, score = "", 0
    for d in devices:
        n = len(words & set(re.findall(r"[a-z0-9]+", d.name.lower())))
        if n > score:
            best, score = d.id, n
    return best


# ---------------------------------------------------------------- windows

@dataclass
class Window:
    hwnd: int
    title: str
    exe: str
    cls: str
    icon: QIcon | None = None

    @property
    def label(self) -> str:
        app = os.path.splitext(os.path.basename(self.exe))[0] if self.exe else ""
        t = self.title if len(self.title) <= 60 else self.title[:57] + "…"
        return f"{t}" + (f"  ·  {app}" if app and app.lower() not in self.title.lower() else "")


def _owner(hwnd: int) -> int:
    """The window whose program a window belongs to. A Store app's window is a frame of ApplicationFrameHost.exe's
    (the same program for every Store app) with the app's own window inside it while the app runs: that one's."""
    cb = ctypes.create_unicode_buffer(32)
    if _u.GetClassNameW(hwnd, cb, 32) and cb.value == "ApplicationFrameWindow":
        inner = _u.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
        if inner:
            return int(inner)
    return hwnd


def exe_of(hwnd: int) -> str:
    """The program file a window belongs to (a Store app's own, not ApplicationFrameHost.exe), "" if unknown."""
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(_owner(hwnd), ctypes.byref(pid))
    h = _k.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
    finally:
        _k.CloseHandle(h)
    return ""


def _icon(hwnd: int) -> QIcon | None:
    res = ctypes.c_size_t(0)
    for kind in (1, 2, 0):                                  # ICON_BIG, ICON_SMALL2, ICON_SMALL
        if _u.SendMessageTimeoutW(hwnd, 0x007F, kind, 0, 0x0002, 50, ctypes.byref(res)) and res.value:   # WM_GETICON
            break
        res.value = 0
    h = res.value or _u.GetClassLongPtrW(hwnd, -14) or _u.GetClassLongPtrW(hwnd, -34)   # GCLP_HICON, GCLP_HICONSM
    if not h:
        return None
    try:
        img = QImage.fromHICON(h)
        if not img.isNull():
            return QIcon(QPixmap.fromImage(img))
    except Exception:
        pass
    return None


def _cloaked(hwnd: int) -> bool:
    v = wintypes.DWORD(0)
    _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), 4)            # DWMWA_CLOAKED
    return bool(v.value)


include_own = False        # Hindsight's own windows are listed too (Record Hindsight's windows is on)


def windows(own_pid: int | None = None) -> list[Window]:
    """Top-level windows a person would call windows: visible, titled, not tool windows, not hidden by Windows; not
    Hindsight's own unless include_own."""
    own_pid = own_pid if own_pid is not None else (-1 if include_own else os.getpid())
    out: list[Window] = []
    skip_cls = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow"}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not _u.IsWindowVisible(hwnd) or _cloaked(hwnd):
            return True
        ex = _u.GetWindowLongPtrW(hwnd, -20)                            # GWL_EXSTYLE
        if ex & 0x80 and not ex & 0x40000:                              # WS_EX_TOOLWINDOW without WS_EX_APPWINDOW
            return True
        if _u.GetWindow(hwnd, 4) and not ex & 0x40000:                  # owned windows (dialogs) aren't listed
            return True
        n = _u.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _u.GetWindowTextW(hwnd, buf, n + 1)
        cb = ctypes.create_unicode_buffer(256)
        _u.GetClassNameW(hwnd, cb, 256)
        if cb.value in skip_cls:
            return True
        pid = wintypes.DWORD()
        _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True
        out.append(Window(int(hwnd), buf.value, exe_of(hwnd), cb.value))
        return True

    _u.EnumWindows(each, 0)
    for w in out:
        w.icon = _icon(w.hwnd)
    return out


def find_window(title: str, exe: str) -> Window | None:
    """The window to capture: the same title, else the same program."""
    ws = windows()
    w = next((x for x in ws if x.title == title), None)
    if w is None and exe:
        w = next((x for x in ws if x.exe.lower() == exe.lower()), None)
    return w


_u.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_u.OpenInputDesktop.restype = wintypes.HANDLE
_u.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]
_u.CloseDesktop.argtypes = [wintypes.HANDLE]


def _integrity(process) -> int | None:
    """A process's integrity level (0x2000 a program as the person runs it, 0x3000 as administrator), or None when
    its token can't be read (it has more rights than this one)."""
    tok = wintypes.HANDLE()
    if not _adv.OpenProcessToken(process, 0x0008, ctypes.byref(tok)):           # TOKEN_QUERY
        return None
    try:
        buf = ctypes.create_string_buffer(256)
        need = wintypes.DWORD(0)
        if not _adv.GetTokenInformation(tok, 25, buf, len(buf), ctypes.byref(need)):     # TokenIntegrityLevel
            return None
        sid = ctypes.c_void_p.from_buffer(buf).value                           # TOKEN_MANDATORY_LABEL.Label.Sid
        n = _adv.GetSidSubAuthorityCount(sid)[0]
        return int(_adv.GetSidSubAuthority(sid, n - 1)[0]) if n else None
    finally:
        _k.CloseHandle(tok)


_own_level: int | None = None


def above_us(hwnd: int) -> bool:
    """Whether a window's program runs with more rights than Hindsight (as administrator): Windows then keeps its
    input from Hindsight (UIPI), so the keys and clicks pressed in it can't be read."""
    global _own_level
    if _own_level is None:
        _own_level = _integrity(_k.GetCurrentProcess()) or 0x2000
    if _own_level >= 0x3000:
        return False                                        # Hindsight runs as administrator itself
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False
    h = _k.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        level = _integrity(h)
    finally:
        _k.CloseHandle(h)
    return level is None or level > _own_level


def desktop_ready() -> bool:
    """Whether the screen can be captured now: the desktop taking input is the person's own ("Default"), not the
    secure one Windows shows for a UAC prompt, the lock or sign-in screen or Ctrl+Alt+Del. While that one is shown,
    Desktop Duplication loses the screen (FFmpeg's ddagrab ends) and can't get it back."""
    h = _u.OpenInputDesktop(0, False, 0x0001)               # DESKTOP_READOBJECTS; refused for the secure desktop
    if not h:
        return False
    try:
        name = ctypes.create_unicode_buffer(64)
        need = wintypes.DWORD(0)
        if _u.GetUserObjectInformationW(h, 2, name, ctypes.sizeof(name), ctypes.byref(need)):     # UOI_NAME
            return name.value.lower() == "default"
        return True
    finally:
        _u.CloseDesktop(h)


def foreground() -> Window | None:
    """The window in front (for naming clips after the game being played)."""
    return window_of(int(_u.GetForegroundWindow() or 0))


def window_of(h: int) -> Window | None:
    if not h:
        return None
    n = _u.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(max(1, n + 1))
    _u.GetWindowTextW(h, buf, n + 1)
    return Window(int(h), buf.value, exe_of(h), "")


def foreground_hwnd() -> int:
    return int(_u.GetForegroundWindow() or 0)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def fills_screen(hwnd: int) -> bool:
    """The window covers its whole display: a game in full screen or borderless (or a video in full screen)."""
    r = wintypes.RECT()
    if not _u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return False
    mon = _u.MonitorFromWindow(wintypes.HWND(hwnd), 2)                  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not mon or not _u.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    cls = ctypes.create_unicode_buffer(64)
    _u.GetClassNameW(wintypes.HWND(hwnd), cls, 64)
    if cls.value in ("Progman", "WorkerW"):                             # the desktop
        return False
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def window_size(hwnd: int) -> tuple[int, int]:
    r = wintypes.RECT()
    _u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.right - r.left, r.bottom - r.top


_u.IsWindow.argtypes = [wintypes.HWND]


def window_alive(hwnd: int) -> bool:
    return bool(hwnd) and bool(_u.IsWindow(wintypes.HWND(hwnd)))


def minimized(hwnd: int) -> bool:
    return bool(_u.IsIconic(wintypes.HWND(hwnd)))


def on_monitor(hwnd: int, m: Monitor) -> bool:
    """The window is mostly on this display. (Compared by place and size: the same display's HMONITOR from the window's
    side and from the display list can be different numbers.)"""
    mon = _u.MonitorFromWindow(wintypes.HWND(hwnd), 2)                  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not mon or not _u.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    r = mi.rcMonitor
    return (r.left, r.top, r.right - r.left, r.bottom - r.top) == (m.x, m.y, m.width, m.height)


def class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value


def cursor_monitor_index(mons: list[Monitor]) -> int:
    """Which of these displays the mouse pointer is on (-1: none)."""
    pt = wintypes.POINT()
    if not _u.GetCursorPos(ctypes.byref(pt)):
        return -1
    return next((i for i, m in enumerate(mons) if m.x <= pt.x < m.x + m.width and m.y <= pt.y < m.y + m.height), -1)
