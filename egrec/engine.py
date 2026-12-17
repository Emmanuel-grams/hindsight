"""The capture engine: one FFmpeg process that takes the screen on the graphics card, encodes it there, and writes it in
pieces of one second. Instant replay keeps the newest pieces; a clip is the last minutes of them joined without being
encoded again; a recording is every piece from start to stop. Nothing runs while neither is on.

Sound comes from egcore.dll (WASAPI: what the PC plays, and the microphone) through named pipes, written by its sound
feeds (one thread per track, egs_feed_*), each kept on the same clock as the picture:

- The picture's time is set by FFmpeg's setpts from the wall clock of its first frame, minus T0, the moment the session
  started (time.time()); the audio's first sample is the one recorded at T0 (QPC, time.perf_counter(), read together).
- Every block of sound goes where its recording time says it belongs: early sound before T0 is dropped, a late start
  or a gap is filled with silence, and drift between the sound card's clock and the PC's is corrected the same way.
"""
from __future__ import annotations

import collections
import ctypes
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from . import audio, camera, children, covers, crashlog, edits, egcore, encoders, filters, loud, mempieces, paths, personkey, sources
from .i18n import tr, trn

SEGMENT = 1.0                 # seconds in a piece
# settings the running capture can't take: FFmpeg starts again with them (instant replay keeps what it holds when the new
# capture makes the same kind of pieces; see Engine._keep)
RESTARTS = ("source", "region", "monitor", "window_title", "fps", "resolution", "custom_size", "cursor", "encoder", "codec", "quality",
            "game_only",
            "layout", "pip_main", "pip_swap", "pip_corner", "vfr", "hdr", "webcam", "webcam_corner", "webcam_size",
            "system_audio", "mic", "system_device", "mic_device", "separate_tracks", "audio_bitrate", "mic_noise",
            "mic_gate", "mic_gate_db", "mic_even", "mic_tone", "duck", "game_track", "program_tracks", "buffer_folder",
            "mic2", "mic2_device", "sync_cam_ms", "program_slots", "audio_lossless", "rate_control", "enc_mbps",
            "keyframe_s", "enc_speed", "enc_bframes", "enc_lookahead", "replay_memory", "webcam_mirror", "webcam_zoom",
            "webcam_shape", "webcam_border", "webcam_x", "webcam_y", "webcam_key", "webcam_wall_at", "card_device",
            "card_mode", "card_sound", "card_audio")
BEHIND = 1.5                  # seconds the encoder may fall behind the screen before it's said (frames are being lost)
LOG_CAP = 4 << 20             # bytes a capture's log (ffmpeg.log, feeds.log) grows to; past it, it's kept as .1.log
STALL = 20.0                  # seconds without a new frame from a screen grab that always makes them: FFmpeg is stuck
QUIET = 30.0                  # seconds without FFmpeg's progress (it says it every second): FFmpeg is stuck
# never counted as games when they fill the screen (Settings › Instant replay › Only while you play adds to these)
NOT_GAMES = {"chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "opera_gx.exe", "brave.exe", "vivaldi.exe",
             "vlc.exe", "mpv.exe", "mpc-hc64.exe", "mpc-be64.exe", "potplayermini64.exe", "wmplayer.exe", "video.ui.exe",
             "microsoft.media.player.exe", "powerpnt.exe", "teams.exe", "ms-teams.exe", "zoom.exe", "discord.exe",
             "obs64.exe", "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe", "egplayer.exe", "photos.exe",
             "code.exe", "devenv.exe", "acrord32.exe", "acrobat.exe", "winword.exe", "excel.exe",
             # talking and music: never the game, always a track of their own
             "discordptb.exe", "discordcanary.exe", "ts3client_win64.exe", "teamspeak.exe", "skype.exe", "slack.exe",
             "telegram.exe", "whatsapp.exe", "signal.exe", "mumble.exe", "guilded.exe", "spotify.exe", "itunes.exe",
             "applemusic.exe", "tidal.exe", "deezer.exe", "aimp.exe", "foobar2000.exe", "musicbee.exe", "winamp.exe",
             "battle.net.exe", "eadesktop.exe", "upc.exe", "galaxyclient.exe", "riotclientux.exe",
             "riotclientservices.exe", "xboxpcapp.exe", "medal.exe", "nvidia app.exe", "nvcontainer.exe"}
SPLITS = {"30m": ("time", 30 * 60), "60m": ("time", 60 * 60), "4gb": ("size", 4 * 1024 ** 3)}


def _exes(text: str) -> set[str]:
    """Program files written by hand, separated by commas or spaces ("game", "game.exe")."""
    out = set()
    for w in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        w = w.strip().strip('"').lower()
        if w:
            out.add(w if w.endswith(".exe") else w + ".exe")
    return out
SOUND_KEYS = ("system_audio", "mic", "system_device", "mic_device")      # often taken as it runs (Engine._sound_fits)
PROGRAM_SLOTS = 12            # places for programs' own tracks (each takes one program at a time); 6, 8 or 12 are used
SOURCES = ("system", "mic", "mic2", "card")
SOURCE_NAMES = {"system": "PC sound", "mic": "Microphone", "mic2": "Microphone 2", "card": "Capture card"}
TOLERANCE = 0.02              # seconds sound may be off before it is put right
APP_TIMED = ("app", "mix", "notme")     # sound timed by process loopback's stamps (AudioHub.lag)
GAPPY = ("system", "app", "notme")      # loopback: nothing comes while it's quiet (Feed: silence, then sound exactly)
BUFFER_NAME = "Hindsight replay"  # the folder of its own the replay keeps its pieces in, in a place chosen in Settings
NATIVE_MOST = 240             # "the screen's own rate" goes up to this: Windows' screen capture gives about 260 a second
MAX_WIDTH = {"h264": 4096, "hevc": 8192, "av1": 8192}       # the widest picture each codec takes (graphics cards' limits)
DESKTOP = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}   # the desktop and taskbars: the pointer says
# the picture's time: the wall clock of its first frame, less T0 (the same for the screen, every screen and the camera)
# the colour the processor's conversion makes, said on the frames (the encoder takes the file's tags from them)
SW_TAGS = ",setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"
HDR_TAGS = ",setparams=colorspace=bt2020nc:color_primaries=bt2020:color_trc=smpte2084:range=tv"
# A source's frames on the session's clock: its own times (from 0) plus where its first frame was, in real time. That
# is learnt from the frames' arrival over the first 180 frames, the earliest one counting: a frame can only arrive late,
# and Windows Graphics Capture hands frames over up to ~50 ms late while the graph is busy (every screen at once).
SETPTS = ("setpts='st(0,if(eq(N,0),RTCTIME-PTS*TB*1000000,if(lt(N,180),min(ld(0),RTCTIME-PTS*TB*1000000),ld(0))));"
          "PTS+(ld(0)-{t0})/(TB*1000000)'")


def _even(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def _grab_rate(fps: int) -> int:
    """How often a screen is grabbed for a recording of fps frames a second: four times as often, and the frame rate
    filter keeps the grab nearest each frame's time. Grabbed at the frame rate itself, the grabs' small wobble in timing
    put two of them in one frame's place and none in the next: a picture lost and the one before shown twice, about 5
    times a second at 60 fps (measured: 54.6 new pictures a second; grabbed at 240 and thinned to 60, 60.3, every one).
    The filter comes before the pictures leave the graphics card, so only the kept ones cost anything."""
    return min(fps * 4, 1000)


@dataclass
class VideoPlan:
    """How the picture is made: the filter graph's lines (the last ends in [v]) and what goes with them."""
    graph: list
    name: str
    size: tuple
    codec: str
    frames: str = ""                  # "" (as the encoder's feed takes them), "sw" (made on the processor), "hdr"
    pre: list = field(default_factory=list)          # FFmpeg arguments before the inputs (a shared graphics device)
    inputs: list = field(default_factory=list)       # inputs after the sound's (the camera)
    selector: str = ""                # "follow" / "pip": the picture follows the screen in use, switched while it runs
    sel_inputs: int = 0
    sel_map: str = ""
    screens: list = field(default_factory=list)
    cam: str = ""
    parts: list = field(default_factory=list)        # graphs of their own (a screen each) whose outputs graph joins
    covers: list = field(default_factory=list)       # covers.Area for each graph that covers chosen windows

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
_k32.CreateNamedPipeW.restype = wintypes.HANDLE
_k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                             wintypes.HANDLE]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.GetDiskFreeSpaceExW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong), ctypes.c_void_p, ctypes.c_void_p]
_k32.QueryUnbiasedInterruptTime.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
INVALID = wintypes.HANDLE(-1).value
# FFmpeg's screen grab (vsrc_ddagrab.c) lost the screen, which Desktop Duplication can't get back: the secure desktop
# came and went, a game changed the display mode, the screen's size or rotation changed, the graphics driver started
# again; or it started while the secure desktop was shown. ("Selected output not supported", a screen on another
# graphics card, isn't one: that one stays.)
SCREEN_LOST = ("acquirenextframe failed", "releaseframe failed", "output parameters changed",
               "desktop duplication access denied")


def asleep_so_far() -> float:
    """Seconds this PC has been asleep or hibernated since it started, give or take a constant: the performance
    counter (time.perf_counter, which every time of a capture is in) counts that time, the unbiased interrupt time
    doesn't. Two readings apart say how long it slept between them, and a busy or stalled process doesn't change it."""
    t = ctypes.c_ulonglong(0)
    _k32.QueryUnbiasedInterruptTime(ctypes.byref(t))
    return time.perf_counter() - t.value / 1e7


def free_space(folder: Path) -> int:
    n = ctypes.c_ulonglong(0)
    if _k32.GetDiskFreeSpaceExW(str(folder), ctypes.byref(n), None, None):
        return n.value
    return -1


def size_text(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("bytes", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip().strip(".")
    return re.sub(r"\s+", " ", text)[:80] or "Capture"


def clean_buffer(root: Path):
    """Takes away what earlier runs left in a replay folder: only Hindsight's own session folders (s and digits, with
    pieces in them or nothing), so a folder chosen by mistake loses nothing else."""
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for e in entries:
        if not (e.is_dir(follow_symlinks=False) and re.fullmatch(r"s\d+", e.name)):
            continue
        try:
            inside = os.listdir(e.path)
        except OSError:
            continue
        if any(n.startswith("recording-") and n.endswith(".json") for n in inside):
            continue                            # a recording being saved from it (Engine.recover_recordings)
        if not inside or "list.csv" in inside or any(n.startswith("seg_") for n in inside):
            shutil.rmtree(e.path, ignore_errors=True)


def _listed(folder: Path) -> list:
    """The pieces a capture folder's list names that are on the disk (after a crash; those kept in memory are gone)."""
    segs = []
    try:
        lines = (folder / "list.csv").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return segs
    for line in lines:
        parts = line.split(",")
        if len(parts) < 3:
            continue
        try:
            g = Segment(parts[0], float(parts[1]), float(parts[2]), folder=folder)
            g.size = (folder / g.name).stat().st_size
        except (ValueError, OSError):
            continue
        if g.size:
            segs.append(g)
    return segs


def runs(segs: list) -> list[list]:
    """Pieces in stretches without a gap (a recording's pause leaves some out)."""
    out: list[list] = []
    for g in segs:
        if out and out[-1][-1].folder == g.folder and abs(g.start - out[-1][-1].end) < 0.05:
            out[-1].append(g)
        else:
            out.append([g])
    return out


def custom_size(res) -> tuple[int, int] | None:
    """A custom size ("1600x900", Settings › Video › Size › Custom) as numbers; None for anything else."""
    try:
        a, b = str(res).lower().split("x", 1)
        w, h = int(a), int(b)
    except ValueError:
        return None
    return (w, h) if w >= 16 and h >= 16 else None


def _fit(w: int, h: int, res) -> tuple[int, int]:
    """A picture's size with the chosen Size, never larger than it is: "native"; a number of lines (the width follows
    the picture's shape); or a custom width x height, which the picture fits inside keeping its shape (a 16:9 screen
    at 1440x1080 is 1440x810: no bars, nothing stretched). Even numbers, as the encoders want."""
    box = custom_size(res)
    if box is not None:
        bw, bh = box
        if w <= bw and h <= bh:
            return w, h
        if w * bh <= bw * h:                            # the height is what's short
            return max(2, w * bh // max(1, h) // 2 * 2), max(2, bh // 2 * 2)
        return max(2, bw // 2 * 2), max(2, h * bw // max(1, w) // 2 * 2)
    if res != "native" and str(res).isdigit() and int(res) < h:
        return int(w * int(res) / max(1, h)) // 2 * 2, int(res)
    return w, h


class _With:
    """The settings as they would be with some changed."""

    def __init__(self, settings, changes: dict):
        self.s, self.c = settings, changes

    def __getitem__(self, key):
        return self.c[key] if key in self.c else self.s[key]


def slot_count(s) -> int:
    """How many programs get tracks of their own at once (Settings › Sound)."""
    try:
        n = int(s["program_slots"])
    except (TypeError, ValueError):
        n = 6
    return n if n in (6, 8, 12) else 6


def _source_on(s, key: str) -> bool:
    """PC sound, the microphone, the second microphone or the capture card's sound is switched on (the second
    microphone with a device chosen, the card's sound while the card is captured and its device is known)."""
    if key == "system":
        return bool(s["system_audio"])
    if key == "mic":
        return bool(s["mic"])
    if key == "card":
        return s["source"] == "card" and bool(s["card_device"]) and bool(s["card_sound"]) and bool(s["card_audio"])
    return bool(s["mic2"]) and bool(s["mic2_device"])


def card_mode(s) -> tuple[int, int, float, str] | None:
    """The capture card's picture as chosen: (width, height, frames a second, pixel format or "mjpeg")."""
    try:
        size, rest = str(s["card_mode"] or "").split("@")
        fps, fmt = rest.split("/")
        w, h = (int(v) for v in size.split("x"))
        return w, h, float(fps), fmt
    except ValueError:
        return None


def _own_tracks(s) -> list[tuple[str, str]]:
    """The game's and the programs' tracks: (the hub's key, the track's name). The programs' are places that each take
    one program with sound at a time (AudioHub._assign), so a program that starts later still gets a track without
    capture starting again; a clip keeps only those with a program heard in it, named after it (Engine._clip_tracks)."""
    own = []
    if s["separate_tracks"]:
        if s["game_track"]:
            own.append(("game", "Game"))
        if s["program_tracks"]:
            own += [(f"slot:{i}", f"Program {i + 1}") for i in range(slot_count(s))]
    return own


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _mix_graph(labels: list[str], sep: bool, duck: bool) -> tuple[list[str], list[str]]:
    """The sound tracks from the sources' pads ([system], [mic], [mic2], those there are): with two or more, the mix
    first, and with separate tracks each on its own after it. Lowering the game while you talk: PC sound in the mix
    only, keyed by the microphones (their own tracks stay as they were). Returns (graph lines, FFmpeg's -map args)."""
    if len(labels) < 2:
        return [], (["-map", f"[{labels[0]}]"] if labels else [])
    graph = []
    voices = [k for k in labels if k != "system"]
    duck = duck and "system" in labels and bool(voices)
    for k in labels:
        outs = [f"{k}A"] + ([f"{k}B"] if sep else []) + ([f"{k}K"] if duck and k in voices else [])
        graph.append(f"[{k}]asplit={len(outs)}{''.join(f'[{o}]' for o in outs)}" if len(outs) > 1 else
                     f"[{k}]anull[{k}A]")
    ins = [f"{k}A" for k in labels]
    if duck:
        key = f"{voices[0]}K"
        if len(voices) > 1:
            graph.append("".join(f"[{k}K]" for k in voices) + f"amix=inputs={len(voices)}:normalize=0[voiceK]")
            key = "voiceK"
        graph.append(f"[systemA][{key}]{edits.DUCK}[systemD]")
        ins = ["systemD" if k == "system" else f"{k}A" for k in labels]
    graph.append("".join(f"[{x}]" for x in ins) + f"amix=inputs={len(ins)}:normalize=0:duration=longest:"
                 "dropout_transition=0[mix]")
    return graph, ["-map", "[mix]"] + ([x for k in labels for x in ("-map", f"[{k}B]")] if sep else [])


def _track_titles(labels: list[str], separate: bool, own: list) -> list[str]:
    """The names of a capture's sound tracks, in order (labels: "system", "mic" and "mic2", those it has): with two or
    more, the mix first (and each on its own with separate tracks)."""
    if len(labels) >= 2:
        mix = "PC sound and microphone" if "system" in labels or "card" in labels else "Microphones"
        titles = [mix] + ([SOURCE_NAMES[k] for k in labels] if separate else [])
    elif labels:
        titles = [SOURCE_NAMES[labels[0]]]
    else:
        titles = []
    return titles + [title for _, title in own]


def _quoted(path: str) -> str:
    """A path for FFmpeg's concat lists, between single quotes."""
    return "'" + path.replace("'", "'\\''") + "'"


def unique(path: Path, taken=()) -> Path:
    """path, or with (2), (3)… when there's a file of that name, or one about to be written (taken)."""
    if not path.exists() and path not in taken:
        return path
    for i in range(2, 1000):
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists() and p not in taken:
            return p
    return path


# ---------------------------------------------------------------- named pipes

class _Log:
    """A capture's log, which runs as long as instant replay does (days, maybe): written a second's lines at a time,
    not opened for every line (a warning FFmpeg repeats every frame would otherwise be 60 opens and virus scans a
    second), and never past LOG_CAP: then it's kept as <name>.1.log, replacing the one before, and starts again. Shut
    between writes, so the session's folder can always be taken away. One thread writes each."""

    def __init__(self, path: Path):
        self.path, self.lines, self.last, self.size = path, [], 0.0, -1

    def add(self, text: str):
        self.lines.append(text)
        now = time.monotonic()
        if now - self.last >= 1.0 or len(self.lines) >= 200:
            self.last = now
            self.flush()

    def flush(self):
        if not self.lines:
            return
        text, self.lines = "".join(self.lines), []
        try:
            if self.size < 0:
                self.size = self.path.stat().st_size if self.path.exists() else 0
            if self.size > LOG_CAP:
                os.replace(self.path, self.path.with_name(self.path.stem + ".1.log"))
                self.size = 0
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(text)
            self.size += len(text)
        except OSError:
            pass


class Pipe:
    """The server end of \\\\.\\pipe\\<name>: FFmpeg opens it as a file and reads raw samples from it."""

    def __init__(self, name: str):
        self.name = "\\\\.\\pipe\\" + name
        # outbound, and made here first (no other program got the name before); bytes, waiting; and only for this PC:
        # Windows would otherwise let another computer on the network open a named pipe
        self.h = _k32.CreateNamedPipeW(self.name, 0x2 | 0x00080000, 0x8, 1, 1 << 20, 1 << 20, 0, None)
        if self.h in (None, INVALID):
            raise OSError(ctypes.get_last_error(), "CreateNamedPipe failed")
        self.connected = False

    def connect(self) -> bool:
        ok = _k32.ConnectNamedPipe(self.h, None)
        self.connected = bool(ok) or ctypes.get_last_error() == 535       # ERROR_PIPE_CONNECTED
        return self.connected

    def write(self, data: bytes) -> bool:
        """All of it, waiting while the pipe is full (FFmpeg reads at its own pace). The bytes go to Windows as they are,
        not copied first."""
        if not isinstance(data, bytes):
            data = bytes(data)
        done = wintypes.DWORD(0)
        while data:
            if not _k32.WriteFile(self.h, data, len(data), ctypes.byref(done), None):
                return False
            data = data[done.value:]
        return True

    def take(self):
        """The handle, handed over (a native feed's from now: it waits for FFmpeg, writes, and closes it); None if it
        has gone already. unblock() still works: by name."""
        h, self.h = self.h, None
        return h

    def give_back(self, h):
        """A handle taken that wasn't used after all."""
        if h is not None and self.h is None:
            self.h = h

    def unblock(self):
        """If nobody connected (FFmpeg didn't start), connect to ourselves so the waiting thread can leave."""
        if not self.connected:
            h = _k32.CreateFileW(self.name, 0x80000000, 0, None, 3, 0, None)
            if h not in (None, INVALID):
                _k32.CloseHandle(h)

    def close(self):
        if self.h:
            _k32.CloseHandle(self.h)
            self.h = None


# ---------------------------------------------------------------- the sound going in

class AudioHub:
    """What sound is captured, open while something needs it (meters on screen, a session): the PC's sound and the
    microphone, and with separate tracks the game's and chosen programs' own sound (process loopback)."""

    def __init__(self, settings, game=None):
        self.s = settings
        self.game = game or (lambda procs: 0)       # the first process of the program being played (0: none known)
        self.caps: dict[str, audio.Capture | None] = {}
        self.errors: dict[str, str] = {}
        self._opened_for: dict[str, tuple] = {}
        self._lock = threading.Lock()
        self._retry_at: dict[str, float] = {}
        self._mix_failed_until = 0.0            # programs' sound couldn't be mixed: the PC's sound as it is meanwhile
        self._notme_failed_until = 0.0          # PC sound without Hindsight's own couldn't be had: as it is meanwhile
        # the programs' own tracks, while capture runs: the program in each (first process, program file), and what was
        # in each and when there was sound in it, on time.perf_counter()'s clock, for naming a clip's tracks
        self.capturing = False
        # How late process loopback's stamps put a program's sound, against the PC's sound from the device (lag()):
        # measured while both are captured, kept for when they aren't.
        self._taps: dict[str, collections.deque] = {}      # key -> recent blocks: (when, bytes, channels, capture)
        self._tap_lock = threading.Lock()
        self._lag_est: dict[str, tuple] = {}               # key -> (the capture measured, its last measurements, when)
        self._lag_by: dict[str, float] = {}
        try:
            self._lag_all = max(0.0, min(0.08, float(settings["app_sound_lag_ms"]) / 1000.0))
        except (TypeError, ValueError):
            self._lag_all = 0.01
        self._lag_learned: float | None = None              # a new measurement, kept in the settings by ensure()
        self._aligner: threading.Thread | None = None
        self.slots: list[tuple[int, str] | None] = [None] * PROGRAM_SLOTS
        self.slot_log: list[tuple[float, int, str, str]] = []     # (when, slot, program file or "" for none, name)
        self.heard: list[list[float]] = [[] for _ in range(PROGRAM_SLOTS)]     # each 0.5 s with sound, by its start
        self.paths: dict[str, str] = {}         # program file (lower case) -> its path, for the clip editor's icons
        self.game_exe = ""                      # the game in its own track ("game"), when one is
        self._freed = [0.0] * PROGRAM_SLOTS
        self._last = [""] * PROGRAM_SLOTS
        self._log_lock = threading.Lock()

    def gain_of(self, exe: str) -> float:
        """A program's volume in recordings (Sound on the Capture page), 1.0 as it is, 0 while it's switched off."""
        e = exe.lower()
        for a in self.s["app_volumes"] or []:
            if str(a.get("exe", "")).lower() == e:
                if a.get("on", True) is False:
                    return 0.0
                try:
                    return max(0.0, float(a.get("volume", 100)) / 100.0)      # typed on the Capture page: no top
                except (TypeError, ValueError):
                    return 1.0
        return 1.0

    def _turned(self) -> set[str]:
        """Programs whose sound is made different in recordings: turned up or down, muted, or with filters on."""
        return {str(a.get("exe", "")).lower() for a in self.s["app_volumes"] or []
                if a.get("volume", 100) != 100 or a.get("on", True) is False} | filters.programs(self.s)

    def exe_of(self, key: str) -> str:
        """The program in a track of its own ("game", "slot:i"), "" when none is."""
        if key.startswith("slot:"):
            p = self.slots[int(key[5:])]
            return p[1] if p else ""
        return self.game_exe if key == "game" else ""

    def mixing(self, procs: dict) -> bool:
        """Whether the PC's sound is made of programs' own sound: when a program that's running is turned up or down."""
        turned = self._turned()
        if not turned or time.monotonic() < self._mix_failed_until or not audio.mixing_possible():
            return False
        return any(exe.lower() in turned for _, exe in procs.values())

    def keys(self) -> list[str]:
        out = ["system", "mic"] + [k for k in ("mic2", "card") if _source_on(self.s, k)]
        if self.s["separate_tracks"]:
            if self.s["game_track"]:
                out.append("game")
            if self.s["program_tracks"] and self.capturing:
                out += [f"slot:{i}" for i in range(slot_count(self.s))]
        return out

    def _heard_in_pc_sound(self) -> bool:
        """The microphone is played back (Settings › Sound › Hear my microphone, or the Microphone page's Hear yourself)
        on the output PC sound is recorded from. PC sound leaves Hindsight's own sound out then, or your voice would be
        in it twice."""
        played = (self.s["mic_monitor"] and self.s["mic"]) or (self.s["card_monitor"] and _source_on(self.s, "card")) \
            or audio.heard_here()
        if not (played and self.capturing) or not audio.live_possible() or time.monotonic() < self._notme_failed_until:
            return False
        dev = self.s["system_device"]
        return not dev or any(d.id == dev and d.default for d in audio.devices(True))

    def slot_gain(self, i: int) -> float:
        """A program's track: at its volume in recordings, silent while PC sound isn't recorded or is muted."""
        p = self.slots[i]
        return self.gain_of(p[1]) if p and self.s["system_audio"] and not self.s["system_muted"] else 0.0

    def _assign(self, procs: dict):
        """Each program with sound (or added on the Capture page) gets a place while it runs: the one it had before if
        that's free, else the one free the longest, so one track doesn't hold two programs close together. Not the game
        (it has a track of its own) nor a program switched off for recordings."""
        now = time.perf_counter()
        want: dict[str, int] = {}
        if self.capturing and self.s["separate_tracks"] and self.s["program_tracks"]:
            game = self.game(procs) if self.s["game_track"] else 0
            game_exe = procs.get(game, (0, ""))[1].lower() if game else ""
            off = {str(a.get("exe", "")).lower() for a in self.s["app_volumes"] or [] if a.get("on", True) is False}
            found = dict(audio.sound_programs(procs))
            for a in self.s["app_volumes"] or []:
                if a.get("added"):
                    pid = audio.find_app(str(a.get("exe", "")), procs)
                    if pid:
                        found.setdefault(pid, procs[pid][1])
            for pid, exe in sorted(found.items(), key=lambda x: x[1].lower()):
                k = exe.lower()
                if k != game_exe and k not in off and k not in want:
                    want[k] = pid
        n = slot_count(self.s)
        with self._log_lock:
            for i, p in enumerate(self.slots):
                if p is None:
                    continue
                k = p[1].lower()
                if k in want and i < n:
                    self.slots[i] = (want.pop(k), p[1])         # the same program (perhaps started again)
                else:
                    self.slots[i] = None
                    self._freed[i] = now
                    self.slot_log.append((now, i, "", ""))
            for k, pid in want.items():
                free = [i for i, p in enumerate(self.slots) if p is None and i < n]
                if not free:
                    break
                i = next((j for j in free if self._last[j] == k), min(free, key=lambda j: self._freed[j]))
                exe = procs[pid][1]
                if k not in self.paths:
                    self.paths[k] = audio.exe_path(pid)
                self.slots[i] = (pid, exe)
                self._last[i] = k
                self.slot_log.append((now, i, exe, audio.app_name(exe, self.paths[k])))

    def mark_heard(self, i: int, t: float):
        with self._log_lock:
            h = self.heard[i]
            if not h or t - h[-1] >= 0.5:
                h.append(t)

    def prune(self, before: float):
        """Forgets what was in the programs' tracks before this (the last change before it stays: what was there then)."""
        with self._log_lock:
            for h in self.heard:
                while h and h[0] < before - 1.0:
                    h.pop(0)
            last: dict[int, int] = {}
            for n, (t, i, _, _) in enumerate(self.slot_log):
                if t < before:
                    last[i] = n
            self.slot_log = [e for n, e in enumerate(self.slot_log) if e[0] >= before or last.get(e[1]) == n]

    def programs_in(self, lo: float, hi: float) -> dict[int, tuple[list[str], list[str]]]:
        """The programs heard in each place between lo and hi: {slot: (names, program files)}, in the order heard."""
        with self._log_lock:
            log = list(self.slot_log)
            heard = [list(h) for h in self.heard]
        out = {}
        for i in range(PROGRAM_SLOTS):
            spans, cur = [], None
            for t, j, exe, name in log:
                if j != i:
                    continue
                if cur:
                    spans.append((cur[0], t, cur[1], cur[2]))
                cur = (t, exe, name) if exe else None
            if cur:
                spans.append((cur[0], float("inf"), cur[1], cur[2]))
            names, exes = [], []
            for a, b, exe, name in spans:
                a, b = max(a, lo), min(b, hi)
                if a < b and exe not in exes and any(h + 0.5 >= a and h <= b for h in heard[i]):
                    names.append(name)
                    exes.append(exe)
            if names:
                out[i] = (names, exes)
        return out

    def _want(self, key: str, procs: dict) -> tuple | None:
        if key == "system":
            if not self.s["system_audio"]:
                return None
            if self.mixing(procs):
                return ("mix", self.s["system_device"])
            if self._heard_in_pc_sound():
                return ("notme", self.s["system_device"])
            return ("system", self.s["system_device"], True)
        if key == "mic":
            return ("mic", self.s["mic_device"], False) if self.s["mic"] else None
        if key == "mic2":
            return ("mic", self.s["mic2_device"], False) if _source_on(self.s, "mic2") else None
        if key == "card":
            return ("mic", self.s["card_audio"], False) if _source_on(self.s, "card") else None
        if key.startswith("slot:"):
            p = self.slots[int(key[5:])]
            return ("app", p[0]) if p else None
        pid = self.game(procs) if key == "game" else 0
        if key == "game":
            self.game_exe = procs.get(pid, (0, ""))[1] if pid else ""
        return ("app", pid) if pid else None

    def ensure(self, need: bool):
        """Opens what is switched on and needed, closes the rest; reopens a device that went away (every 2 s), and
        follows programs that start, stop or start again."""
        learned = self._lag_learned
        if learned is not None and abs(learned * 1000 - float(self.s["app_sound_lag_ms"] or 0)) >= 1.0:
            self.s.set("app_sound_lag_ms", round(learned * 1000, 1))
        with self._lock:
            keys = self.keys() if need else []
            procs = audio.processes() if any(k == "game" or k.startswith("slot:") for k in keys) or (
                "system" in keys and self._turned()) else {}
            if any(k.startswith("slot:") for k in keys) or any(self.slots):
                self._assign(procs)
            for key in list(dict.fromkeys(list(self.caps) + keys)):
                want = self._want(key, procs) if key in keys else None
                cap = self.caps.get(key)
                lost = cap is not None and cap.status()["lost"]
                if cap is not None and (want != self._opened_for.get(key) or lost):
                    cap.close()
                    self.caps[key] = cap = None
                if cap is None and want is not None and time.monotonic() >= self._retry_at.get(key, 0):
                    try:
                        if want[0] == "app":
                            self.caps[key] = audio.Capture(pid=want[1])
                        elif want[0] == "mix":
                            dev = next((d for d in audio.devices(True) if d.id == want[1] or (not want[1] and d.default)),
                                       None)
                            try:
                                self.caps[key] = audio.AppMix(dev.mix_rate if dev else 48000, dev.mix_channels if dev else 2,
                                                              self.gain_of, want[1], self._fx_of)
                            except audio.CaptureError:
                                self._mix_failed_until = time.monotonic() + 60
                                want = ("system", want[1], True)
                                self.caps[key] = audio.Capture(want[1], loopback=True, mode=audio.SHARED)
                        elif want[0] == "notme":
                            # everything the PC plays but Hindsight, in the device's own format (so it stands in for
                            # the device's sound as capture runs)
                            dev = next((d for d in audio.devices(True) if d.id == want[1] or (not want[1] and d.default)),
                                       None)
                            try:
                                self.caps[key] = audio.Capture(pid=os.getpid(), exclude=True,
                                                               fmt=(dev.mix_rate if dev else 48000,
                                                                    dev.mix_channels if dev else 2))
                            except audio.CaptureError:
                                self._notme_failed_until = time.monotonic() + 60
                                want = ("system", want[1], True)
                                self.caps[key] = audio.Capture(want[1], loopback=True, mode=audio.SHARED)
                        else:
                            self.caps[key] = audio.Capture(want[1], loopback=want[2], mode=audio.SHARED)
                        self._opened_for[key] = want
                        self.errors.pop(key, None)
                    except audio.CaptureError as e:
                        self.errors[key] = str(e)
                        self._retry_at[key] = time.monotonic() + 2.0
                    except OSError as e:
                        self.errors[key] = tr("The sound helper is missing ({e}).", e=e)
                        self._retry_at[key] = time.monotonic() + 30.0
                if key not in keys and self.caps.get(key) is None:
                    self.caps.pop(key, None)

    def _fx_of(self, exe: str) -> str:
        return filters.spec_of(self.s, filters.app_source(exe))

    def get(self, key: str) -> audio.Capture | None:
        return self.caps.get(key)

    def kind(self, key: str) -> str | None:
        """What a source is captured as now: "system" (the device's loopback), "mic", "app" (a program's own sound),
        "mix" (programs mixed here), "notme" (all but Hindsight); None while it isn't."""
        if self.caps.get(key) is None:
            return None
        return (self._opened_for.get(key) or (None,))[0]

    # ---- a program's own sound in time with the PC's
    def lag(self, key: str) -> float:
        """How much later than it was heard process loopback's stamps put a program's sound, against the PC's sound
        from the device: Windows stamps the device's sound as it's played and a program's own as it's handed over,
        about one of its 10 ms periods later (measured 10–12 ms; a program's track was that late in every clip).
        Measured for each program while both are captured (_measure), else as measured for any, or last time."""
        v = self._lag_by.get(key)
        return self._lag_all if v is None else v

    def programs_apart(self) -> bool:
        """A program's own sound is captured now (the game's or a program's track)."""
        return any(cap is not None and (self._opened_for.get(k) or ("",))[0] == "app" for k, cap in list(self.caps.items()))

    def tap(self, key: str, when: float, data: bytes, cap):
        """A block of sound as captured (when: where its stamps put it), kept a few seconds for measuring lag()."""
        if not (cap.is_float and cap.bits == 32 and cap.rate == 48000):
            return
        with self._tap_lock:
            q = self._taps.setdefault(key, collections.deque())
            q.append((when, data, cap.channels, self._opened_for.get(key)))
            while q and q[0][0] < when - 3.0:
                q.popleft()
            if self._aligner is None:
                self._aligner = threading.Thread(target=self._aligning, daemon=True, name="align")
                self._aligner.start()

    def _aligning(self):
        import numpy as np          # (only while recording with programs' tracks: not at start)
        idle = 0
        while idle < 5:
            time.sleep(2.0)
            try:
                self._measure(np)
            except Exception:       # noqa: BLE001 - a measurement missed; the last one stands
                pass
            now = time.perf_counter()
            with self._tap_lock:
                for k in [k for k, q in self._taps.items() if not q or now - q[-1][0] > 5.0]:
                    del self._taps[k]
                idle = 0 if self._taps else idle + 1
                if idle >= 5:
                    self._aligner = None

    def _measure(self, np):
        """Each program's sound found in the PC's (the last 2 s of both, compared at every offset up to 80 ms): kept
        when it's clearly there. Measured at 24 kHz (to 0.04 ms, far finer than needed), every 2 s until a program has
        its 7 measurements, then every 10 s: the lag stays put while a capture is open."""
        half = 24000
        with self._tap_lock:
            taps = {k: list(q) for k, q in self._taps.items()}
        ref = [b for b in taps.get("system", ()) if b[3] and b[3][0] == "system"]
        if len(ref) < 50:
            return
        start = ref[-1][0] - 2.02

        def lay(blocks):
            """The 2 s from start as one line at 24 kHz (both sides together, each pair of frames averaged)."""
            out = np.zeros(2 * half)
            for when, data, ch, _ in blocks:
                x = np.frombuffer(data, dtype=np.float32)
                x = x[: len(x) // (2 * ch) * 2 * ch].reshape(-1, 2 * ch).mean(axis=1)
                i = int(round((when - start) * half))
                a, b = max(0, i), min(len(out), i + len(x))
                if b > a:
                    out[a:b] = x[a - i:b - i]
            return out

        # offsets up to r either way: no wrap-around in a circular correlation as long as size ≥ length + r
        r, size = int(0.08 * half), 1 << 16
        now, ref_f = time.perf_counter(), None
        for key, blocks in taps.items():
            cur = self._opened_for.get(key)
            if key == "system" or not cur or cur[0] != "app":
                continue
            was = self._lag_est.get(key)
            if was is not None and was[0] == cur and len(was[1]) == was[1].maxlen and now - was[2] < 10.0:
                continue
            blocks = [b for b in blocks if b[3] == cur]
            if len(blocks) < 50:
                continue
            b = lay(blocks)
            if float(np.sqrt(np.mean(b * b))) < 0.003:          # quiet (under -50 dB): nothing to go by
                continue
            if ref_f is None:
                ref_f = np.fft.rfft(lay(ref), size)
            xc = np.fft.irfft(ref_f * np.conj(np.fft.rfft(b, size)), size)
            near = np.concatenate([xc[:r + 1], xc[size - r:]])  # offsets 0…r, then −r…−1
            i = int(np.argmax(near))
            k = i if i <= r else i - (2 * r + 1)
            peak = float(near[i])
            sharp = peak / (float(np.median(np.abs(near))) + 1e-12)
            gain = peak / (float(np.dot(b, b)) + 1e-12)
            if sharp < 8 or not 0.2 < gain < 5:                 # not clearly the same sound
                continue
            if was is None or was[0] != cur:
                was = (cur, collections.deque(maxlen=7), now)
            was = self._lag_est[key] = (cur, was[1], now)
            was[1].append(-k / half)            # the program's sound at n is PC sound's at n + k: late by −k
        live = {k: v for k, v in self._lag_est.items() if v[1] and self._opened_for.get(k) == v[0]}
        self._lag_by = {k: float(np.median(list(d))) for k, (_, d, _) in live.items()}
        every = [x for _, d, _ in self._lag_est.values() for x in d]
        if every:
            self._lag_all = self._lag_learned = float(np.median(every))

    def levels(self) -> dict:
        out = {}
        for key, cap in list(self.caps.items()):
            if cap is not None:
                try:
                    out[key] = cap.meter()
                except Exception:
                    pass
        return out

    def close(self):
        with self._lock:
            for key, cap in list(self.caps.items()):
                if cap is not None:
                    cap.close()
            self.caps.clear()


class Feed:
    """One sound track of a recording: its capture read and written into FFmpeg's pipe, every block where its recording
    time says it belongs. The work is the native sound pump's (native/egcore, sound/pump.rs: a thread of its own for
    each track, reading, putting in place, filtering and writing with no Python between blocks); this says what it
    should do (Feeds, a few times a second), and the microphone's gate the moment it changes. Its comments say why
    each step is as it is."""

    def __init__(self, hub: AudioHub, key: str, pipe: Pipe, t0: float, fmt: tuple, settings, gate=None):
        self.hub, self.key, self.pipe, self.t0, self.s = hub, key, pipe, t0, settings
        # the microphone: (0 heard, 1 not, 2 heard until a moment on the performance counter), from the mute key and
        # push to talk
        self.gate = gate
        self.rate, self.channels, self.bits, self.is_float, self.align = fmt
        self.stop_flag = False
        self.slot = int(key[5:]) if key.startswith("slot:") else None
        self.faulted = False
        # tell() and stop() one at a time: a tell() under way when it stops would open the playback again after
        # stop() closed it (and nothing would close it then)
        self._lock = threading.Lock()
        self.n = 0                                  # the native feed
        self._sent = None                           # what it was last told
        self._heard_n = 0
        self._stats = (ctypes.c_int64 * 8)()
        self._heard = ctypes.c_double(0.0)
        self._tap = None                            # a buffer for its blocks kept for measuring lag
        self._mon: audio.Monitor | None = None      # the microphone played back (Settings › Sound)
        self._mon_retry = 0.0
        self.fx: audio.Fx | None = None             # its filters (egrec/filters.py), while it has any
        self.fx_source: str | None = None           # whose filters: its own, or the program's in its track
        self._fx_every = None                       # the settings' filters they were made from (a change: a new one)

    # what it has done, for feeds.log
    def _stat(self, i: int) -> int:
        lib = egcore.lib()
        if self.n and lib is not None:
            lib.egs_feed_stats(self.n, self._stats, ctypes.byref(self._heard))
        return self._stats[i]

    pos = property(lambda self: self._stat(0))          # frames written
    padded = property(lambda self: self._stat(1))       # frames of silence put in
    dropped = property(lambda self: self._stat(2))
    gaps = property(lambda self: self._stat(3))         # how often silence was put in / sound was dropped
    cuts = property(lambda self: self._stat(4))

    def start(self):
        """Hands the pipe to its native feed, which waits for FFmpeg to open it."""
        lib = egcore.lib()
        h = self.pipe.take()
        if lib is None or h is None:
            self.pipe.give_back(h)
            return
        self.n = lib.egs_feed_new(h, self.t0, self.rate, self.channels, self.bits, 1 if self.is_float else 0, self.align)
        if not self.n:
            self.pipe.give_back(h)              # FFmpeg sees this track end: the recording goes on without it
            self.pipe.close()
            return
        self.tell()
        Feeds.add(self)

    def stop(self):
        Feeds.remove(self)
        with self._lock:
            self.stop_flag = True
            lib = egcore.lib()
            if self.n and lib is not None:
                lib.egs_feed_stop(self.n)
            self.pipe.unblock()
            self.pipe.close()                   # (only if it was never handed over)
            # the playback and filters are closed under the native feed: the library refuses a handle once it's
            # closed, and waits for a call on it under way first
            if self._mon is not None:
                self._mon.close()
                self._mon = None
            if self.fx is not None:
                self.fx.close()

    def __del__(self):
        lib = egcore.lib()
        if self.n and lib is not None:
            try:
                lib.egs_feed_free(self.n)
            except Exception:                   # noqa: BLE001 - at exit
                pass

    def _gain(self) -> float:
        """Its volume, the microphone's gate left out (that's push_gate's)."""
        if self.slot is not None:
            return self.hub.slot_gain(self.slot)
        if self.key in ("mic2", "card"):
            if not _source_on(self.s, self.key) or self.s[f"{self.key}_muted"]:
                return 0.0
            return self.s[f"{self.key}_volume"] / 100.0
        if self.key not in ("system", "mic"):          # the game's own track: as it is, silent while PC sound is muted
            return 0.0 if self.s["system_muted"] else 1.0
        if self.key == "system":
            return 0.0 if not self.s["system_audio"] or self.s["system_muted"] else self.s["system_volume"] / 100.0
        if not self.s["mic"]:
            return 0.0
        return self.s["mic_volume"] / 100.0

    def _gate(self) -> tuple[int, float]:
        return self.gate() if self.gate is not None else (0, 0.0)

    def push_gate(self):
        """The microphone's gate, now: the mute key and push to talk act at once, not at the next tell()."""
        lib = egcore.lib()
        if self.n and lib is not None and self.gate is not None:
            mode, until = self.gate()
            lib.egs_feed_gate(self.n, mode, until)

    def _filters(self) -> audio.Fx | None:
        """Its filters, as the settings have them now (changed while it runs: nothing restarts), or None."""
        every = self.s["sound_filters"]
        if self.key in filters.SOURCES:
            src = self.key
        else:
            exe = self.hub.exe_of(self.key)
            src = filters.app_source(exe) if exe else None
        if every is not self._fx_every or src != self.fx_source:
            self._fx_every, self.fx_source = every, src
            spec = filters.spec_of(self.s, src)
            if spec and self.fx is None and audio.filters_possible():
                self.fx = audio.Fx(self.rate)
            if self.fx is not None:
                self.fx.set(spec)
        return self.fx if self.fx is not None and self.fx.spec else None

    def _channel(self, cap) -> int:
        """Microphone: 1 = use the left side for both, 2 = the right; 3 ("auto"): the feed looks for a side that stays
        silent."""
        if self.key != "mic" or cap is None or cap.channels < 2:
            return 0
        return {"left": 1, "right": 2, "both": 0}.get(self.s["mic_channel"], 3)

    def _shift(self) -> float:
        """Settings › Sound › Timing: this source moved in time, in seconds (+ later). The game's and programs' tracks
        go with PC sound."""
        try:
            ms = int(self.s[{"mic": "sync_mic_ms", "mic2": "sync_mic2_ms", "card": "sync_card_ms"}.get(self.key,
                                                                                                    "sync_system_ms")])
        except (TypeError, ValueError):
            return 0.0
        return max(-1000, min(1000, ms)) / 1000.0

    def _monitor(self, cap) -> int:
        """Settings › Sound › Hear my microphone: the microphone as it goes in (volume, side, on or off), on Windows'
        default output a moment later. The capture card's sound the same way (Settings › Capture card). The output's
        handle for the native feed to write to, 0 for none."""
        if self.key not in ("mic", "card") or cap is None:
            return 0
        card = self.key == "card"
        want = bool(self.s["card_monitor"] if card else self.s["mic_monitor"])
        m = self._mon
        if m is not None and (not want or m.rate != cap.rate or m.ended()):
            if m.ended():
                self._mon_retry = time.monotonic() + 2.0
            m.close()
            self._mon = m = None
        if want and m is None and time.monotonic() >= self._mon_retry:
            try:
                self._mon = m = audio.Monitor(cap.rate)
            except (audio.CaptureError, OSError):
                self._mon_retry = time.monotonic() + 5.0
        if m is None:
            return 0
        try:
            m.volume(1.0 if card else max(0, min(100, int(self.s["mic_monitor_volume"]))) / 100.0)
        except (TypeError, ValueError):
            pass
        return m.handle

    def tell(self):
        """What the native feed should do now (a few times a second), and what it found: blocks kept for measuring
        programs' lag go to the hub, and when a program's track had sound."""
        with self._lock:
            if not self.stop_flag:
                self._tell()

    def _tell(self):
        lib = egcore.lib()
        if not self.n or lib is None:
            return
        cap = self.hub.get(self.key)
        fits = cap is not None and (cap.rate, cap.channels, cap.bits, cap.is_float) == (self.rate, self.channels,
                                                                                         self.bits, self.is_float)
        mix = fits and isinstance(cap, audio.AppMix)
        if mix:
            cap.refresh()                       # the programs' volumes and filters as they're set now
        source = (cap.native if mix else cap.handle) if fits else 0
        fx = self._filters()
        kind = self.hub.kind(self.key) if fits else None
        tap = bool(fits and (kind == "app" or (kind == "system" and self.hub.programs_apart()))
                   and cap.is_float and cap.bits == 32 and cap.rate == 48000)
        mode, until = self._gate()
        ints = (source or 0, int(mix), int(fits), int(kind in GAPPY), int(tap), mode, self._channel(cap) if fits else 0,
                fx.h if fx is not None and fx.h else 0, fx.late if fx is not None else 0,
                self._monitor(cap if fits else None), int(self.slot is not None))
        reals = (self.hub.lag(self.key) if kind in APP_TIMED else 0.0, self._shift(), self._gain(), until,
                 # between reads while sound comes: two of Windows' 10 ms packets at a time; the microphone and the
                 # capture card every packet (push to talk cuts as close as it can; hearing yourself comes back no
                 # later than it must)
                 0.01 if self.key in ("mic", "mic2", "card") else 0.02)
        if (ints, reals) != self._sent:
            self._sent = (ints, reals)
            lib.egs_feed_set(self.n, (ctypes.c_int64 * 11)(*ints), (ctypes.c_double * 5)(*reals))
        while True:                             # blocks kept for measuring lag (AudioHub.tap)
            if self._tap is None:
                self._tap = ctypes.create_string_buffer(1 << 16)
            when, src = ctypes.c_double(0.0), ctypes.c_size_t(0)
            got = lib.egs_feed_tap(self.n, self._tap, len(self._tap), ctypes.byref(when), ctypes.byref(src))
            if got < 0:
                self._tap = ctypes.create_string_buffer(-got)
                continue
            if not got:
                break
            if cap is not None and src.value == source:     # (not one from a capture since closed)
                self.hub.tap(self.key, when.value, ctypes.string_at(self._tap, got), cap)
        if self.slot is not None:
            lib.egs_feed_stats(self.n, self._stats, ctypes.byref(self._heard))
            if self._stats[6] != self._heard_n:
                self._heard_n = self._stats[6]
                self.hub.mark_heard(self.slot, self._heard.value)


class Feeds:
    """One thread for every recording's feeds: tells each what to do, 10 times a second, while there are any (the
    microphone's gate goes at once: Feed.push_gate)."""
    _feeds: list[Feed] = []
    _lock = threading.Lock()
    _thread: threading.Thread | None = None
    EVERY = 0.1

    @classmethod
    def add(cls, f: Feed):
        with cls._lock:
            cls._feeds.append(f)
            if cls._thread is None or not cls._thread.is_alive():
                cls._thread = threading.Thread(target=cls._run, daemon=True, name="feeds")
                cls._thread.start()

    @classmethod
    def remove(cls, f: Feed):
        with cls._lock:
            if f in cls._feeds:
                cls._feeds.remove(f)

    @classmethod
    def _run(cls):
        while True:
            time.sleep(cls.EVERY)
            with cls._lock:
                feeds = list(cls._feeds)
                if not feeds:
                    cls._thread = None
                    return
            for f in feeds:
                try:
                    f.tell()
                except Exception as e:          # noqa: BLE001 - one feed's trouble isn't the others'
                    if not f.faulted:           # (written once: it would come again 10 times a second)
                        f.faulted = True
                        crashlog.fault(type(e), e, e.__traceback__, f" in the sound feed {f.key}")


# ---------------------------------------------------------------- one run of FFmpeg

@dataclass
class Segment:
    name: str
    start: float
    end: float
    size: int = 0
    folder: Path | None = None              # its session's folder
    t0: float = 0.0                         # its session's start (time.perf_counter()): t0 + start is when it was made


@dataclass
class Session:
    folder: Path
    t0_qpc: float
    t0_wall_us: int
    proc: subprocess.Popen | None = None
    feeds: list = field(default_factory=list)
    segments: list = field(default_factory=list)
    list_pos: int = 0
    markers: list = field(default_factory=list)
    stderr: collections.deque = field(default_factory=lambda: collections.deque(maxlen=60))
    feeds_log: object = None                # _Log of how the sound feeds keep time (made at the first line)
    source_name: str = ""
    encoder: str = ""
    size: tuple[int, int] = (0, 0)
    covers: list = field(default_factory=list)       # covers.Area: its graphs cover chosen windows
    tracks: list = field(default_factory=list)
    started: float = 0.0
    ticks: int = 0
    game_window: int = 0                    # leave out overlays: the game's window that is captured instead of the screen
    selector: str = ""                      # every screen at once: "follow" / "pip" while the picture follows a screen
    sel_inputs: int = 0
    sel_map: str = ""                       # what the screen selector shows now
    screens: list = field(default_factory=list)
    cam: str = ""                           # the camera in a corner, "" for none
    timer: bool = False                     # egtimer.dll loaded into this FFmpeg (see _start_session)
    fps: int = 60                           # the most frames a second (for the room a clip's index needs)
    form: tuple = ()                        # the kind of pieces it makes: only pieces of one kind can be joined
    sound: dict = field(default_factory=dict)   # "system" / "mic": (the pipe's format, FFmpeg's name for it) of its tracks
    slot_base: int = -1                     # the first of the programs' tracks (they come last), -1 for none
    piece: float = SEGMENT                  # seconds in a piece (longer when key pictures are further apart)
    frames: int = 0                         # frames written (FFmpeg's progress), and when it said so
    frames_at: float = 0.0
    behind: list = field(default_factory=list)   # (when, frames short of the screen's rate) for the last 15 s
    late: float = 0.0                       # the most the encoder was behind, in seconds
    late_said: bool = False
    server: object = None                   # its pieces kept in memory (mempieces.PieceServer), or None
    person: object = None                   # the camera's person model (personkey.PersonKey), or None
    backlog: str = ""                       # list lines whose piece isn't in memory yet
    found: dict | None = None               # recovered after a crash: the programs heard in each program's track
    slept_at: float | None = None           # the PC slept then (session time): what FFmpeg made after it is left out
    steady: bool = False                    # its picture always comes (Desktop Duplication, a constant frame rate)
    moved_at: float = 0.0                   # when the frames written last went up
    stalled: bool = False                   # stopped by Hindsight: it had stopped working without ending

    def now(self) -> float:
        return time.perf_counter() - self.t0_qpc


class Engine(QObject):
    stateChanged = Signal()
    notice = Signal(str, str, str)          # text, kind (good, info, warn, bad), path or ""
    saved = Signal(str, str)                # path, kind (clip, recording, screenshot)
    _done = Signal(object)                  # a worker thread's result, handled on the GUI thread

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.hub = AudioHub(settings, self._game_pid)
        self._game = 0                          # the program being played, for its own sound track
        self._game_fg = 0                       # the window in front when that was decided
        self._game_checked = (0, 0.0)            # the last window in front looked at, and when
        self._window_hwnd = 0                   # the window being captured (window capture, or the game's)
        self._game_window = 0                   # leave out overlays: the game's window on the captured screen
        self._cover_progs: list = []             # the programs the capture being made covers (Hide windows)
        self._covers_sess = None                 # the capture whose covers are being moved
        self.session: Session | None = None
        self.replay_active = False
        self.replay_starting = False
        self.recording = False
        self.rec_sound_only = False             # the recording is kept as a sound file
        self.rec_part = 1                       # a long recording kept in parts (Settings › Recording in parts)
        self._playing = 0                       # Only while you play: the game's process, while it runs
        self._playing_exe = ""
        self._play_replay = False               # instant replay / the recording was started for the game
        self._play_rec = False
        self._play_gone = 0.0                   # when the game closed
        self.record_started = 0.0
        self._rec_from = 0.0
        self.inputs = None                      # the controller's command history (padlog.Log), when it's on
        self.stopping = False
        self.busy_text = ""
        self._monitor = False
        self._pending_clips: list[dict] = []
        self._pinned: collections.Counter = collections.Counter()   # pieces (their paths) a join still needs
        self.mem: dict[str, bytes] = {}         # instant replay in memory: a piece's path -> its bytes
        self._mem_lock = threading.Lock()
        self._blobs: dict[str, dict] = {}       # a join's pieces from memory, by the file it makes
        self.mem_trimmed = False                # memory was full: the replay holds less than its length
        self._earlier: list[Session] = []       # captures that ended while instant replay went on: their pieces still count
        self._ending: Session | None = None     # the capture closing for a restart, before it joins _earlier
        self._carry_sound: dict | None = None   # the sound tracks the replay has, for the capture that follows (see _keep)
        self._jobs: queue.Queue = queue.Queue()     # clips and recordings to join, one at a time (see _join)
        self._joiner: threading.Thread | None = None
        self._joins_left = 0                    # joins asked for and not told about yet (the GUI thread's count)
        self._folder_jobs: dict[Path, int] = {}  # joins still to come, by session folder (it stays until they're done)
        self._claimed: set[Path] = set()        # names of files waiting to be joined: two saves in a second differ
        self._rec_waiting: list[dict] = []      # recordings stopped while instant replay goes on, waiting for their last piece
        self._marks: dict[str, Path] = {}       # a recording being saved -> its note (_rec_note), which goes once it's saved
        self._rec_mark: Path | None = None
        self._rec_wall = 0.0
        self._restart_tries = 0
        # Windows took the screen away (the secure desktop, sleep): capture waits for it, then starts again by itself
        self._screen_wait: dict | None = None   # {"replay": instant replay was on, "rec": the recording to go on, "ready"}
        self._screen_timer = QTimer(self, interval=500, timeout=self._screen_check)
        self._screen_lost: list[float] = []     # when the screen grab lost the screen while it was there (limited)
        self._tick_at: tuple | None = None      # the last tick's (perf_counter, asleep_so_far()): sleep is noticed
        self._apply_later = False
        self.paused = False
        self._pauses: list[list] = []           # a recording's pauses: [from, to or None], in the session's time
        self._cam_failed = ""                   # a camera that didn't give pictures: left out until the setting changes
        self._no_timer = False                  # egtimer.dll stopped FFmpeg from starting once: left out from then on
        self._told: set[str] = set()            # things said once a run
        self._in_use = -1                       # every screen at once: the screen being used
        self._ptt_until = 0.0                   # push to talk: the microphone is open until then
        self._ptt = QTimer(self, interval=20, timeout=self._poll_ptt)
        self.ready = False
        self.encoder, self.codec = encoders.ENCODERS[-1], "h264"
        self._poll = QTimer(self, interval=250, timeout=self._tick)
        self._audio_timer = QTimer(self, interval=2000, timeout=lambda: self.hub.ensure(self._audio_needed()))
        # a program that starts its sound gets its track at once: Windows says so (audio.watch_sessions) and this looks
        # four times a second whether it did, while capture runs; the look round every 2 s stays for the rest
        self._sessions_timer = QTimer(self, interval=250, timeout=self._sessions_check)
        self._play_timer = QTimer(self, interval=2000, timeout=self._play_check)
        self._profile: dict | None = None       # the running game's own settings (Settings › Instant replay)
        self._profiles_timer = QTimer(self, interval=3000, timeout=self._profile_check)
        self._loud: dict[str, loud.Detector] = {}     # clips from loud moments: a listener for each sound
        # recording on a timer: it starts by itself at a time, and/or stops by itself
        self.timer_start_at = 0.0               # time.time() a recording starts at (0: none)
        self.timer_length = 0.0                 # then it records this long (0: until stopped)
        self.timer_stop_at = 0.0                # time.monotonic() the recording stops at (0: none)
        self._rec_timer = QTimer(self, interval=500, timeout=self._rec_timer_check)
        self._loud_timer = QTimer(self, interval=100, timeout=self._loud_tick)
        self._watching = False
        self._sessions_seen = 0
        self._watch_since = 0.0
        self._done.connect(lambda fn: fn())
        settings.changed.connect(self._setting_changed)
        self._loud_update()
        threading.Thread(target=self._probe, daemon=True).start()
        self._clean_old_buffers()

    # ---------------------------------------------------------------- start-up
    def _probe(self):
        encoders.probe()
        self._done.emit(self._probed)

    def _probed(self):
        self.ready = True
        self._shown_format()
        self._profile_check(quiet=True)             # a game with settings of its own running already: those first
        self.stateChanged.emit()
        if self.s["play_mode"] != "off":
            self._play_timer.start()                # instant replay or recording follows the games
        elif self.s["replay_on_start"] and not self.replay_active:
            self.start_replay()

    def buffer_root(self) -> Path:
        """Where instant replay keeps its pieces: a folder of Hindsight's own, in the place chosen in Settings (the usual
        one: %LOCALAPPDATA%\\Hindsight\\buffer)."""
        chosen = (self.s["buffer_folder"] or "").strip()
        return Path(chosen) / BUFFER_NAME if chosen else paths.cache_dir() / "buffer"

    def _clean_old_buffers(self):
        children.stop_orphans()                 # FFmpeg of a run that crashed would still hold its buffer
        for root in dict.fromkeys([paths.cache_dir() / "buffer", self.buffer_root()]):
            try:
                self.recover_recordings(root)
            except Exception:                   # noqa: BLE001 (never in the way of starting)
                crashlog.fault(*sys.exc_info(), where=" recovering a recording")
            clean_buffer(root)

    def encoder_summary(self) -> str:
        if not self.ready:
            return tr("Checking the graphics card…")
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        return encoders.summary(enc, encoders.for_quality(enc, codec, self._opt("quality"))[0])   # Lossless: AV1 is H.264

    # ---------------------------------------------------------------- meters
    def _game_pid(self, procs: dict) -> int:
        """The program being played, for the game's own sound track: in window capture the captured window's program;
        otherwise one added as a game (Settings › Instant replay), or the program in front when it fills its screen,
        not Hindsight, Windows' own parts, or a program that's never a game (talking, music, browsers, players). It
        stays the game while other things are in front. (Once a program in front playing sound counted too: Discord
        in a call became "the game", its voices went in the Game track and it got no track of its own.)"""
        if self._window_hwnd and (self.s["source"] == "window" or self._game_window):
            pid = _pid_of(self._window_hwnd)
            self._game = audio.root(pid, procs) if pid in procs else 0
            return self._game
        skip = NOT_GAMES | audio.SHELL | _exes(self.s["games_skip"])
        if self._game and procs.get(self._game, (0, ""))[1].lower() in skip:
            self._game = 0                                      # (left out since it became the game)
            self._game_fg = 0
        added = _exes(self.s["games_add"]) - _exes(self.s["games_skip"])
        if added and not self._game:
            for pid, (_, exe) in procs.items():
                if exe.lower() in added and pid != os.getpid():
                    self._game = audio.root(pid, procs)
                    break
        fg = sources.foreground_hwnd()
        checked_fg, checked_at = self._game_checked
        if fg and fg != self._game_fg and (fg != checked_fg or time.monotonic() - checked_at > 10):
            self._game_checked = (fg, time.monotonic())       # a window that isn't the game: looked at again in 10 s
            pid = _pid_of(fg)
            exe = procs.get(pid, (0, ""))[1].lower()
            if pid and pid != os.getpid() and exe and exe not in skip:
                r = audio.root(pid, procs)
                if r != self._game and (sources.fills_screen(fg) or exe in added):
                    self._game = r
                    self._game_fg = fg
        if self._game and self._game not in procs:
            self._game = 0                                      # it closed
            self._game_fg = 0
        return self._game

    def _audio_needed(self) -> bool:
        return self._monitor or self.session is not None

    # ---------------------------------------------------------------- only while you play
    def _find_game(self, procs: dict) -> tuple[int, str]:
        """A game that runs: the program in front when it fills its screen, or one added as a game (Settings › Instant
        replay), not Hindsight, Windows' own parts, browsers and players, or the programs left out. (pid, program file)."""
        skip = NOT_GAMES | audio.SHELL | _exes(self.s["games_skip"])
        added = _exes(self.s["games_add"]) - _exes(self.s["games_skip"])
        if added:
            for pid, (_, exe) in procs.items():
                if exe.lower() in added and pid != os.getpid():
                    return pid, exe
        fg = sources.foreground_hwnd()
        if fg and sources.fills_screen(fg):
            pid = _pid_of(fg)
            exe = procs.get(pid, (0, ""))[1]
            if pid and pid != os.getpid() and exe and exe.lower() not in skip:
                return pid, exe
        return 0, ""

    def _play_check(self):
        """Every 2 s while Only while you play is on: instant replay or a recording starts when a game does and stops
        when it closes (instant replay a minute after, so a clip can still be saved)."""
        mode = self.s["play_mode"]
        if mode == "off":
            self._play_timer.stop()
            self._playing = 0
            return
        procs = audio.processes()
        if self._playing and self._playing not in procs:
            name = audio.app_name(self._playing_exe, "")
            self._playing, self._play_gone = 0, time.monotonic()
            if self._play_rec and self.recording:
                self._play_rec = False
                self.notice.emit(tr("{name} closed, so the recording stops.", name=name), "info", "")
                self.stop_recording()
        if not self._playing:
            pid, exe = self._find_game(procs)
            if pid:
                self._playing, self._playing_exe = pid, exe
                name = audio.app_name(exe, audio.exe_path(pid))
                if mode == "replay" and not (self.replay_active or self.replay_starting):
                    self._play_replay = True
                    self.notice.emit(tr("{name} is running: instant replay is on.", name=name), "info", "")
                    self.start_replay()
                elif mode == "record" and not self.recording and not self.stopping:
                    self._play_rec = True
                    self.notice.emit(tr("{name} is running: recording.", name=name), "info", "")
                    self.start_recording()
        if not self._playing and self._play_replay and self.replay_active and not self.recording and \
                time.monotonic() - self._play_gone > 60:
            self._play_replay = False
            self.stop_replay()

    def playing(self) -> str:
        """The game Only while you play follows, by name ("" for none)."""
        return audio.app_name(self._playing_exe, "") if self._playing else ""

    def _sessions_check(self):
        want = self.hub.capturing and bool(self.s["separate_tracks"]) and bool(self.s["program_tracks"])
        now = time.monotonic()
        if want != self._watching:
            self._watching = want and audio.watch_sessions(True)
            if not want:
                audio.watch_sessions(False)
                self._sessions_timer.stop()
            self._watch_since = now
            self._sessions_seen = audio.sessions_seen()
            return
        if not want:
            return
        n = audio.sessions_seen()
        if n != self._sessions_seen:
            self._sessions_seen = n
            self.hub.ensure(self._audio_needed())
        elif now - self._watch_since > 60:
            audio.watch_sessions(True)              # again, to take in outputs plugged in since
            self._watch_since = now

    def sound_changed(self):
        """Something about what's played back changed (Hear yourself): the sources follow at once, not in 2 s."""
        self.hub.ensure(self._audio_needed())

    def monitor(self, on: bool):
        """Meters are on screen: open the sound even when nothing records."""
        self._monitor = on
        self.hub.ensure(self._audio_needed())
        if self._audio_needed():
            self._audio_timer.start()
        else:
            self._audio_timer.stop()

    def levels(self) -> dict:
        return self.hub.levels()

    def filter_levels(self, source: str, reader: int = 0):
        """How loud a source comes out of its filters now (audio.FxLevel), or None: none on, or capture isn't running
        (they run as the sound is recorded). reader 0: the Capture page, 1: the Filters window."""
        if source.startswith("app:"):
            mix = self.hub.get("system")
            if isinstance(mix, audio.AppMix):           # the program in PC sound
                got = mix.fx_levels(source[4:], reader)
                if got is not None:
                    return got
        sess = self.session
        for f in list(sess.feeds) if sess is not None else []:
            if f.fx_source == source and f.fx is not None and f.fx.spec:
                return f.fx.levels(reader)
        return None

    # ---------------------------------------------------------------- frame rate
    # ---------------------------------------------------------------- settings for each game
    PROFILE_KEYS = ("fps", "quality", "resolution")
    _profile: dict | None = None
    _person_failed = False                      # the person model stopped: the camera as it is meanwhile
    _person_new = None                          # its helper, started for a capture about to start

    def _drop_person(self):
        if self._person_new is not None:
            self._person_new.stop()
            self._person_new = None

    def _shown_format(self):
        """The encoder and format as the next capture would use them (Lossless records AV1 as H.264)."""
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        self.encoder, self.codec = enc, encoders.for_quality(enc, codec, self._opt("quality"))[0]

    def _sw_format(self, usual: str = "nv12") -> str:
        """The pixel format of frames made on the processor: 4:4:4 for Lossless (every pixel's colour kept), else the
        usual 4:2:0."""
        return "yuv444p" if getattr(self, "_lossless", False) else usual

    def _opt(self, key: str, s=None):
        """The frame rate, quality or size to capture with: the running game's own (Settings › Instant replay ›
        Settings for each game), else as set. s: settings as they would be (_With)."""
        v = (self._profile or {}).get(key)
        if v in (None, ""):
            v = (s or self.s)[key]
        if key == "resolution" and v == "custom":
            return (s or self.s)["custom_size"] if custom_size((s or self.s)["custom_size"]) else "native"
        return v

    def _profile_check(self, quiet: bool = False):
        """Every 3 s while there are games with settings of their own: the first in the list that runs is used, and
        capture starts again with its settings (a recording keeps going as it is, and takes them when it ends)."""
        profiles = [p for p in self.s["game_profiles"] or [] if isinstance(p, dict) and p.get("exe")]
        if not profiles:
            self._profiles_timer.stop()
            found = None
        else:
            if not self._profiles_timer.isActive():
                self._profiles_timer.start()
            running = {exe.lower() for _, exe in audio.processes().values()}
            found = next((p for p in profiles if str(p["exe"]).lower() in running), None)
        before = {k: self._opt(k) for k in self.PROFILE_KEYS}
        was = self._profile
        self._profile = dict(found) if found else None
        after = {k: self._opt(k) for k in self.PROFILE_KEYS}
        if (was or {}).get("exe") != (found or {}).get("exe") and not quiet:
            if found:
                self.notice.emit(tr("{value} is running: its own settings are used.", value=found.get('name') or found['exe']), "info", "")
            elif was:
                self.notice.emit(tr("The game closed: back to your usual settings."), "info", "")
        if before == after or self.session is None:
            return
        if self.recording or self._rec_waiting or self._pending_clips:
            self._apply_later = True
            return
        self._restart()

    def game_now(self) -> tuple[str, str]:
        """The game being played, as (its name, its program file), for the Clips page to group clips by: the game with
        settings of its own that runs, else the program counted as the game (for its sound track), else the program
        in front (not Hindsight, not the desktop). ("", "") when there's none."""
        p = self._profile
        if p and p.get("exe"):
            return str(p.get("name") or audio.app_name(str(p["exe"]), str(p.get("path") or ""))), str(p["exe"])
        try:
            procs = audio.processes()
        except Exception:
            procs = {}
        pid = self._game if self._game in procs else 0
        exe = procs[pid][1] if pid else ""
        if not exe:
            fg = sources.foreground()
            pid = _pid_of(fg.hwnd) if fg else 0
            if fg and fg.exe and pid != os.getpid() and fg.exe.lower() not in NOT_GAMES:
                exe = fg.exe
        if not exe:
            return "", ""
        return audio.app_name(exe, audio.exe_path(pid) if pid else ""), exe

    def profile_name(self) -> str:
        """The game whose settings are used now ("" for none)."""
        p = self._profile
        return (p.get("name") or p.get("exe") or "") if p else ""

    def target_fps(self, s=None) -> int:
        """Frames a second: the chosen number, or (0) the captured screen's refresh rate, up to NATIVE_MOST. With a
        variable frame rate it is the most there can be. s: settings as they would be (_With)."""
        f = int(self._opt("fps", s) or 0)
        return f if f > 0 else self.native_fps(s)

    def native_fps(self, s=None) -> int:
        mons = sources.monitors()
        if not mons:
            return 60
        s = s or self.s
        if s["source"] == "screens":
            hz = max(m.refresh for m in mons)
        elif s["source"] == "window":
            w = sources.find_window(s["window_title"], s["window_exe"])
            i = sources.monitor_index_of(w.hwnd, mons) if w else -1
            hz = mons[i].refresh if i >= 0 else mons[0].refresh
        elif s["source"] == "region":
            r = self.region(mons)
            hz = r[0].refresh if r else mons[0].refresh
        elif s["source"] == "card":
            mode = card_mode(s)
            hz = mode[2] if mode else 60
        else:
            hz = mons[min(int(s["monitor"]), len(mons) - 1)].refresh
        return int(max(30, min(NATIVE_MOST, round(hz or 60))))

    def _tell_once(self, key: str, text: str, kind: str = "info"):
        if key not in self._told:
            self._told.add(key)
            self.notice.emit(text, kind, "")

    # ---------------------------------------------------------------- every screen at once
    def _screen_in_use(self, mons: list) -> int:
        """The screen with the window in front (on the desktop or a taskbar: the one with the pointer). Hindsight's own
        windows don't count: clicking them leaves the picture where it is."""
        cur = self._in_use if 0 <= self._in_use < len(mons) else min(int(self.s["pip_main"]), len(mons) - 1)
        fg = sources.foreground_hwnd()
        if not fg or _pid_of(fg) == os.getpid():
            return cur
        if sources.class_of(fg) in DESKTOP:
            i = sources.cursor_monitor_index(mons)
        else:
            i = sources.monitor_index_of(fg, mons)
        return i if i >= 0 else cur

    def _follow_screen(self, sess: Session):
        """The window in front moved to another screen: switch the picture there, while FFmpeg runs (a command on its
        standard input), so instant replay and a recording go on without a break."""
        i = self._screen_in_use(sess.screens)
        if i == self._in_use:
            return
        self._in_use = i
        if sess.selector == "follow":
            new = str(i)
        else:
            new = f"{i} {next(j for j in range(sess.sel_inputs) if j != i)}"
        if new == sess.sel_map:
            return
        sess.sel_map = new
        big, *small = new.split()
        cmd = f"cstreamselect@big -1 map {big}\n" + "".join(f"cstreamselect@small -1 map {v}\n" for v in small)
        try:
            sess.proc.stdin.write(cmd.encode("ascii"))
            sess.proc.stdin.flush()
        except OSError:
            pass
        self.stateChanged.emit()

    @staticmethod
    def _layout_geometry(mons: list, layout: str, res: str, codec: str) -> tuple[int, int, list]:
        """(width, height, each screen's tile size) of the picture with every screen. The chosen size is the height of
        one screen; side by side and one above the other add up, within what the codec takes."""
        mh, mw = max(m.height for m in mons), max(m.width for m in mons)
        f = min(1.0, _fit(mw, mh, res)[1] / mh)
        most = MAX_WIDTH.get(codec, 4096)
        if layout == "side":
            H = _even(mh * f)
            tiles = [(_even(m.width * H / m.height), H) for m in mons]
            W = sum(w for w, _ in tiles)
            if W > most:
                k = most / W
                tiles = [(_even(w * k), _even(h * k)) for w, h in tiles]
                H = tiles[0][1]
                tiles = [(w, H) for w, _ in tiles]
                W = sum(w for w, _ in tiles)
            return W, H, tiles
        if layout == "stack":
            W = _even(mw * f)
            tiles = [(W, _even(m.height * W / m.width)) for m in mons]
            H = sum(h for _, h in tiles)
            if H > most:
                k = most / H
                W = _even(W * k)
                tiles = [(W, _even(h * k)) for _, h in tiles]
                H = sum(h for _, h in tiles)
            return W, H, tiles
        W, H = _even(mw * f), _even(mh * f)
        return W, H, [(W, H) for _ in mons]

    def _pip_place(self, W: int, H: int) -> tuple[int, int, str, str]:
        """The small screen in picture in picture: its size (a quarter of the width) and place (a corner, 3 % in)."""
        sw, sh = _even(W * 0.25), _even(H * 0.25)
        m = _even(H * 0.03)
        c = self.s["pip_corner"] or "tr"
        x = str(m) if c.endswith("l") else f"W-w-{m}"
        y = str(m) if c.startswith("t") else f"H-h-{m}"
        return sw, sh, x, y

    def _compose(self, mons: list, layout: str, W: int, H: int, tiles: list, fps: int, cursor: int, in_use: int,
                 prefix: str = "s", setpts: str = "", areas: list | None = None) -> tuple[list[str], str, str, int]:
        """The processor's way to put every screen in one picture: (a graph for each screen, the joining chain, the
        selector kind, inputs to it).

        Screens on the main graphics card come from Desktop Duplication (ddagrab), which gives a frame on time even
        while a screen is still. Windows Graphics Capture gives one only when something changes, and the joining waits
        for every screen, so one still screen held the whole picture back (measured: 6–9 new pictures a second). Each
        screen is a graph of its own, because two grabs in one graph wait for each other (23 a second; apart, 49).
        Screens on another graphics card can only come from Windows Graphics Capture.

        setpts puts each screen on the session's clock as it is grabbed: set after the joining, its first frame's trip
        through downloading, scaling and joining was counted as part of the clock (measured: the picture ~70 ms late)."""
        s = self.s
        clock = f",{setpts}" if setpts else ""
        grab, thin = _grab_rate(fps), f",fps=fps={fps}:start_time=0"   # each screen on time before leaving the card
        # tiles made NV12 (what the encoder takes), so the joined picture needs no second conversion: measured, two
        # 1080p screens at 60 fps, 126 % of a core against 154 % through YUV 4:2:0 and NV12 after joining
        yuv = f"out_color_matrix=bt709:out_range=tv,format={self._sw_format()}"

        def fit(mw: int, mh: int, w: int, h: int, to_yuv: bool = False) -> str:
            """The chain that puts an mw x mh picture in w x h: shrunk to fit, and centred when its shape differs."""
            if (mw, mh) == (w, h):
                return f",scale={yuv}" if to_yuv else ""
            k = min(w / mw, h / mh)
            fw, fh = min(w, _even(mw * k)), min(h, _even(mh * k))
            chain = f",scale={fw}:{fh}:flags=area" + (f":{yuv}" if to_yuv else "")
            if (fw, fh) != (w, h):
                chain += f",pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
            return chain

        def cap(m, w, h, label: str, to_yuv: bool = False, also: str = "") -> str:
            """One screen's graph: the screen at w x h (shrunk to fit and centred when its shape differs), out as
            [label]; also: the same picture as a second output (not copied)."""
            desk = (m.x, m.y, m.x + m.width, m.y + m.height)
            if m.adapter == 0:
                src = (f"ddagrab=output_idx={m.output}:framerate={grab}:draw_mouse={cursor}{clock}{thin}"
                       f",hwdownload,format=bgra")
                if areas is not None:
                    src += self._cover_chain(desk, (0, 0, m.width, m.height), (m.width, m.height), areas)
                chain = fit(m.width, m.height, w, h, to_yuv)
            else:                                   # Windows Graphics Capture gives it at w x h already
                src = (f"gfxcapture=hmonitor={m.hmonitor}:max_framerate={grab}:capture_cursor={cursor}:capture_border=0"
                       f":width={w}:height={h}:resize_mode=scale_aspect{clock}{thin},hwdownload,format=bgra")
                if areas is not None:
                    k = min(w / m.width, h / m.height)
                    pw, ph = m.width * k, m.height * k
                    src += self._cover_chain(desk, ((w - pw) / 2, (h - ph) / 2, pw, ph), (w, h), areas)
                chain = f",scale={yuv}" if to_yuv else ""
            if also:
                return f"{src}{chain},split=2[{label}][{also}]"
            return f"{src}{chain}[{label}]"

        n = len(mons)
        labels = "".join(f"[{prefix}{i}]" for i in range(n))
        # screens of one size on the main graphics card are chosen first and only the chosen one is scaled (measured, two
        # 1080p screens recorded at 720p following the screen in use: 227 % of a core when both were scaled first)
        one = (mons[0].width, mons[0].height)
        same = all(m.adapter == 0 and (m.width, m.height) == one for m in mons)
        size = one if same else (W, H)
        after = fit(*one, W, H) if same else ""
        if layout in ("side", "stack"):             # each tile made YUV in its own graph, at the same time as the others
            return [cap(m, w, h, f"{prefix}{i}", to_yuv=True) for i, (m, (w, h)) in enumerate(zip(mons, tiles))], \
                labels + f"{'hstack' if layout == 'side' else 'vstack'}=inputs={n}", "", 0
        if layout == "follow":                      # only the screen in use is made YUV (later, after the choice)
            return [cap(m, *size, f"{prefix}{i}") for i, m in enumerate(mons)], \
                labels + f"streamselect@big=inputs={n}:map={in_use}{after}", "follow", n
        sw, sh, x, y = self._pip_place(W, H)
        big = in_use if s["pip_swap"] else min(int(s["pip_main"]), n - 1)
        small = next(j for j in range(n) if j != big)
        if s["pip_swap"]:
            # every screen grabbed once and offered to two selectors, one for each place (FFmpeg's selector can't have
            # two outputs); only the chosen ones are scaled
            lines = [cap(m, *size, f"{prefix}{i}", also=f"{prefix}{i}s") for i, m in enumerate(mons)]
            smalls = "".join(f"[{prefix}{i}s]" for i in range(n))
            chain = (f"{smalls}streamselect@small=inputs={n}:map={small}{fit(*size, sw, sh)}[{prefix}q];"
                     f"{labels}streamselect@big=inputs={n}:map={big}{after}[{prefix}b];"
                     f"[{prefix}b][{prefix}q]overlay=x={x}:y={y}:format=rgb")
            return lines, chain, "pip", n
        lines = [cap(mons[big], W, H, f"{prefix}b"), cap(mons[small], sw, sh, f"{prefix}q")]
        return lines, f"[{prefix}b][{prefix}q]overlay=x={x}:y={y}:format=rgb", "", 0

    def preview_graph(self, w: int, h: int, fps: int, cursor: int) -> list[str]:
        """The preview of every screen at once, w x h, made the same way as the recording (smaller): FFmpeg graphs, a
        screen each and the last joining them."""
        mons = sources.monitors()
        s = self.s
        W, H, tiles = self._layout_geometry(mons, s["layout"], self._opt("resolution"), "hevc")
        k = w / W
        small = [(_even(tw * k), _even(th * k)) for tw, th in tiles]
        if s["layout"] == "side":
            hh = min(th for _, th in small)
            small = [(tw, hh) for tw, _ in small]
        elif s["layout"] == "stack":
            ww = min(tw for tw, _ in small)
            small = [(ww, th) for _, th in small]
        i = self._in_use if self.session is not None and 0 <= self._in_use < len(mons) else self._screen_in_use(mons)
        lines, chain, _, _ = self._compose(mons, s["layout"], _even(W * k), _even(H * k), small, fps, cursor, i, "p")
        return lines + [f"{chain},scale={w}:{h},format=bgra"]

    # ---------------------------------------------------------------- the picture
    def _camera(self) -> str:
        cam = self.s["webcam"] or ""
        return "" if not cam or cam == self._cam_failed else cam

    def _camera_parts(self, cam: str, index: int, size: tuple, setpts: str) -> tuple[list[str], list[str], str]:
        """(its inputs, its chain, the overlay that puts it in its place) for the camera, on the same clock: its look as
        set in Settings › Camera (camera.chain)."""
        W, H = size
        inputs = ["-thread_queue_size", "512", "-f", "dshow", "-rtbufsize", "64M", "-i", f"video={cam}"]
        if self.s["webcam_key"] == "person" and not self._person_failed:
            if not personkey.model_present():
                self._tell_once("cam-person", tr("The camera's background stays: the person model isn't there (bin\\{MODEL}).", MODEL=personkey.MODEL), "warn")
            else:
                # the camera is read by the person model's helper, and comes in through a pipe with its background
                # already taken out; it's made a little larger than shown, 16:9, 360 to 720 lines
                _, ch, _ = camera.size_of(self.s, H)
                try:
                    z = max(1.0, min(3.0, int(self.s["webcam_zoom"] or 100) / 100))
                except (TypeError, ValueError):
                    z = 1.0
                ph = max(360, min(720, int(ch * z) // 2 * 2))
                pw = int(ph * 16 / 9) // 2 * 2
                if self._person_new is not None:
                    self._person_new.stop()
                pipe = Pipe(f"egrec-{os.getpid()}-{int(time.perf_counter() * 1000)}-person")
                self._person_new = personkey.PersonKey(cam, pw, ph, pipe)
                lines, _ = camera.chain(self.s, index, H, setpts, None)
                x, y = camera.position(self.s, _even(H * 0.03))
                return self._person_new.input_args, lines, \
                    f"overlay=x={x}:y={y}:eof_action=pass:repeatlast=0:format=rgb"
        wall = camera.wall_path()
        has_wall = self.s["webcam_key"] == "wall" and wall.is_file()
        if self.s["webcam_key"] == "wall" and not has_wall:
            self._tell_once("cam-wall", tr("The camera's background stays: take a picture of the wall first, in Settings › "
                                        "Camera."), "warn")
        lines, used = camera.chain(self.s, index, H, setpts, index + 1 if has_wall else None)
        if used:
            inputs += ["-i", str(wall)]
        x, y = camera.position(self.s, _even(H * 0.03))
        return inputs, lines, f"overlay=x={x}:y={y}:eof_action=pass:repeatlast=1:format=rgb"

    def _video(self, fps: int, enc: encoders.Encoder, codec: str, t0_wall: int, cam_index: int) -> VideoPlan | None:
        """The picture's part of the graph: one screen or window (on the graphics card), every screen at once, HDR, the
        camera in a corner. None with a notice when there's nothing to capture."""
        s = self.s
        setpts = SETPTS.format(t0=t0_wall)
        # the camera moved in time as chosen in Settings › Camera (+ later): its frames counted from a start that much
        # earlier
        try:
            cam_ms = max(-1000, min(1000, int(s["sync_cam_ms"])))
        except (TypeError, ValueError):
            cam_ms = 0
        cam_setpts = SETPTS.format(t0=t0_wall - cam_ms * 1000)
        rate = "" if s["vfr"] else f",fps=fps={fps}:start_time=0"
        cam = self._camera()
        to_sw = f",scale=out_color_matrix=bt709:out_range=tv,format={self._sw_format()}{SW_TAGS}[v]"
        if s["source"] == "card":
            return self._card_plan(fps, codec, setpts, rate, cam, cam_index, to_sw, cam_setpts)
        self._cover_progs = covers.programs(s) if s["source"] in ("screen", "screens", "region") else []
        if self._cover_progs and not covers.available():
            self._tell_once("covers", tr("Windows can't be hidden: bin\\egcore.dll is missing. Install Hindsight again."), "bad")
            self._cover_progs = []
        if s["source"] == "screens":
            mons = sources.monitors()
            if len(mons) >= 2:
                return self._screens_plan(mons, fps, enc, codec, setpts, rate, cam, cam_index, to_sw, cam_setpts)
            self._tell_once("one-screen", tr("Only one screen is connected, so it's recorded on its own."))
        cpu = bool(cam) or bool(self._cover_progs)
        src = self._source(fps, enc, cpu)
        if src is None:
            return None
        src_filter, name, size = src
        areas: list = []
        cover = ""
        if self._cover_progs and not src_filter.startswith("gfxcapture=hwnd"):   # a window alone shows no other window
            desk = self._captured_desk()
            if desk is not None:
                cover = self._cover_chain(desk, (0, 0, *size), size, areas)
        scale = f",scale={size[0]}:{size[1]}" if src_filter.startswith("ddagrab") and self._opt("resolution") != "native" \
            else ""
        # HDR: the screen as Windows shows it in HDR, 10 bits, BT.2020 with the PQ curve
        if s["hdr"] and areas:
            self._tell_once("hdr-covers", tr("Recorded in SDR while windows are hidden: the covers can't be drawn on an HDR "
                                         "picture."), "info")
        if s["hdr"] and not areas and s["source"] != "window" and not self._game_window \
                and src_filter.startswith(("ddagrab", "gfxcapture")):
            mons = sources.monitors()
            m = mons[min(int(s["monitor"]), len(mons) - 1)] if mons else None
            part = ""
            if s["source"] == "region":
                r = self.region(mons)
                m = r[0] if r else None
                if r:
                    part = f":offset_x={r[1]}:offset_y={r[2]}:video_size={r[3]}x{r[4]}"
            if m is not None and sources.hdr_on(m):
                hc = encoders.hdr_codec(enc, codec)
                if hc is None:
                    self._tell_once("hdr-codec", tr("The screen is in HDR, but this encoder can't record HDR (that takes HEVC "
                                                 "or AV1), so it's recorded in SDR."), "warn")
                elif m.adapter != 0:
                    self._tell_once("hdr-adapter", tr("HDR is recorded only from screens on the main graphics card, so this "
                                                   "one is recorded in SDR."), "warn")
                else:
                    if cam:
                        self._tell_once("hdr-cam", tr("The camera is left out while HDR is recorded."), "info")
                    fmt = "yuv420p10le" if enc.feed == "sw" else "p010le"
                    dup = ":dup_frames=0" if s["vfr"] else ""
                    cursor = 1 if s["cursor"] else 0
                    grab = fps if s["vfr"] else _grab_rate(fps)
                    chain = (f"ddagrab=output_idx={m.output}:framerate={grab}:draw_mouse={cursor}:output_fmt=10bit{dup}{part},"
                             f"{setpts}{rate},hwdownload,format=x2bgr10,scale={size[0]}:{size[1]}:out_color_matrix=bt2020"
                             f":out_range=tv,format={fmt}{HDR_TAGS}[v]")
                    return VideoPlan([chain], name, size, hc, "hdr")
        if cam:
            inputs, cam_lines, overlay = self._camera_parts(cam, cam_index, size, cam_setpts)
            main = f"{src_filter},{setpts}{rate},hwdownload,format=bgra{scale}{cover}[main]"     # on the clock as grabbed
            return VideoPlan([main, *cam_lines, f"[main][cam]{overlay}{to_sw}"], name, size, codec, "sw",
                             inputs=inputs, cam=cam, covers=areas)
        if areas:                                   # the covers are drawn on the processor, as the camera is
            return VideoPlan([f"{src_filter},{setpts}{rate},hwdownload,format=bgra{scale}{cover}{to_sw}"], name, size,
                             codec, "sw", covers=areas)
        tail = ""
        if enc.feed == "qsv":
            tail = ",hwmap=derive_device=qsv,format=qsv"
        elif enc.feed == "sw":
            sc = f"{size[0]}:{size[1]}:" if scale else ""
            tail = (f",hwdownload,format=bgra,scale={sc}out_color_matrix=bt709:out_range=tv,"
                    f"format={self._sw_format('yuv420p')}{SW_TAGS}")
        return VideoPlan([f"{src_filter},{setpts}{rate}{tail}{encoders.colour_filter(enc)}[v]"], name, size, codec)

    def _card_plan(self, fps, codec, setpts, rate, cam, index, to_sw, cam_setpts) -> VideoPlan | None:
        """A capture card (a console through HDMI): its picture from DirectShow, on the processor, at the size and frame
        rate chosen; the camera on it as on a screen. Its sound is a source of its own (the hub's "card")."""
        s = self.s
        dev = s["card_device"] or ""
        if not dev:
            self.notice.emit(tr("Choose the capture card on the Capture page."), "warn", "")
            return None
        mode = card_mode(s)
        opts = []
        if mode:
            w, h, f, fmt = mode
            opts = ["-video_size", f"{w}x{h}", "-framerate", f"{f:g}"] + (
                ["-vcodec", "mjpeg"] if fmt == "mjpeg" else ["-pixel_format", fmt])
        else:
            w, h = 1920, 1080                       # as it gives it, made this size
        w, h = _fit(w, h, self._opt("resolution"))
        # HD cards send BT.709 without saying so; a JPEG picture says what it is
        cm = ":in_color_matrix=bt709:in_range=tv" if mode and mode[3] != "mjpeg" and mode[1] >= 720 else ""
        inputs = ["-thread_queue_size", "1024", "-f", "dshow", "-rtbufsize", "512M", *opts, "-i", f"video={dev}"]
        main = f"[{index}:v]{setpts}{rate},scale={w}:{h}{cm}"
        plan = VideoPlan([], "Capture card", (w, h), codec, "sw", inputs=inputs)
        if cam:
            cin, cam_lines, overlay = self._camera_parts(cam, index + 1, (w, h), cam_setpts)
            plan.graph = [f"{main},format=bgra[main]", *cam_lines, f"[main][cam]{overlay}{to_sw}"]
            plan.inputs = inputs + cin
            plan.cam = cam
        else:
            plan.graph = [main + to_sw.replace(",scale=", ":", 1)]     # one scale: the size and the colours
        return plan

    def _screens_plan(self, mons, fps, enc, codec, setpts, rate, cam, cam_index, to_sw, cam_setpts) -> VideoPlan:
        """Every screen at once. The screen you're using alone (follow), with NVENC and screens of one size on the main
        graphics card: all on the graphics card, the selector switching between them. Everything else is put together
        on the processor. Each screen is a graph of its own (see _compose).

        Always at a constant frame rate: joined screens need a frame from every screen all the time (a still one too),
        and without the frame rate filter the joining would give a frame whenever any screen gave one."""
        s = self.s
        rate = f",fps=fps={fps}:start_time=0"
        layout = s["layout"] if s["layout"] in ("side", "stack", "pip", "follow") else "side"
        cursor = 1 if s["cursor"] else 0
        W, H, tiles = self._layout_geometry(mons, layout, self._opt("resolution"), codec)
        in_use = self._screen_in_use(mons)
        n = len(mons)
        same = all((m.width, m.height) == (W, H) and m.adapter == 0 for m in mons)
        if layout == "follow" and enc.key == "nvenc" and not cam and same and not self._cover_progs:
            parts = [f"ddagrab=output_idx={m.output}:framerate={_grab_rate(fps)}:draw_mouse={cursor},{setpts}{rate}[s{i}]"
                     for i, m in enumerate(mons)]           # each screen on the session's clock as it is grabbed
            ins = "".join(f"[s{i}]" for i in range(n))
            line = f"{ins}streamselect@big=inputs={n}:map={in_use}{rate}{encoders.colour_filter(enc)}[v]"
            return VideoPlan([line], "Screens", (W, H), codec, "", pre=["-init_hw_device", "d3d11va=hs",
                                                                         "-filter_hw_device", "hs"],
                             selector="follow", sel_inputs=n, sel_map=str(in_use), screens=mons, parts=parts)
        areas = [] if self._cover_progs else None
        parts, chain, selector, k = self._compose(mons, layout, W, H, tiles, fps, cursor, in_use, setpts=setpts,
                                                  areas=areas)
        sel_map = str(in_use) if selector == "follow" else (
            f"{in_use} {next(j for j in range(n) if j != in_use)}" if selector == "pip" else "")
        plan = VideoPlan([], "Screens", (W, H), codec, "sw", selector=selector, sel_inputs=k, sel_map=sel_map,
                         screens=mons, parts=parts, covers=areas or [])
        if cam:
            inputs, cam_lines, overlay = self._camera_parts(cam, cam_index, (W, H), cam_setpts)
            plan.graph += [f"{chain}{rate}[main]", *cam_lines, f"[main][cam]{overlay}{to_sw}"]
            plan.inputs, plan.cam = inputs, cam
        else:
            plan.graph.append(f"{chain}{rate}{to_sw}")
        return plan

    # ---------------------------------------------------------------- the microphone: its key and push to talk
    def toggle_mute(self):
        muted = not self.s["mic_muted"]
        self.s.set("mic_muted", muted)
        self._push_gate()
        self.notice.emit(tr("Microphone off") if muted else tr("Microphone on"), "info", "")
        self.stateChanged.emit()

    def _mic_gate(self) -> bool:
        """Whether the microphone is heard now (read by its feed for every block of sound)."""
        if self.s["mic_muted"]:
            return False
        if self.s["ptt"] and self.s["ptt_key"]:
            return time.monotonic() < self._ptt_until
        return True

    def _mic_gate_state(self) -> tuple[int, float]:
        """The microphone's gate for its native feed: (0, _) heard, (1, _) not, (2, until) heard until that moment on
        the performance counter (push to talk: the key's release time, so it closes on time between looks)."""
        if self.s["mic_muted"]:
            return 1, 0.0
        if self.s["ptt"] and self.s["ptt_key"]:
            return 2, time.perf_counter() + (self._ptt_until - time.monotonic())
        return 0, 0.0

    def _push_gate(self):
        """The microphone's gate to its feed at once (the mute key, push to talk)."""
        sess = self.session
        for f in list(sess.feeds) if sess is not None else []:
            if f.key == "mic":
                f.push_gate()

    def ptt_held(self) -> bool:
        return bool(self.s["ptt"] and self.s["ptt_key"]) and time.monotonic() < self._ptt_until

    def _ptt_update(self):
        on = bool(self.session is not None and self.s["ptt"] and self.s["ptt_key"] and self.s["mic"])
        if on and not self._ptt.isActive():
            self._ptt.start()
        elif not on and self._ptt.isActive():
            self._ptt.stop()

    def _poll_ptt(self):
        from . import hotkeys
        if hotkeys.is_down(self.s["ptt_key"]):
            self._ptt_until = time.monotonic() + max(0, int(self.s["ptt_release"] or 0)) / 1000.0
            self._push_gate()

    # ---------------------------------------------------------------- the session
    def _captured_desk(self) -> tuple[int, int, int, int] | None:
        """The part of the desktop one screen's (or a part's) recording shows: left, top, right, bottom."""
        mons = sources.monitors()
        if self.s["source"] == "region":
            r = self.region(mons)
            if r is None:
                return None
            m, left, top, w, h = r
            return m.x + left, m.y + top, m.x + left + w, m.y + top + h
        if not mons:
            return None
        m = mons[min(int(self.s["monitor"]), len(mons) - 1)]
        return m.x, m.y, m.x + m.width, m.y + m.height

    def _cover_chain(self, desk: tuple, frame: tuple, size: tuple, areas: list) -> str:
        """The covers for one graph's picture (BGRA on the processor, size), those over a chosen window now already
        on (so the first frame is covered); its area goes in areas, to be followed once FFmpeg runs."""
        a = covers.Area(desk, frame, size)
        covers.plan(self._cover_progs, [a])
        areas.append(a)
        return "," + a.chain()

    def _source(self, fps: int, enc: encoders.Encoder, cpu: bool = False) -> tuple[str, str, tuple[int, int]] | None:
        """(the source filter, a name for files, its size) or None with a notice. cpu: the frames go to the processor
        (then the screen is scaled there, not by Windows Graphics Capture)."""
        s = self.s
        cursor = 1 if s["cursor"] else 0
        res = self._opt("resolution")
        if s["source"] == "window":
            w = sources.find_window(s["window_title"], s["window_exe"])
            if w is None:
                self.notice.emit(tr("The window to capture isn't open. Choose another one on the Capture page."), "warn", "")
                return None
            self._game_window = 0
            return self._window_source(w, fps, cursor, res)
        if s["source"] == "region":
            return self._region_source(fps, enc, cpu, cursor, res)
        mons = sources.monitors()
        if not mons:
            self.notice.emit(tr("No display was found to capture."), "bad", "")
            return None
        m = mons[min(int(s["monitor"]), len(mons) - 1)]
        self._window_hwnd = 0
        self._game_window = self._overlay_free_window(m) if s["game_only"] else 0
        game = sources.window_of(self._game_window)
        if game is not None:
            return self._window_source(game, fps, cursor, res)
        w, h = m.width, m.height
        w2, h2 = _fit(w, h, res)
        scaled = (w2, h2) != (w, h)
        grab = fps if s["vfr"] else _grab_rate(fps)     # variable frame rate has no frame rate filter to thin it
        # Smaller than the screen with the graphics card's encoder: Windows Graphics Capture makes it smaller on the card.
        # Measured (1080p to 720p, 60 fps, NVENC, 6 s): 0.39 s of processor time, against 2.33 s scaled on the processor;
        # scale_d3d11 can't take ddagrab's frames (this FFmpeg stops with an error). The processor scales only when the
        # frames go there anyway (the camera, an encoder on the processor).
        if m.adapter == 0 and (not scaled or enc.feed == "sw" or cpu):
            # variable frame rate: a frame only when the screen changes (the duplication gives nothing in between)
            src = f"ddagrab=output_idx={m.output}:framerate={grab}:draw_mouse={cursor}" + (":dup_frames=0" if s["vfr"] else "")
            if scaled:
                return src, "Screen", (w2, h2)
            return src, "Screen", (w, h)
        size = f":width={w2}:height={h2}:resize_mode=scale_aspect" if scaled else ""
        return (f"gfxcapture=hmonitor={m.hmonitor}:max_framerate={grab}:capture_cursor={cursor}{size}", "Screen",
                (w2, h2) if scaled else (w, h))

    def region(self, mons=None, s=None):
        """The part of a screen to record (Capture page › Screen › A part of a screen): (its screen, left, top, width,
        height on that screen, even), or None when it isn't set or its screen isn't there. s: settings as they would
        be (_With)."""
        try:
            x, y, w, h = (int(v) for v in (s or self.s)["region"])
        except (TypeError, ValueError):
            return None
        mons = sources.monitors() if mons is None else mons
        cx, cy = x + w // 2, y + h // 2
        m = next((m for m in mons if m.x <= cx < m.x + m.width and m.y <= cy < m.y + m.height), None)
        if m is None:
            return None
        left, top = max(0, x - m.x), max(0, y - m.y)
        w = min(w, m.width - left) // 2 * 2
        h = min(h, m.height - top) // 2 * 2
        if w < 64 or h < 64:
            return None
        return m, left, top, w, h

    def _region_source(self, fps: int, enc: encoders.Encoder, cpu: bool, cursor: int, res: str):
        """A part of a screen, cropped on the graphics card: by the screen grab (ddagrab), or by Windows Graphics
        Capture when it's made smaller there too (as a whole screen, see _source)."""
        r = self.region()
        if r is None:
            self.notice.emit(tr("The part of the screen to record isn't on a connected screen. Choose it again on the "
                             "Capture page."), "warn", "")
            return None
        m, left, top, w, h = r
        self._window_hwnd = 0
        self._game_window = 0
        w2, h2 = _fit(w, h, res)
        scaled = (w2, h2) != (w, h)
        grab = fps if self.s["vfr"] else _grab_rate(fps)
        if m.adapter == 0 and (not scaled or enc.feed == "sw" or cpu):
            src = (f"ddagrab=output_idx={m.output}:framerate={grab}:draw_mouse={cursor}:offset_x={left}:offset_y={top}"
                   f":video_size={w}x{h}" + (":dup_frames=0" if self.s["vfr"] else ""))
            return src, "Area", (w2, h2) if scaled else (w, h)
        crop = f":crop_left={left}:crop_top={top}:crop_right={m.width - left - w}:crop_bottom={m.height - top - h}"
        size = f":width={w2}:height={h2}:resize_mode=scale_aspect" if scaled else f":width={w}:height={h}"
        return (f"gfxcapture=hmonitor={m.hmonitor}:max_framerate={grab}:capture_cursor={cursor}{crop}{size}", "Area",
                (w2, h2) if scaled else (w, h))

    def _window_source(self, w: sources.Window, fps: int, cursor: int, res: str) -> tuple[str, str, tuple[int, int]]:
        """One window, through Windows Graphics Capture: only its own picture, nothing that is on top of it."""
        ww, wh = sources.window_size(w.hwnd)
        wd, h = _fit(ww, wh, res)
        if (wd, h) != (ww, wh):
            size = f":width={wd}:height={h}:resize_mode=scale_aspect"
            ww, wh = wd, h
        else:
            size = ":width=-2:height=-2"
        name = os.path.splitext(os.path.basename(w.exe))[0] if w.exe else ""
        self._window_hwnd = w.hwnd
        grab = fps if self.s["vfr"] else _grab_rate(fps)
        return (f"gfxcapture=hwnd={w.hwnd}:max_framerate={grab}:capture_cursor={cursor}:capture_border=0{size}",
                w.title or name or "Window", (ww, wh))

    def _overlay_free_window(self, m) -> int:
        """Leave out overlays: the game's window on the captured screen, or 0 (then the screen is captured). The window in
        front becomes the game when it fills that screen; it stays the game while it does, and while it's minimized
        (you went to the desktop for a moment)."""
        cur = self._game_window
        if cur and not (sources.window_alive(cur) and (sources.minimized(cur) or sources.fills_screen(cur))):
            cur = 0
        fg = sources.foreground_hwnd()
        if fg and fg != cur and sources.on_monitor(fg, m) and sources.fills_screen(fg):
            pid = _pid_of(fg)
            exe = os.path.basename(audio.exe_path(pid)).lower() if pid else ""
            if pid != os.getpid() and exe and exe not in audio.SHELL:
                cur = fg
        return cur

    def capture_target(self) -> tuple[str, object, int, int] | None:
        """What is captured, for the preview: ("window", hwnd, width, height), ("monitor", hmonitor, width, height) or
        ("layout", what it shows, width, height) for every screen at once (preview_graph makes that picture)."""
        s = self.s
        if s["source"] == "screens":
            mons = sources.monitors()
            if len(mons) >= 2:
                i = self._in_use if self.session is not None and 0 <= self._in_use < len(mons) else self._screen_in_use(mons)
                if s["layout"] == "follow":
                    m = mons[i]
                    return ("monitor", m.hmonitor, m.width, m.height)
                W, H, _ = self._layout_geometry(mons, s["layout"], self._opt("resolution"), "hevc")
                return ("layout", f"{s['layout']}|{i}|{s['pip_swap']}|{s['pip_main']}|{s['pip_corner']}|{len(mons)}", W, H)
        if s["source"] == "window":
            w = sources.find_window(s["window_title"], s["window_exe"])
            return ("window", w.hwnd, *sources.window_size(w.hwnd)) if w else None
        if s["source"] == "card":
            return None                                 # the recording has the card: nothing else can look
        if s["source"] == "region":
            r = self.region()
            if r is None:
                return None
            m, left, top, w, h = r
            return ("region", (m.hmonitor, left, top, m.width - left - w, m.height - top - h), w, h)
        mons = sources.monitors()
        if not mons:
            return None
        m = mons[min(int(s["monitor"]), len(mons) - 1)]
        game = 0
        if s["game_only"]:
            game = self.session.game_window if self.session is not None else self._overlay_free_window(m)
        if game and sources.window_alive(game):
            return ("window", game, *sources.window_size(game))
        return ("monitor", m.hmonitor, m.width, m.height)

    def _start_session(self) -> bool:
        if self.session is not None:
            return True
        if not self.ready:
            self.notice.emit(tr("Still checking the graphics card. Try again in a moment."), "info", "")
            return False
        self._apply_later = False               # a change waiting for a recording to end: this session has it
        s = self.s
        fps = self.target_fps()
        enc, codec = encoders.choose(s["encoder"], s["codec"])
        codec, quality = encoders.for_quality(enc, codec, self._opt("quality"))
        if quality != self._opt("quality"):
            self._tell_once("lossless", tr("{name} can't record lossless, so it's Near lossless.", name=enc.name), "info")
        self._lossless = encoders.is_lossless(enc, codec, quality)
        self.encoder, self.codec = enc, codec
        folder = self.buffer_root() / f"s{int(time.time() * 1000)}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.notice.emit(tr("The replay can't be kept in {parent}. Choose another place in Settings › Instant replay.", parent=folder.parent.parent), "bad", "")
            return False
        if free_space(folder) < 2 * 1024 ** 3:
            self.notice.emit(tr("There's less than 2 GB free on the drive with the replay buffer. Free some space first."), "bad", "")
            return False
        self.hub.capturing = True
        self.hub.ensure(True)
        t0_qpc, t0_wall = time.perf_counter(), int(time.time() * 1_000_000)
        graph: list[str] = []

        # the sound: a pipe for each source that is on and open. While instant replay goes on from a capture before
        # this one, its tracks stay (silent while switched off), so the pieces can be joined to that capture's.
        inputs, labels, feeds = [], [], []
        idx = 0
        carry = self._carry_sound or {}
        sound: dict = {}
        for key in SOURCES:
            on = _source_on(s, key)
            if not on and key not in carry:
                continue
            cap = self.hub.get(key) if on else None
            if on and cap is None:
                err = self.hub.errors.get(key, "")
                what = {"system": "PC sound", "mic": "The microphone", "mic2": "The second microphone",
                        "card": "The capture card's sound"}[key]
                self.notice.emit(tr("{what} can't be recorded: {err}", what=what, err=err), "warn", "")
            if cap is not None:
                fmt, ff = (cap.rate, cap.channels, cap.bits, cap.is_float, cap.align), cap.ffmpeg_format
            elif key in carry:
                fmt, ff = carry[key]
            else:
                continue
            rate, channels = fmt[0], fmt[1]
            sound[key] = (fmt, ff)
            pipe = Pipe(f"egrec-{os.getpid()}-{int(t0_qpc * 1000)}-{key}")
            feeds.append(Feed(self.hub, key, pipe, t0_qpc, fmt, s, self._mic_gate_state if key == "mic" else None))
            inputs += ["-thread_queue_size", "4096", "-f", ff, "-ar", str(rate), "-ac", str(channels), "-i", pipe.name]
            chain = []
            if channels == 1:
                chain.append("pan=stereo|c0=c0|c1=c0")
            elif channels > 2:
                chain.append("aformat=channel_layouts=stereo")
            if key == "mic":
                chain += edits.voice_filters(s)         # noise out, gate, evened out, tone (Settings › Sound)
            elif key == "mic2":
                chain += edits.voice_filters(s, gate=False)
            chain.append("aresample=48000")
            graph.append(f"[{idx}:a]{','.join(chain)}[{key}]")
            labels.append(key)
            idx += 1
        # the game's and chosen programs' own sound: a track each, there from the start (silent while the program isn't
        # running or playing; it's picked up when it starts)
        own = _own_tracks(s)
        own_labels = []
        for n, (key, title) in enumerate(own):
            label = f"own{n}"
            pipe = Pipe(f"egrec-{os.getpid()}-{int(t0_qpc * 1000)}-{label}")
            feeds.append(Feed(self.hub, key, pipe, t0_qpc, audio.APP_FORMAT, s))
            inputs += ["-thread_queue_size", "4096", "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", pipe.name]
            graph.append(f"[{idx}:a]anull[{label}]")
            own_labels.append((label, title))
            idx += 1
        # the picture (after the sound, so a camera's input comes after the sound's pipes)
        plan = self._video(fps, enc, codec, t0_wall, idx)
        if plan is None:
            for f in feeds:
                f.pipe.close()
            self._drop_person()
            return False
        codec = plan.codec
        inputs += plan.inputs
        sess = Session(folder, t0_qpc, t0_wall, source_name=plan.name, encoder=encoders.summary(enc, codec), size=plan.size,
                       game_window=self._game_window, selector=plan.selector, sel_inputs=plan.sel_inputs,
                       sel_map=plan.sel_map, screens=plan.screens, cam=plan.cam, fps=fps)
        sess.person, self._person_new = self._person_new, None
        if plan.selector:
            self._in_use = int(plan.sel_map.split()[0])
        maps = ["-map", "[v]"]
        titles = []
        sep = bool(s["separate_tracks"])
        lines, sound_maps = _mix_graph(labels, sep, bool(s["duck"]))
        graph += lines
        maps += sound_maps
        titles = _track_titles(labels, sep, [])
        for label, title in own_labels:
            maps += ["-map", f"[{label}]"]
            titles.append(title)
        sess.tracks = titles
        if any(k.startswith("slot:") for k, _ in own):
            sess.slot_base = len(titles) - slot_count(s)
        # The picture and the sound go in graphs of their own. In one graph FFmpeg asks the screen for a frame only while
        # it isn't waiting for sound, and the sound pipes arrive in ~85 ms packets, so the screen was grabbed in bursts
        # (measured: about 6 new pictures a second at 60 fps, short flashes lost). On its own, every frame is a fresh
        # grab. Commands sent while it runs (the screen in use) reach every graph.
        graphs = []
        for i, part in enumerate(plan.parts):           # every screen at once: a graph for each screen
            (folder / f"screen{i}.txt").write_text(part, encoding="utf-8")
            graphs += ["-/filter_complex", str(folder / f"screen{i}.txt")]
        (folder / "graph.txt").write_text(";\n".join(plan.graph), encoding="utf-8")
        graphs += ["-/filter_complex", str(folder / "graph.txt")]
        if graph:
            (folder / "sound.txt").write_text(";\n".join(graph), encoding="utf-8")
            graphs += ["-/filter_complex", str(folder / "sound.txt")]
        # Windows' 1 ms timer for FFmpeg. It never asks for one, so the screen grab's wait for a new picture (half a
        # frame) could run on to the next 15.6 ms tick: on a 240 Hz screen it often did, the grab came a frame late and
        # the frame before was recorded twice (measured: about 2 every 9 s; with the timer, none). egtimer.dll asks for
        # it from inside FFmpeg, loaded as a frei0r source whose few frames go nowhere (native/egtimer.c), and tells
        # Windows to keep honouring it: FFmpeg has no window, and Windows 11 drops the timer of an unseen process a few
        # seconds after it starts (asked for 240 grabs a second, 175 came in bursts; kept, 239 and no repeats).
        tick, tick_out = [], []
        sess.timer = not self._no_timer and (paths.bin_dir() / "egtimer.dll").is_file()
        if sess.timer:
            tick = ["-filter_complex", "frei0r_src=size=16x16:framerate=1:filter_name=egtimer:filter_params=0[tick]"]
            tick_out = ["-map", "[tick]", "-f", "null", "-"]
        meta = []
        for i, t in enumerate(titles):
            meta += [f"-metadata:s:a:{i}", f"title={t}", f"-disposition:a:{i}", "default" if i == 0 else "0"]
        # The pieces: MPEG-TS for H.264 and HEVC, a format made to be joined end to end, so a clip is read as one file in
        # one pass (Matroska pieces are each opened and a picture decoded, 33 ms a piece: 45 s took 1.7 s, now 0.18 s,
        # the same frames). AV1 can't go in MPEG-TS in this FFmpeg, and HDR keeps Matroska, which carries the HDR tags.
        adv = encoders.Advanced.of(s)
        sess.piece = max(SEGMENT, adv.key_s)
        # FLAC sound (Settings › Sound quality) can't go in MPEG-TS either
        ts = codec in ("h264", "hevc") and plan.frames != "hdr" and not s["audio_lossless"]
        piece_fmt, piece_ext = ("mpegts", "ts") if ts else ("matroska", "mkv")
        out_pattern = str(folder / f"seg_%06d.{piece_ext}")
        if s["replay_memory"]:
            # in memory: MPEG-TS pieces only (Matroska goes back to write its index at the end, which a pipe can't do)
            if not ts:
                self._tell_once("memory-format", tr("AV1, HDR and lossless sound are kept on the disk: instant replay "
                                                 "can keep only H.264 or HEVC in memory."), "info")
            else:
                server = mempieces.PieceServer(folder, f"{int(t0_qpc * 1000)}", self.mem, self._mem_lock)
                if server.failed:
                    self.notice.emit(tr("Instant replay is kept on the disk: {failed}", failed=server.failed), "warn", "")
                else:
                    sess.server = server
                    out_pattern = server.pattern
                    server.start()
        sess.sound = sound
        # Desktop Duplication at a constant rate makes every frame, the screen changing or not (its dup_frames): no new
        # frames for a while means FFmpeg is stuck (_stalled). Not a window (no frames while it's minimized), a capture
        # card or a variable rate.
        every = [*plan.graph, *plan.parts]
        sess.steady = (not s["vfr"] and any("ddagrab=" in g for g in every)
                       and not any("gfxcapture=" in g for g in every))
        sess.form = (codec, sess.encoder, tuple(plan.size), fps, tuple(titles), quality, bool(s["vfr"]), plan.frames,
                     piece_ext, str(adv.bframes), bool(s["audio_lossless"]))
        # FFmpeg's progress, every second, for the frames written (a warning when the encoder can't keep up)
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
                "-stats_period", "1", *plan.pre, *inputs,
                *graphs, *tick, *maps,
                *encoders.video_args(enc, codec, quality, fps, bool(s["vfr"]), plan.frames == "hdr", adv),
                *encoders.colour_args(enc, plan.frames),
                *((["-c:a", "flac"] if s["audio_lossless"] else ["-c:a", "aac", "-b:a", f"{int(s['audio_bitrate'])}k"])
                  if titles else []), *meta,
                "-max_muxing_queue_size", "4096",
                "-f", "segment", "-segment_time", str(SEGMENT), "-segment_format", piece_fmt, "-reset_timestamps", "0",
                "-segment_list", str(folder / "list.csv"), "-segment_list_type", "csv", "-segment_list_flags", "+live",
                out_pattern, *tick_out]
        (folder / "command.txt").write_text(subprocess.list2cmdline(args), encoding="utf-8")
        env = dict(os.environ, FREI0R_PATH=str(paths.bin_dir()) + os.sep) if sess.timer else None
        for f in feeds:
            f.start()
        # a step above normal priority: a game that keeps every core busy can't hold a grab back (a grab that comes late is
        # a frame shown twice), and FFmpeg needs little of the processor, so the game loses next to nothing (measured with
        # every core busy: picture in picture showed 18-36 frames twice in 10 s instead of 81-199, and once recorded
        # nothing; one screen none either way, with fewer late grabs; the load lost nothing). A higher place on the
        # graphics card too (D3DKMTSetProcessSchedulingPriorityClass, high) changed nothing with a game holding the card
        # back, so it isn't asked for.
        above_normal = 0x00008000 if os.name == "nt" else 0         # ABOVE_NORMAL_PRIORITY_CLASS
        try:
            sess.proc = children.adopt(subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                        stderr=subprocess.PIPE, creationflags=paths.no_window() | above_normal,
                                                        env=env))
        except OSError as e:
            for f in feeds:
                f.stop()
            if sess.person is not None:
                sess.person.stop()
            self.notice.emit(tr("FFmpeg couldn't be started: {e}", e=e), "bad", "")
            return False
        sess.feeds = feeds
        sess.started = time.monotonic()
        if plan.covers and covers.start(self._cover_progs, plan.covers):
            sess.covers = plan.covers
            self._covers_sess = sess
        threading.Thread(target=self._read_errors, args=(sess,), daemon=True).start()
        threading.Thread(target=self._read_progress, args=(sess,), daemon=True).start()
        self.session = sess
        gone = [e for e in self._earlier if e.form != sess.form]
        if gone and self._pending_clips:
            # clips asked for while capture started again: what they hold is in the pieces about to be let go
            for c in list(self._pending_clips):
                self._pending_clips.remove(c)
                self._save_clip_now(gone[-1], c, gone)
        self._drop_earlier(lambda e: e.form != sess.form)        # another kind of pieces: the replay starts over
        self._poll.start()
        self._audio_timer.start()
        self._sessions_timer.start()
        self._ptt_update()
        return True

    def _read_errors(self, sess: Session):
        log = _Log(sess.folder / "ffmpeg.log")
        try:
            for line in iter(sess.proc.stderr.readline, b""):
                text = line.decode("utf-8", "replace").rstrip()
                if not text.strip() or text.startswith(("Enter command:", "Command reply")):
                    continue                    # the screen selector being switched (see _follow_screen)
                sess.stderr.append(text)
                log.add(f"{time.perf_counter() - sess.t0_qpc:9.3f}  {text}\n")
        finally:
            log.flush()

    @staticmethod
    def _read_progress(sess: Session):
        """FFmpeg's progress lines (key=value, a block a second): the frames written so far."""
        for line in iter(sess.proc.stdout.readline, b""):
            if line.startswith(b"frame="):
                try:
                    n, now = int(line[6:].strip() or 0), time.perf_counter()
                    if n != sess.frames:
                        sess.moved_at = now
                    sess.frames, sess.frames_at = n, now
                except ValueError:
                    pass

    def _stalled(self, sess: Session) -> bool:
        """FFmpeg that stopped working without ending: it said nothing for QUIET seconds, or its screen grab, which
        always makes frames, made none for STALL seconds (an encoder stuck in the graphics driver, as AMD's has been
        seen to after hours of recording; a camera unplugged, which the picture waits for). Instant replay would go on
        looking fine while nothing new went into it, and a clip would be of minutes before. It's stopped, and started
        again as after any other stop."""
        now = time.perf_counter()
        quiet = now - max(sess.frames_at, sess.t0_qpc)
        stuck = sess.steady and sess.frames > 0 and now - sess.moved_at >= STALL
        if quiet < QUIET and not stuck:
            return False
        sess.stalled = True
        crashlog.write(f"FFmpeg stopped working ({'no new frames' if stuck else 'no progress'} for "
                       f"{now - (sess.moved_at if stuck else max(sess.frames_at, sess.t0_qpc)):.0f} s, "
                       f"{sess.frames} frames): stopped")
        sess.proc.kill()
        return True

    def _check_frames(self, sess: Session):
        """Whether the encoder keeps up: frames written against the frame rate (a constant one; a variable one makes a
        frame only when the picture changes). Behind by more than BEHIND seconds, and more so than 10 s before: the
        screen is grabbed late and frames are shown twice. Said once a capture; the Capture page shows it meanwhile."""
        fps = sess.form[3] if sess.form else 0
        if not fps or self.s["vfr"] or not sess.frames_at:
            return
        short = (sess.frames_at - sess.t0_qpc) * fps - sess.frames
        sess.behind.append((sess.frames_at, short))
        sess.behind = [b for b in sess.behind if b[0] > sess.frames_at - 15]
        least = min(b[1] for b in sess.behind)
        late = (short - least) / fps if len(sess.behind) > 8 else 0.0
        was = sess.late >= BEHIND
        sess.late = max(late, 0.0)
        if sess.late >= BEHIND and not was:
            self.stateChanged.emit()
            if not sess.late_said:
                sess.late_said = True
                self.notice.emit(tr("Frames are being lost: the encoder can't keep up, so the picture stutters. Try a "
                                 "lower frame rate or size, or a quicker setting in Settings › Video › Advanced "
                                 "encoding."), "warn", "")
        elif was and sess.late < BEHIND:
            self.stateChanged.emit()

    def mem_used(self) -> int:
        """Bytes of instant replay kept in memory."""
        return sum(len(v) for v in list(self.mem.values()))

    def _mem_trim(self, sess: Session):
        """Instant replay in memory stays under the size chosen: the oldest pieces go first (not those a save needs)."""
        try:
            cap = max(1, min(4, float(self.s["replay_memory_gb"]))) * 1024 ** 3
        except (TypeError, ValueError):
            cap = 2 * 1024 ** 3
        total = self.mem_used()
        trimmed = False
        for e in [*self._earlier, sess]:
            while e.segments and total > cap:
                g = e.segments[0]
                key = str(g.folder / g.name)
                if key in self._pinned or key not in self.mem:
                    break
                e.segments.pop(0)
                with self._mem_lock:
                    total -= len(self.mem.pop(key, b""))
                trimmed = True
        if trimmed != self.mem_trimmed and (trimmed or total < cap * 0.9):
            self.mem_trimmed = trimmed
            self.stateChanged.emit()

    def mb_a_minute(self) -> float | None:
        """What the capture running now writes, in MB a minute (its last minute of pieces); None before there's enough."""
        sess = self.session
        segs = [g for g in (sess.segments[-60:] if sess else []) if g.size]
        secs = sum(g.end - g.start for g in segs)
        return sum(g.size for g in segs) / 1e6 / secs * 60 if secs >= 5 else None

    def frames_note(self) -> str:
        """For the Capture page: "" while the encoder keeps up."""
        sess = self.session
        if sess is None or sess.late < BEHIND:
            return ""
        return tr("Frames are being lost: the encoder is {late:.1f} s behind", late=sess.late)

    def _log_feeds(self, sess: Session):
        """Every few seconds: how each sound feed keeps time (for finding faults afterwards)."""
        t = time.perf_counter() - sess.t0_qpc
        parts = [f"{f.key}: written {f.pos / f.rate:.3f} s, silence put in {f.padded / f.rate:.3f} s, "
                 f"dropped {f.dropped / f.rate:.3f} s, gaps {f.gaps}, cuts {f.cuts}" for f in sess.feeds]
        if sess.feeds_log is None:
            sess.feeds_log = _Log(sess.folder / "feeds.log")
        sess.feeds_log.add(f"{t:9.3f}  " + " | ".join(parts) + "\n")

    def _stop_session(self, then=None):
        """Ends FFmpeg (it finishes the last piece) on a worker thread; then(session) runs on the GUI thread after."""
        sess = self.session
        if sess is None:
            if then:
                then(None)
            return
        self.session = None
        self._poll.stop()
        self._ptt_update()

        def work():
            try:
                if sess.proc and sess.proc.poll() is None:
                    try:
                        sess.proc.stdin.write(b"q")
                        sess.proc.stdin.flush()
                    except OSError:
                        pass
                    try:
                        sess.proc.wait(8)
                    except subprocess.TimeoutExpired:
                        sess.proc.kill()
            finally:
                for f in sess.feeds:
                    f.stop()
                if sess.person is not None:
                    sess.person.stop()
                if sess.server is not None:
                    sess.server.stop()                  # the last piece read in full
                self._read_list(sess)
                self._done.emit(lambda: self._session_ended(sess, then))

        threading.Thread(target=work, daemon=True).start()

    def _session_ended(self, sess: Session, then):
        self._covers_end(sess)
        self.hub.capturing = self.session is not None
        self.hub.ensure(self._audio_needed())
        if not self._audio_needed():
            self._audio_timer.stop()
        if then:
            then(sess)
        else:
            self._remove_folder(sess.folder)
        self.stateChanged.emit()

    def _let_go(self, sess: Session, keep_from: float):
        """Deletes a capture's pieces that end before keep_from (its own time), unless a join still needs them."""
        while (sess.segments and sess.segments[0].end < keep_from
               and str(sess.folder / sess.segments[0].name) not in self._pinned):
            seg = sess.segments.pop(0)
            if self.mem.pop(str(sess.folder / seg.name), None) is not None:
                continue
            try:
                os.remove(sess.folder / seg.name)
            except OSError:
                pass

    @staticmethod
    def _paths(segs: list[Segment]) -> list[str]:
        return [str(g.folder / g.name) for g in segs]

    def _pin(self, keys: list[str]):
        self._pinned.update(keys)

    def _unpin(self, keys: list[str]):
        self._pinned.subtract(keys)
        for k in set(keys):
            if self._pinned[k] <= 0:
                del self._pinned[k]

    def _keep(self, sess: Session | None):
        """A capture that ended while instant replay goes on (a setting changed, a game came or went, FFmpeg stopped):
        its pieces stay in the replay, and a clip joins them to the next capture's, with a cut where it started again.
        Not when the next capture makes another kind of pieces (size, frame rate, codec, quality, sound tracks): those
        can't be joined in one file, and the replay starts over."""
        if sess is None:
            return
        cur = self.session
        if (self.replay_active or self.replay_starting) and sess.segments and (cur is None or cur.form == sess.form):
            self._earlier.append(sess)
        else:
            self._remove_folder(sess.folder)

    def _drop_earlier(self, which=None):
        """Lets go of earlier captures' pieces (which(session) -> True for those to go; all without it)."""
        for e in [e for e in self._earlier if which is None or which(e)]:
            self._earlier.remove(e)
            self._remove_folder(e.folder)

    def _hold(self, folder: Path, n: int):
        """A session's folder is kept while joins (n > 0 adds one, n < 0 lets one go) still need its pieces."""
        left = self._folder_jobs.get(folder, 0) + n
        if left > 0:
            self._folder_jobs[folder] = left
        else:
            self._folder_jobs.pop(folder, None)

    def _stop_if_idle(self):
        """Instant replay was turned off while a clip or a recording still needed the capture: it ends once they have
        what they need (and so do earlier captures' pieces)."""
        if self.replay_active or self.replay_starting or self.recording or self._pending_clips or self._rec_waiting:
            return
        if self.session is not None:
            self._stop_session()
        self._drop_earlier()
        self._carry_sound = None

    def _remove_folder(self, folder: Path):
        """A session's pieces, once no clip waiting to be joined needs them."""
        if self._folder_jobs.get(folder):
            QTimer.singleShot(500, lambda: self._remove_folder(folder))
            return
        if self.mem:
            inside = str(folder) + os.sep
            with self._mem_lock:
                for k in [k for k in self.mem if k.startswith(inside)]:
                    del self.mem[k]
        shutil.rmtree(folder, ignore_errors=True)

    def _read_list(self, sess: Session):
        p = sess.folder / "list.csv"
        try:
            with open(p, "r", encoding="utf-8") as f:
                f.seek(sess.list_pos)
                text = f.read()
        except OSError:
            return
        if not text.endswith("\n"):
            text = text[:text.rfind("\n") + 1]
        sess.list_pos += len(text.encode("utf-8"))
        text, sess.backlog = sess.backlog + text, ""
        lines = text.splitlines()
        for n, line in enumerate(lines):
            parts = line.split(",")
            if len(parts) >= 3:
                try:
                    seg = Segment(parts[0], float(parts[1]), float(parts[2]), folder=sess.folder, t0=sess.t0_qpc)
                    if sess.server is not None:
                        data = self.mem.get(str(sess.folder / seg.name))
                        if data is None:
                            try:                        # a recording's piece, written to the disk
                                seg.size = (sess.folder / seg.name).stat().st_size
                            except OSError:             # listed, but not all read from its pipe yet
                                sess.backlog = "".join(x + "\n" for x in lines[n:])
                                break
                        else:
                            seg.size = len(data)
                    else:
                        try:
                            seg.size = (sess.folder / seg.name).stat().st_size
                        except OSError:
                            pass
                    sess.segments.append(seg)
                except ValueError:
                    pass

    # ---------------------------------------------------------------- every quarter second while a session runs
    def _tick(self):
        sess = self.session
        if sess is None:
            return
        now, asleep = time.perf_counter(), asleep_so_far()
        last, self._tick_at = self._tick_at, (now, asleep)
        if (last and last[0] >= sess.t0_qpc and sess.slept_at is None and asleep - last[1] > 1.0
                and now - last[0] - (asleep - last[1]) < 5.0):
            # The PC slept, and the clock every capture keeps time by went on (it counts sleep). FFmpeg would fill
            # the time asleep with its last picture, as fast as it can, and the sound with silence: hours of it, a
            # busy processor and drive after waking. It's stopped at once; what it made after the last look before
            # the sleep is left out (_crashed), and capture starts again once the desktop is back (_screen_check).
            sess.slept_at = last[0] - sess.t0_qpc
            crashlog.write(f"The PC slept for {asleep - last[1]:.0f} s: capture stops, and starts again after it")
            sess.proc.kill()
            return
        if sess.proc.poll() is not None:
            self._crashed(sess)
            return
        self._read_list(sess)
        sess.ticks += 1
        if sess.ticks % 4 == 0:
            if self._stalled(sess):
                return                                  # _crashed at the next tick
            self._check_frames(sess)
            if self.mem:
                self._mem_trim(sess)
            if self.recording and not self.paused:
                self._split_check(sess)
        if self.recording and sess.server is not None:
            self._spill(sess, 4)
        if sess.ticks % 80 == 0 and self.recording:
            self._rec_note()                            # every 20 s: the programs heard and markers so far
        if sess.ticks % 20 == 0:
            self._log_feeds(sess)
            # what was in the programs' tracks: kept as long as the replay, a recording or one being saved reaches back
            keep = time.perf_counter() - float(self.s["replay_seconds"]) - sess.piece * 3 - 30
            if self.recording:
                keep = min(keep, sess.t0_qpc + self._rec_from - 30)
            for w in self._rec_waiting:
                keep = min(keep, w["sess"].t0_qpc + w["from"] - 30)
            self.hub.prune(keep)
        if sess.ticks % 8 == 0 and self._follow_game(sess):
            return
        if sess.selector:
            self._follow_screen(sess)
        if sess.person is not None and sess.person.failed and not self._person_failed:
            self._person_failed = True                  # the camera as it is, until its settings change
            self.notice.emit(tr("The camera's background couldn't be taken out, so it's shown as it is: {failed}", failed=sess.person.failed), "warn", "")
            if not self.recording:
                self._restart()
            return
        if self.s["source"] == "card" and not sess.cam and not sess.segments and time.monotonic() - sess.started > 8:
            self.notice.emit(tr("The capture card gave no picture. Is the console on, and is another program using the "
                             "card?"), "warn", "")
            self.replay_active = False                  # not started again and again: the card is looked at first
            sess.proc.kill()
            return
        if sess.cam and not sess.segments and time.monotonic() - sess.started > 8:
            # FFmpeg waits for the camera's first picture: one that never comes holds everything up
            self._cam_failed = sess.cam
            self.notice.emit(tr("The camera “{cam}” gave no picture, so it's left out. Is another program using it?", cam=sess.cam),
                             "warn", "")
            sess.proc.kill()
            return
        if self.replay_starting and sess.segments:
            self.replay_starting = False
            self._restart_tries = 0
            self.stateChanged.emit()
        # clips waiting for their last piece
        if self._pending_clips:
            latest = sess.t0_qpc + sess.segments[-1].end if sess.segments else 0.0
            for c in list(self._pending_clips):
                if latest >= c["at"] - 0.05 or time.monotonic() - c["asked"] > sess.piece * 2.5:
                    self._pending_clips.remove(c)
                    self._save_clip_now(sess, c)
            if not self._pending_clips:
                if self._apply_later and not self.recording and not self._rec_waiting:
                    self._restart()                     # a change that waited for the clips
                    return
                self._stop_if_idle()
                if self.session is not sess:
                    return
        # the replay keeps its length (with the pieces of captures before this one); a recording keeps everything since
        # it started
        if sess.segments:
            last = sess.segments[-1].end
            replay_from = last - int(self.s["replay_seconds"]) - sess.piece * 2 if self.replay_active else last
            self._let_go(sess, min(replay_from, self._rec_from - sess.piece) if self.recording else replay_from)
            for e in list(self._earlier):
                self._let_go(e, sess.t0_qpc + replay_from - e.t0_qpc)
                if not e.segments:
                    self._earlier.remove(e)
                    self._remove_folder(e.folder)
        if self.recording and free_space(sess.folder) < 1024 ** 3:
            self.notice.emit(tr("The drive is almost full, so the recording was stopped."), "bad", "")
            self.stop_recording()

    def _follow_game(self, sess: Session) -> bool:
        """Leave out overlays: when a game fills the captured screen, its own window is captured instead (and the screen
        again when it's gone). The replay starts again then; a recording keeps what it captures until it ends."""
        s = self.s
        if not s["game_only"] or s["source"] != "screen" or self.recording or self._pending_clips or self.busy_text:
            return False
        mons = sources.monitors()
        if not mons:
            return False
        m = mons[min(int(s["monitor"]), len(mons) - 1)]
        game = self._overlay_free_window(m)
        if game == sess.game_window:
            return False
        self._game_window = game
        self._restart()
        return True

    def _encoder_error(self, err: str) -> bool:
        """Whether FFmpeg's last words are about the video encoder ("[hevc_nvenc @ …] OpenEncodeSessionEx failed",
        "Error while opening encoder"), not the capture, a camera or a pipe."""
        low = err.lower()
        name = self.encoder.codecs.get(self.codec, "")
        return bool(name and name in low) or any(w in low for w in ("encoder", "nvenc", "encodeapi", "_amf", "_qsv",
                                                                    "mfx"))

    def _crashed(self, sess: Session):
        err = "\n".join(list(sess.stderr)[-6:]) or tr("FFmpeg stopped.")
        if sess.stalled:
            err = "\n".join([*list(sess.stderr)[-5:], tr("FFmpeg stopped responding.")])
        quick = time.monotonic() - sess.started < 5
        was_recording = self.recording
        gone = self._screen_gone(sess, err)
        carry = None                                    # a recording that goes on after the screen is back
        crashlog.write(f"FFmpeg stopped after {time.monotonic() - sess.started:.0f} s "
                       f"({'recording' if was_recording else 'instant replay'}, {sess.source_name}, {sess.encoder}):\n"
                       + "\n".join("    " + line for line in err.splitlines()))
        self.session = None
        self.hub.capturing = False
        self._poll.stop()
        self._covers_end(sess)
        for f in sess.feeds:
            f.stop()
        if sess.person is not None:
            sess.person.stop()
        if sess.server is not None:
            sess.server.stop()
        self._read_list(sess)
        if sess.slept_at is not None:
            # after the sleep, FFmpeg made the last picture over and over (and the piece it was in has some of it)
            sess.segments = [g for g in sess.segments if g.end <= sess.slept_at]
        if was_recording:
            self.recording = False
            end = sess.segments[-1].end if sess.segments else 0
            if self.paused:
                self._pauses[-1][1] = end
            if gone:
                part = max(0.0, end - self._rec_from) - sum(max(0.0, b - a) for a, b in self._pauses)
                carry = {"sound_only": self.rec_sound_only, "part": self.rec_part, "before": self._rec_before + part,
                         "game": tuple(self._rec_game), "wall": self._rec_wall, "paused": self.paused,
                         "started": self.record_started, "stop_at": self.timer_stop_at}
                self.timer_stop_at = 0.0
            self.paused = False
            mark, self._rec_mark = self._rec_mark, None
            self._save_recording(sess, self._rec_from, end, [tuple(p) for p in self._pauses], self.rec_sound_only,
                                 mark, tuple(self._rec_game))
        elif self.replay_active:
            self._carry_sound = dict(sess.sound)
            self._keep(sess)                            # what the replay held stays (it starts again below)
        else:
            self._remove_folder(sess.folder)
        detail = err.splitlines()[-1] if err else ""
        if gone and (self.replay_active or carry):
            self._wait_for_screen(carry)
            self.stateChanged.emit()
            return
        if sess.timer and quick and ("frei0r" in err or "egtimer" in err):
            self._no_timer = True               # record without the fine timer rather than not at all
            if self.replay_active:
                self.replay_active = False
                QTimer.singleShot(300, self.start_replay)
            self.stateChanged.emit()
            return
        card = self.s["card_device"] if self.s["source"] == "card" else ""
        if card and card in err and not (sess.cam and sess.cam in err):
            self.notice.emit(tr("The capture card “{card}” couldn't be opened. Is another program using it? Its picture setting may not suit it either (Settings › Capture card). ({detail})", card=card, detail=detail), "bad", "")
            self.replay_active = False
            self.stateChanged.emit()
            return
        if sess.cam and not self._cam_failed and ("dshow" in err or "video=" in err or sess.cam in err):
            self._cam_failed = sess.cam
            self.notice.emit(tr("The camera “{cam}” couldn't be opened, so it's left out. Is another program using it?", cam=sess.cam), "warn", "")
            if self.replay_active:
                self.replay_active = False
                QTimer.singleShot(300, self.start_replay)
            self.stateChanged.emit()
            return
        if sess.cam and self._cam_failed == sess.cam and self.replay_active:
            self.replay_active = False
            QTimer.singleShot(300, self.start_replay)
            self.stateChanged.emit()
            return
        if self.replay_active and self._restart_tries < 2:
            self._restart_tries += 1
            moved = ""
            if self.s["encoder"] == "auto" and self.encoder.gpu and self._encoder_error(err):
                # the graphics card's encoder didn't start that format: another of the card's next time (the processor
                # only when none of them does), until Hindsight starts again. A stop that isn't the encoder's (the
                # capture, a camera) leaves the encoder as it is.
                was, fmt = self.encoder, self.codec
                was.failed.add(fmt)
                enc, codec = encoders.choose("auto", self.s["codec"])
                names = encoders.CODEC_NAMES
                moved = (tr("{name} couldn't make {fmt} just now, so instant replay uses {fmt2} until Hindsight is "
                            "started again.", name=was.name, fmt=names[fmt], fmt2=names[codec]) if enc.gpu else
                         tr("The graphics card couldn't make the video just now, so the processor does until Hindsight "
                            "is started again. It takes time from games."))
                crashlog.write(f"Encoder {was.key} {fmt} failed; instant replay goes on with {enc.key} {codec}")
            self.notice.emit(moved or tr("Capture stopped and is starting again. ({detail})", detail=detail), "warn", "")
            self.replay_active = False
            QTimer.singleShot(1500, self.start_replay)
        else:
            self.replay_active = self.replay_starting = False
            self._stop_if_idle()
            self.notice.emit(tr("Capture stopped: {detail}", detail=detail), "bad", "")
        self.stateChanged.emit()

    # ---------------------------------------------------------------- the screen taken away, and given back
    def _screen_gone(self, sess: Session, err: str) -> bool:
        """Whether FFmpeg stopped because Windows took the screen away: the PC slept, the secure desktop is shown (a
        permission prompt, the lock or sign-in screen, Ctrl+Alt+Del: nothing can capture it), or the screen grab lost
        the screen and can't get it back (SCREEN_LOST). Then capture waits for it and starts again without counting
        as a failure. While the screen is there, at most 5 such losses in 2 minutes: one that keeps happening is a
        failure after all."""
        if sess.slept_at is not None or not sources.desktop_ready():
            return True
        e = err.lower()
        if not any(k in e for k in SCREEN_LOST):
            return False
        now = time.monotonic()
        self._screen_lost = [t for t in self._screen_lost if now - t < 120] + [now]
        return len(self._screen_lost) <= 5

    def _wait_for_screen(self, rec: dict | None):
        """Capture waits for the desktop (_screen_check). Instant replay shows as starting meanwhile, keeps what it
        had and a clip asked for waits for it; a recording was saved to here, and goes on in its next part."""
        replay = self.replay_active
        self.replay_active = False
        self.replay_starting = replay
        self._screen_wait = {"replay": replay, "rec": rec, "ready": 0}
        crashlog.write("Windows took the screen away: capture starts again once it's back"
                       + (" (and the recording goes on)" if rec else ""))
        self._screen_timer.start()

    def _screen_check(self):
        """Twice a second while capture waits for the screen: a second after the desktop is back, capture starts again,
        and the recording goes on in its next part."""
        w = self._screen_wait
        if w is not None and w["rec"] and (self.recording or (w["rec"]["stop_at"] and
                                                             time.monotonic() >= w["rec"]["stop_at"])):
            w["rec"] = None                     # another recording was started meanwhile, or its timer ran out
        replay = w is not None and w["replay"] and self.replay_starting and not self.replay_active
        if w is None or not (replay or w["rec"]):
            self._screen_wait = None            # instant replay was turned off meanwhile
            self._screen_timer.stop()
            return
        if self.session is None:
            if not sources.desktop_ready():
                w["ready"] = 0
                return
            w["ready"] += 1
            if w["ready"] < 2:                  # Desktop Duplication may not have the screen yet just as it's back
                return
        self._screen_wait = None
        self._screen_timer.stop()
        if replay:
            self.replay_starting = False
            self.start_replay()
        if w["rec"] and not self.recording:
            self.start_recording(carry=w["rec"])

    # ---------------------------------------------------------------- instant replay
    def start_replay(self):
        if self.replay_active:
            return
        self.replay_starting = True
        self.stateChanged.emit()
        ok = self._start_session()
        self._carry_sound = None
        if not ok:
            self.replay_starting = False
            self._drop_earlier()
            if self._pending_clips:
                self._pending_clips.clear()
                self.busy_text = ""
                self.notice.emit(tr("The clip couldn't be saved: capture didn't start again."), "bad", "")
            self.stateChanged.emit()
            return
        self.replay_active = True
        self.stateChanged.emit()

    def stop_replay(self):
        if not self.replay_active and not self.replay_starting:
            return
        self.replay_active = self.replay_starting = False
        self._stop_if_idle()
        self.stateChanged.emit()

    def buffered_seconds(self) -> float:
        held = [*self._earlier, *((self._ending,) if self._ending else ()), *((self.session,) if self.session else ())]
        segs = [g for e in held for g in e.segments]
        if not segs:
            return 0.0
        return min(sum(g.end - g.start for g in segs), float(self.s["replay_seconds"]))

    def save_clip(self, seconds: float | None = None, after: int | None = None, auto: str = ""):
        """seconds: before now (instant replay's length if None); after: then this long after it (the setting if
        None); auto: what saved it ("loud"), kept in its sidecar."""
        sess = self.session
        restarting = self.replay_starting and bool(self._earlier or self._ending)  # capture starts again: the clip waits
        if not (self.replay_active and sess is not None) and not restarting:
            self.notice.emit(tr("Instant replay is off, so there's nothing to save. Turn it on first."), "info", "")
            return
        fg = sources.foreground()
        title = (sess or self._ending or self._earlier[-1]).source_name
        if self.s["source"] in ("screen", "region") and fg and fg.title and os.getpid() != _pid_of(fg.hwnd):
            title = fg.title
        try:
            after = max(0, min(60, int(self.s["save_after_s"] if after is None else after)))  # what happens next too
        except (TypeError, ValueError):
            after = 0
        want = min(float(seconds or self.s["replay_seconds"]), float(self.s["replay_seconds"]))
        game, game_exe = self.game_now()
        self._pending_clips.append({"at": time.perf_counter() + after, "want": want + after,
                                    "asked": time.monotonic() + after, "title": title, "exe": fg.exe if fg else "",
                                    "game": game, "game_exe": game_exe, "auto": auto})
        if auto == "loud":
            self.notice.emit(trn("That was loud: saving a clip of it in {n} second",
                                 "That was loud: saving a clip of it in {n} seconds", after) if after
                             else tr("That was loud: saving a clip of it"), "info", "")
        elif after:
            self.notice.emit(tr("Saving the clip in {after} seconds, with what happens next", after=after), "info", "")
        self.busy_text = tr("Saving clip…")
        self.stateChanged.emit()

    def _save_clip_now(self, sess: Session, c: dict, among: list[Session] | None = None):
        """A clip of the replay up to c["at"], from the pieces of `among` (the earlier captures and this one without
        it)."""
        among = among or [*self._earlier, sess]
        lo, hi = c["at"] - c["want"], c["at"] + sess.piece              # on time.perf_counter()'s clock
        pool = sorted((g for e in among for g in e.segments), key=lambda g: g.t0 + g.start)
        segs = [g for g in pool if g.t0 + g.end > lo and g.t0 + g.start < hi]
        if segs:
            sess = next((e for e in among if e.folder == segs[-1].folder), sess)
        if not segs:
            self.notice.emit(tr("There's nothing in the replay yet."), "info", "")
            self.busy_text = ""
            return
        out_dir = self.s.output_folder() / "Clips"
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = "mkv" if self.s["container"] == "mkv" else "mp4"
        stamp = time.strftime("%Y-%m-%d %H-%M-%S")
        out = unique(out_dir / f"{safe_name(c['title'])} {stamp}.{ext}", self._claimed)
        markers = _placed(segs, [m for e in among for m in e.markers])
        self._join(sess, segs, out, "clip", {"title": c["title"], "exe": c["exe"], "markers": markers, "tracks": sess.tracks,
                                             "encoder": sess.encoder, "game": c.get("game", ""),
                                             "game_exe": c.get("game_exe", ""),
                                             **({"auto": c["auto"]} if c.get("auto") else {})})

    def inputs_keep_from(self) -> float | None:
        """The command history keeps everything from a recording's start (on time.perf_counter()'s clock)."""
        sess = self.session
        return sess.t0_qpc + self._rec_from - 1.0 if self.recording and sess is not None else None

    @staticmethod
    def _write_sidecar(out: Path, kind: str, meta: dict, segs: list[Segment]):
        """Markers, track names and when it was made, beside the file (hidden), for the clips page; the controller's
        changes in a file of their own (.inputs: the clips page never has to read them)."""
        meta.pop("keep", None)
        inputs = meta.pop("_inputs", None)
        if inputs:
            from . import padlog
            padlog.write(str(out), inputs)
        meta["created"] = time.time()
        meta["kind"] = kind
        meta["duration"] = sum(g.end - g.start for g in segs)        # pieces left out (a pause) aren't in the file
        try:
            Path(str(out) + ".json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
            _hide(Path(str(out) + ".json"))
        except OSError:
            pass

    def _clip_tracks(self, sess: Session, segs: list[Segment], meta: dict):
        """The sound tracks a clip or recording keeps: all, but of the programs' tracks only those with a program heard
        in it, named after it ("Spotify", or "Spotify and Discord" if one followed the other). Sets meta's "tracks",
        "programs" (for each track the program files in it, for the clip editor) and "keep" (the tracks kept, by
        number)."""
        meta["tracks"] = list(sess.tracks)
        if sess.slot_base < 0 or not segs:
            return
        found = sess.found if sess.found is not None else \
            self.hub.programs_in(segs[0].t0 + segs[0].start, segs[-1].t0 + segs[-1].end)
        titles, keep, progs = [], [], []
        for n, title in enumerate(sess.tracks):
            slot = n - sess.slot_base
            exes = []
            if 0 <= slot < PROGRAM_SLOTS:
                if slot not in found:
                    continue
                names, exes = found[slot]
                title = _and(names)
            titles.append(title)
            keep.append(n)
            progs.append([{"exe": e, "path": self.hub.paths.get(e.lower(), "")} for e in exes])
        meta.update(tracks=titles, keep=keep, programs=progs)

    def _join(self, sess: Session, segs: list[Segment], out: Path, kind: str, meta: dict, delete_after: bool = False):
        """Joins pieces into one file without encoding them again, then tells. One at a time, on a worker thread: a key
        pressed again and again queues its clips, and the drive writes one file at a time (each started its own
        FFmpeg before, and a few saves at once wrote several files, each twice, at the same moment)."""
        self._clip_tracks(sess, segs, meta)
        if self.inputs is not None and not meta.get("sound_only") and not meta.get("recovered"):
            try:
                placed = self.inputs.place(segs)
            except (OSError, ValueError, AttributeError):
                placed = None
            if placed:
                meta["_inputs"] = placed
        names = self._paths(segs)
        self._pin(names)
        self._claimed.add(out)
        self._joins_left += 1
        for folder in {g.folder for g in segs}:
            self._hold(folder, 1)
        blobs = {k: self.mem[k] for k in names if k in self.mem}
        if blobs:
            self._blobs[str(out)] = blobs
        self._jobs.put((sess, segs, out, kind, meta, delete_after, names))
        if self._joiner is None or not self._joiner.is_alive():
            self._joiner = threading.Thread(target=self._join_worker, daemon=True, name="joiner")
            self._joiner.start()

    def _join_worker(self):
        while True:
            job = self._jobs.get()
            try:
                self._join_one(*job)
            finally:
                self._jobs.task_done()

    def _join_one(self, sess: Session, segs: list[Segment], out: Path, kind: str, meta: dict, delete_after: bool,
                  names: list[str]):
        lst = sess.folder / f"join-{int(time.time() * 1000)}.txt"
        r, err = None, ""
        written = []                                    # pieces from memory, on the disk for this join only
        try:
            for k, data in self._blobs.pop(str(out), {}).items():
                if not os.path.exists(k):
                    with open(k, "wb") as fh:
                        fh.write(data)
                    written.append(k)
            # an MP4's index goes in front, in room kept for it, so the file is written once; if the room was too
            # small, the old way: written, then the index moved to the front (the whole file written again)
            for faststart in (False, True):
                args = self._join_command(sess, segs, out, meta, lst, faststart)
                try:
                    r = subprocess.run(args, capture_output=True, creationflags=paths.no_window(), timeout=3600)
                except (OSError, subprocess.TimeoutExpired):
                    r = None
                if (r is not None and r.returncode == 0) or out.suffix.lower() != ".mp4":
                    break
        except OSError as e:                                # the lists couldn't be written
            err = str(e)
        ok = r is not None and r.returncode == 0 and out.exists() and out.stat().st_size > 0
        if ok:
            self._write_sidecar(out, kind, meta, segs)
        elif r is not None:
            err = (r.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
        for p in [*sess.folder.glob(lst.stem + "*"), *written]:
            try:
                os.remove(p)
            except OSError:
                pass

        def back():
            self._unpin(names)
            self._claimed.discard(out)
            self._rec_note_done(self._marks.pop(str(out), None))
            for folder in {g.folder for g in segs}:
                self._hold(folder, -1)
            if delete_after:
                self._remove_folder(sess.folder)
            self._joins_left = max(0, self._joins_left - 1)
            if not self._joins_left and not self._pending_clips:
                self.busy_text = ""
            if ok:
                secs = meta["duration"]
                length = _length(secs)
                self.notice.emit(tr("Clip saved: {length}", length=length) if kind == "clip" else
                                 tr("Hindsight closed during a recording. What was recorded is saved: {length}",
                                    length=length) if meta.get("recovered") else
                                 tr("Sound recording saved: {length}", length=length) if meta.get("sound_only") else
                                 tr("Recording saved: {length}", length=length), "good", str(out))
                self.saved.emit(str(out), kind)
            else:
                self.notice.emit((tr("The clip couldn't be saved. {err}", err=err) if kind == "clip" else
                                  tr("The recording couldn't be saved. {err}", err=err)), "bad", "")
            self.stateChanged.emit()

        self._done.emit(back)

    def wait_for_joins(self, seconds: float = 60.0):
        """Quitting: lets the clips being joined finish (each takes a moment)."""
        end = time.monotonic() + seconds
        while self._jobs.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)

    @staticmethod
    def _join_command(sess: Session, segs: list[Segment], out: Path, meta: dict, lst: Path,
                      faststart: bool = False) -> list[str]:
        """The FFmpeg command that joins pieces into out without encoding them again (writes the lists it reads: lst,
        and lst-0, lst-1… beside it for the stretches of a recording with a pause)."""
        if all(g.name.endswith(".ts") for g in segs):
            # MPEG-TS pieces are one stream cut up: read end to end (concatf) they're one file with one clock, opened
            # and checked once
            parts = runs(segs)
            if len(parts) == 1:
                lst.write_text("".join((g.folder / g.name).as_posix() + "\n" for g in segs), encoding="utf-8")
                inp = ["-f", "mpegts", "-i", "concatf:" + lst.as_posix()]
            else:
                # a recording with a pause, or a clip from two captures: each stretch read end to end, the stretches
                # one after the other (each from its own start, so the paused time or the moment between isn't in it)
                lines = []
                for i, part in enumerate(parts):
                    pl = lst.with_name(f"{lst.stem}-{i}.txt")
                    pl.write_text("".join((g.folder / g.name).as_posix() + "\n" for g in part), encoding="utf-8")
                    lines.append(f"file {_quoted('concatf:' + pl.as_posix())}\n"
                                 f"duration {sum(g.end - g.start for g in part):.6f}\n")
                lst.write_text("".join(lines), encoding="utf-8")
                # the list's entries open with the list's own allowed ways of reading (file, crypto, data): concatf
                # has to be allowed by name
                inp = ["-protocol_whitelist", "file,crypto,data,concatf", "-f", "concat", "-safe", "0", "-i", str(lst)]
        else:
            # Matroska pieces (AV1, HDR). Each keeps the session's clock (that is what keeps sound and picture together),
            # and Matroska writes a piece's end time as its "duration". So the joiner is told where each piece starts
            # and how long it is: every packet then keeps its exact place, and nothing is cut at the joins (checked:
            # even frames, gapless audio).
            lst.write_text("".join(f"file {_quoted((g.folder / g.name).as_posix())}\ninpoint {g.start:.6f}\n"
                                   f"duration {g.end - g.start:.6f}\n" for g in segs), encoding="utf-8")
            inp = ["-f", "concat", "-safe", "0", "-i", str(lst)]
        keep = meta.get("keep")                       # the programs' tracks with nothing in it are left out
        if meta.get("sound_only"):                    # a recording of the sound only
            maps = ["-vn", "-map", "0:a"] if keep is None else ["-vn", *[x for n in keep for x in ("-map", f"0:a:{n}")]]
        else:
            maps = ["-map", "0"] if keep is None else ["-map", "0:v", *[x for n in keep for x in ("-map", f"0:a:{n}")]]
        tracks = meta.get("tracks") or sess.tracks
        args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *inp,
                *maps, "-c", "copy", "-metadata", f"title={meta.get('title', '')}", "-metadata", "comment=Hindsight"]
        for i, t in enumerate(tracks):                # names players show for each sound track
            args += [f"-metadata:s:a:{i}", f"title={t}", f"-metadata:s:a:{i}", f"handler_name={t}"]
        if out.suffix.lower() == ".m4a":
            args += ["-movflags", "+faststart"]
        if out.suffix.lower() == ".mp4":
            if sess.form and sess.form[0] == "hevc" and not meta.get("sound_only"):
                # HEVC marked as Apple's players need it (hvc1): with FFmpeg's hev1, iPhones, Macs and the chat apps
                # that use their player (Discord's) won't play it
                args += ["-tag:v", "hvc1"]
            if faststart:
                args += ["-movflags", "+faststart"]
            else:
                # the index in front, so players and sites can start before the end has come, in room kept for it
                # (it needed 144 KB for 45 s at 60 fps with four sound tracks; what's left over is marked free)
                secs = sum(g.end - g.start for g in segs)
                room = 262144 + int(secs * (max(int(sess.fps or 60), 30) * 24 + max(1, len(tracks)) * 600))
                args += ["-moov_size", str(room)]
        return args + [str(out)]

    # ---------------------------------------------------------------- recording
    def start_recording(self, sound_only: bool = False, carry: dict | None = None):
        """sound_only: kept as a sound file (M4A, or MKA with lossless sound), every track as recorded. carry: a
        recording that stopped when Windows took the screen away (_crashed), going on in its next part."""
        if self.recording or self.stopping:
            return
        if carry:
            sound_only = carry["sound_only"]
        if sound_only and not any(_source_on(self.s, k) for k in SOURCES):
            self.notice.emit(tr("There's no sound to record: PC sound and the microphone are off. Turn one on in "
                             "Settings › Sound."), "warn", "")
            return
        if not self._start_session():
            return
        sess = self.session
        self.rec_sound_only = sound_only
        self.rec_part = carry["part"] + 1 if carry else 1
        self._rec_before = carry["before"] if carry else 0.0      # the parts saved already (Settings › Recording in parts)
        self.recording = True
        self._rec_from = max(0.0, sess.now() - 0.2)
        self.paused = bool(carry and carry["paused"])
        self._pauses = [[self._rec_from, None]] if self.paused else []
        self.record_started = carry["started"] if carry else time.monotonic()
        # the game it's of, as it starts (it may close before it's saved)
        self._rec_game = tuple(carry["game"]) if carry else self.game_now()
        self._rec_wall = carry["wall"] if carry else time.time()
        self._rec_mark = sess.folder / f"recording-{int(self._rec_wall * 1000)}-1.json"
        if sess.server is not None:
            # instant replay in memory: a recording goes on the disk as it's made (in memory, a long one would lose
            # its start once the memory chosen is full, and a crash would lose all of it)
            sess.server.to_disk = True
            self._spill(sess)
        self._rec_note()
        if carry:
            self.timer_stop_at = carry["stop_at"]
            self._rec_timer_update()
            self.notice.emit(tr("Windows took the screen away for a moment (a permission prompt, the lock screen or "
                                "sleep), so the recording goes on as part {part}.", part=self.rec_part), "info", "")
        else:
            self.notice.emit(tr("Recording sound only") if sound_only else tr("Recording"), "info", "")
        self.stateChanged.emit()

    def _spill(self, sess: Session, last: int = 0):
        """Instant replay in memory, while recording: the recording's pieces that are still in memory (those made
        before it started, and listed late: only the last few are looked at then) are written to the disk."""
        if sess.server is None or not self.mem:
            return
        for g in sess.segments[-last:] if last else sess.segments:
            key = str(sess.folder / g.name)
            if g.end <= self._rec_from - sess.piece or key not in self.mem:
                continue
            try:
                part = key + ".part"
                with open(part, "wb") as fh:
                    fh.write(self.mem[key])
                os.replace(part, key)
            except OSError:
                continue
            with self._mem_lock:
                self.mem.pop(key, None)

    def _rec_note(self, to: float | None = None):
        """A note beside the recording's pieces, written again at each pause, part and every few seconds: if Hindsight
        closes before the recording is saved (a crash, the PC turned off), the next start saves it from them
        (recover_recordings). It goes once the recording is saved."""
        sess, path = self.session, getattr(self, "_rec_mark", None)
        if sess is None or path is None:
            return
        found = self.hub.programs_in(sess.t0_qpc + self._rec_from, time.perf_counter()) if sess.slot_base >= 0 else {}
        exes = {e.lower() for _, es in found.values() for e in es}
        data = {"from": self._rec_from, "to": to, "pauses": [list(p) for p in self._pauses],
                "sound_only": self.rec_sound_only, "game": list(self._rec_game),
                "started": time.time() - (sess.now() - self._rec_from),        # (this part's start)
                "title": sess.source_name, "encoder": sess.encoder, "tracks": list(sess.tracks),
                "slot_base": sess.slot_base, "fps": sess.fps, "flac": bool(sess.form and sess.form[-1]),
                "markers": [m - sess.t0_qpc for m in sess.markers if m - sess.t0_qpc >= self._rec_from - 1],
                "programs": {str(k): [list(n), list(e)] for k, (n, e) in found.items()},
                "paths": {e: self.hub.paths.get(e, "") for e in exes}}
        try:
            paths.save_text(path, json.dumps(data))     # forced to the disk: it's what a power cut leaves to recover
        except OSError:
            pass

    def _rec_note_done(self, path: Path | None):
        if path is not None:
            try:
                os.remove(path)
            except OSError:
                pass

    def stop_recording(self):
        if not self.recording:
            return
        self.timer_stop_at = 0.0                        # stopped (by the timer or not): its stop is done with
        self._rec_timer_update()
        sess = self.session
        self.recording = False
        if sess is None:
            return
        rec_from, rec_to = self._rec_from, sess.now()
        if self.paused:
            self._pauses[-1][1] = rec_to
        self.paused = False
        pauses = [tuple(p) for p in self._pauses]
        self.busy_text = tr("Saving recording…")
        self._rec_note(to=rec_to)
        mark, self._rec_mark = self._rec_mark, None
        if sess.server is not None:
            sess.server.to_disk = False
        game = tuple(self._rec_game)
        if self.replay_active:
            # the piece being written is waited for, then joined. Till then the capture isn't stopped or started
            # again (a setting changed, instant replay turned off), and its folder stays if FFmpeg stops: any of
            # those would take the recording's pieces with it
            job = {"sess": sess, "from": rec_from, "to": rec_to, "pauses": pauses, "sound_only": self.rec_sound_only,
                   "pins": self._paths([g for g in sess.segments if g.end > rec_from]), "mark": mark, "game": game}
            self._rec_waiting.append(job)
            self._hold(sess.folder, 1)
            self._pin(job["pins"])
            QTimer.singleShot(int((sess.piece + 0.4) * 1000), lambda: self._save_waiting(job))
        else:
            self.stopping = True
            only = self.rec_sound_only
            self._stop_session(lambda s: self._save_recording(s, rec_from, rec_to, pauses, only, mark, game))
        self.stateChanged.emit()

    def _save_waiting(self, job: dict):
        if not any(j is job for j in self._rec_waiting):
            return                                  # saved already (quitting)
        self._rec_waiting.remove(job)
        sess = job["sess"]
        if self.session is sess:
            self._read_list(sess)
        segs = _kept([g for g in sess.segments if g.end > job["from"] and g.start < job["to"]], job["pauses"])
        self._join_recording(sess, segs, delete_after=False, sound_only=job.get("sound_only", False),
                             mark=job.get("mark"), game=job.get("game"))
        self._hold(sess.folder, -1)
        self._unpin(job["pins"])
        if self._rec_waiting:
            return
        self._stop_if_idle()
        if self._apply_later and not self.recording:
            self._restart()                         # what was changed while recording

    def _save_recording(self, sess: Session, rec_from: float, rec_to: float, pauses=(), sound_only: bool = False,
                        mark: Path | None = None, game=None):
        self.stopping = False
        if sess is None:
            return
        segs = _kept([g for g in sess.segments if g.end > rec_from and g.start < rec_to + sess.piece], pauses)
        self._join_recording(sess, segs, delete_after=True, sound_only=sound_only, mark=mark, game=game)

    def _recording_file(self, sess: Session, sound_only: bool, when: float | None = None) -> Path:
        """Where a recording goes: Recordings, named after what was captured and when."""
        out_dir = self.s.output_folder() / "Recordings"
        out_dir.mkdir(parents=True, exist_ok=True)
        if sound_only:
            # FLAC can't go in M4A; Matroska sound holds it, with every track
            ext = "mka" if sess.form and sess.form[-1] else "m4a"
        else:
            ext = "mkv" if self.s["container"] == "mkv" else "mp4"
        stamp = time.strftime('%Y-%m-%d %H-%M-%S', time.localtime(when) if when else time.localtime())
        return unique(out_dir / f"{safe_name(sess.source_name)} {stamp}.{ext}", self._claimed)

    def _recording_meta(self, sess: Session, segs: list[Segment], sound_only: bool, game=None) -> dict:
        meta = {"title": sess.source_name, "markers": _placed(segs, sess.markers), "tracks": sess.tracks,
                "encoder": sess.encoder}
        game = tuple(game) if game else getattr(self, "_rec_game", ("", ""))
        if game and game[0]:
            meta["game"], meta["game_exe"] = game
        if sound_only:
            meta["sound_only"] = True
        return meta

    def _join_recording(self, sess: Session, segs: list[Segment], delete_after: bool, sound_only: bool = False,
                        mark: Path | None = None, game=None):
        if not segs:
            self.busy_text = ""
            self.notice.emit(tr("The recording was too short to keep."), "info", "")
            self._rec_note_done(mark)
            if delete_after:
                self._remove_folder(sess.folder)
            self.stateChanged.emit()
            return
        out = self._recording_file(sess, sound_only)
        meta = self._recording_meta(sess, segs, sound_only, game)
        if mark is not None:
            self._marks[str(out)] = mark                # its note goes once it's saved
        self._join(sess, segs, out, "recording", meta, delete_after=delete_after)

    # ---------------------------------------------------------------- after a crash
    def recover_recordings(self, root: Path):
        """Hindsight closed during a recording (a crash, the PC turned off), or before one was saved: its pieces are
        still in a capture folder of the last run, with the note _rec_note keeps. They're saved now as the recording
        would have been (named after when it ended), and the folder goes once that's done. Runs at the start,
        before the old capture folders are cleaned away; FFmpeg of the last run is stopped already."""
        try:
            folders = [Path(e.path) for e in os.scandir(root)
                       if e.is_dir(follow_symlinks=False) and re.fullmatch(r"s\d+", e.name)]
        except OSError:
            return
        for folder in folders:
            notes = sorted(folder.glob("recording-*.json"))
            if not notes:
                continue
            listed = _listed(folder)
            started = 0
            for note in notes:
                try:
                    d = json.loads(note.read_text(encoding="utf-8"))
                    rec_from, to = float(d["from"]), d.get("to")
                    pauses = [(float(a), None if b is None else float(b)) for a, b in d.get("pauses", [])]
                except (OSError, ValueError, KeyError, TypeError):
                    self._rec_note_done(note)
                    continue
                sess = Session(folder=folder, t0_qpc=0.0, t0_wall_us=0, source_name=str(d.get("title", "")),
                               encoder=str(d.get("encoder", "")), tracks=list(d.get("tracks", [])),
                               fps=int(d.get("fps") or 60), form=(bool(d.get("flac")),),
                               slot_base=int(d.get("slot_base", -1)), markers=[float(m) for m in d.get("markers", [])])
                sess.found = {int(k): (list(v[0]), list(v[1])) for k, v in d.get("programs", {}).items()}
                for e, p in d.get("paths", {}).items():
                    self.hub.paths.setdefault(e, p)
                piece = max((g.end - g.start for g in listed), default=SEGMENT)
                segs = _kept([g for g in listed if g.end > rec_from and (to is None or g.start < float(to) + piece)],
                             pauses)
                if not segs:
                    self._rec_note_done(note)
                    continue
                sound_only = bool(d.get("sound_only"))
                started = d.get("started")              # named as it would have been: when it ended
                out = self._recording_file(sess, sound_only, started + segs[-1].end - rec_from if started else None)
                meta = self._recording_meta(sess, segs, sound_only, d.get("game") or ("", ""))
                meta["recovered"] = True
                self._marks[str(out)] = note
                self._join(sess, segs, out, "recording", meta, delete_after=True)
                started += 1
            if not started:
                shutil.rmtree(folder, ignore_errors=True)

    def recorded_size_text(self) -> str:
        sess = self.session
        if not sess:
            return ""
        n = sum(g.size for g in _kept([g for g in sess.segments if g.end > self._rec_from], self._pauses))
        return size_text(n)

    def _split_check(self, sess: Session):
        """Settings › Recording in parts: past the time or size chosen, the part so far is saved as a file of its own
        and the recording goes on in the next, from the end of the last piece (nothing is lost or doubled between)."""
        rule = SPLITS.get(self.s["split"])
        if rule is None or not sess.segments:
            return
        boundary = sess.segments[-1].end
        part = [g for g in sess.segments if g.end > self._rec_from and g.start < boundary]
        if rule[0] == "time":
            over = boundary - self._rec_from >= rule[1]
        else:
            over = sum(g.size for g in part) >= rule[1]
        if not over or not part:
            return
        pauses = [tuple(p) for p in self._pauses]           # all ended: it isn't paused now
        self._rec_note(to=boundary)
        job = {"sess": sess, "from": self._rec_from, "to": boundary, "pauses": pauses, "sound_only": self.rec_sound_only,
               "pins": self._paths(part), "mark": self._rec_mark, "game": tuple(self._rec_game)}
        self._rec_waiting.append(job)
        self._hold(sess.folder, 1)
        self._pin(job["pins"])
        self._rec_before += boundary - self._rec_from - sum(b - a for a, b in pauses)
        self._rec_from = boundary
        self._pauses = []
        self.rec_part += 1
        self._rec_mark = sess.folder / f"recording-{int(self._rec_wall * 1000)}-{self.rec_part}.json"
        self._rec_note()
        self.notice.emit(tr("Part {value} of the recording is being saved; part {rec_part} goes on.", value=self.rec_part - 1, rec_part=self.rec_part),
                         "info", "")
        QTimer.singleShot(100, lambda: self._save_waiting(job))

    # ---------------------------------------------------------------- recording on a timer
    def record_for(self, seconds: float):
        """Records now (if it isn't already) and stops by itself after this long."""
        if not self.recording:
            self.start_recording()
            if not self.recording:
                return
        self.timer_stop_at = time.monotonic() + max(1.0, float(seconds))
        self._rec_timer_update()
        self.notice.emit(tr("Recording stops by itself at {strftime}", strftime=time.strftime('%H:%M', time.localtime(time.time() + seconds))),
                         "info", "")
        self.stateChanged.emit()

    def record_at(self, when: float, length: float = 0.0):
        """A recording that starts by itself at `when` (time.time()), for `length` seconds (0: until it's stopped)."""
        self.timer_start_at, self.timer_length = float(when), max(0.0, float(length))
        self._rec_timer_update()
        self.notice.emit(tr("Recording starts by itself at {strftime}", strftime=time.strftime('%H:%M', time.localtime(when))), "info", "")
        self.stateChanged.emit()

    def cancel_timer(self):
        self.timer_start_at = self.timer_length = self.timer_stop_at = 0.0
        self._rec_timer_update()
        self.stateChanged.emit()

    def timer_text(self) -> str:
        """"Stops at 21:30" / "Starts at 21:00, for 1 hour" / "" (no timer)."""
        hm = lambda t: time.strftime("%H:%M", time.localtime(t))        # noqa: E731
        if self.recording and self.timer_stop_at:
            return tr("Stops by itself at {hm}", hm=hm(time.time() + self.timer_stop_at - time.monotonic()))
        if self.timer_start_at:
            n = self.timer_length
            return tr("Starts by itself at {hm}", hm=hm(self.timer_start_at)) + (tr(", for {length_words}", length_words=_length_words(n)) if n else "")
        return ""

    def _rec_timer_update(self):
        if self.timer_start_at or self.timer_stop_at:
            self._rec_timer.start()
        else:
            self._rec_timer.stop()

    def _rec_timer_check(self):
        if self.timer_stop_at and self.recording and time.monotonic() >= self.timer_stop_at:
            self.timer_stop_at = 0.0
            self.stop_recording()
            self.notice.emit(tr("The timer stopped the recording"), "info", "")
        elif self.timer_stop_at and not self.recording:
            self.timer_stop_at = 0.0                    # stopped some other way
        if self.timer_start_at and time.time() >= self.timer_start_at:
            length = self.timer_length
            self.timer_start_at = self.timer_length = 0.0
            if not self.recording:
                self.start_recording()
            if self.recording and length:
                self.timer_stop_at = time.monotonic() + length
        self._rec_timer_update()
        self.stateChanged.emit()

    def recorded_seconds(self) -> float:
        """How long the recording is so far, without its pauses."""
        sess = self.session
        if not self.recording or sess is None:
            return 0.0
        now = sess.now()
        paused = sum((now if b is None else b) - a for a, b in self._pauses)
        return max(0.0, now - self._rec_from - paused) + getattr(self, "_rec_before", 0.0)

    def toggle_pause(self):
        """Pause the recording, or carry on. Instant replay keeps going; the paused part is left out of the recording
        (to the second: the recording is made of one-second pieces)."""
        sess = self.session
        if not self.recording or sess is None:
            self.notice.emit(tr("Pausing is for recordings. Start one first."), "info", "")
            return
        now = sess.now()
        if self.paused:
            self._pauses[-1][1] = now
            self.paused = False
            self.notice.emit(tr("Recording again"), "info", "")
        else:
            self._pauses.append([now, None])
            self.paused = True
            self.notice.emit(tr("Recording paused"), "info", "")
        self._rec_note()
        self.stateChanged.emit()

    # ---------------------------------------------------------------- markers and pictures
    # ---------------------------------------------------------------- clips from loud moments
    def _loud_update(self):
        self._loud.clear()
        if self.s["auto_clip"]:
            self._loud_timer.start()
        else:
            self._loud_timer.stop()

    def _loud_level(self, key: str) -> float | None:
        """How loud a sound is now: the microphone's (when it's heard in recordings) or the PC's (not while Hindsight
        is in front: that's its own playing). None: not listened to now."""
        if key == "mic":
            if not self.s["mic"] or not self._mic_gate():
                return None
        elif not self.s["system_audio"] or self.s["system_muted"] or \
                _pid_of(ctypes.windll.user32.GetForegroundWindow()) == os.getpid():
            return None
        cap = self.hub.get(key)
        if cap is None:
            return None
        try:
            v = cap.loudness() if isinstance(cap, audio.AppMix) else cap.meter().momentary
        except Exception:
            return None
        return max(-150.0, float(v))

    def _loud_tick(self):
        if not (self.replay_active and self.session is not None) or self.replay_starting:
            return
        src = self.s["auto_clip_source"] or "either"
        keys = ("mic",) if src == "mic" else ("system",) if src == "pc" else ("mic", "system")
        try:
            secs = max(10, min(120, int(self.s["auto_clip_seconds"] or 30)))
        except (TypeError, ValueError):
            secs = 30
        margin = loud.SENSITIVITY.get(self.s["auto_clip_sensitivity"], loud.SENSITIVITY["medium"])
        t = time.monotonic()
        for key in keys:
            det = self._loud.get(key)
            if det is None:
                det = self._loud[key] = loud.Detector(margin, secs, self._loud_timer.interval() / 1000)
            det.margin, det.cooldown = margin, secs
            if det.feed(self._loud_level(key), t):
                for other in self._loud.values():           # one clip for one moment, whichever sound heard it
                    other.quiet_until = det.quiet_until
                self.loud_moment(secs)
                return

    def loud_moment(self, secs: int = 30):
        """It got loud: a marker where, and a clip around it (two thirds before, a third after)."""
        after = max(3, round(secs / 3))
        if self.session is not None:
            self.session.markers.append(time.perf_counter() - loud.HOLD)
        self.save_clip(secs - after, after=after, auto="loud")

    def add_marker(self):
        sess = self.session
        if sess is None:
            self.notice.emit(tr("Markers are for recordings and instant replay."), "info", "")
            return
        sess.markers.append(time.perf_counter())
        self.notice.emit(tr("Moment marked"), "good", "")

    def _shot_name(self) -> str:
        """A screenshot is named after the window in front (the game), as clips are."""
        fg = sources.foreground()
        return fg.title if fg and fg.title and _pid_of(fg.hwnd) != os.getpid() else "Screen"

    def screenshot(self):
        """A picture of what's captured: the window chosen, or the screen (the one in use, for Every screen). Windows
        Graphics Capture first: the screen's duplication is usually in use by instant replay already, and Windows
        allows only so many of those at once."""
        s = self.s
        name = self._shot_name()
        win, m = None, None
        mons = sources.monitors()
        if s["source"] == "window":
            win = sources.find_window(s["window_title"], s["window_exe"])
        else:
            i = int(s["monitor"])
            if s["source"] == "screens" and len(mons) >= 2:
                i = self._screen_in_use(mons)
            m = mons[min(i, len(mons) - 1)] if mons else None
        if win is None and m is None:
            self.notice.emit(tr("There's nothing to take a picture of."), "warn", "")
            return
        on = mons[sources.monitor_index_of(win.hwnd, mons)] if win and sources.monitor_index_of(win.hwnd, mons) >= 0 \
            else None

        progs = covers.programs(s)
        if win is not None and progs and os.path.basename(win.exe).lower() in progs:
            self.notice.emit(tr("That window is one you've chosen to hide, so no picture was taken."), "warn", "")
            return

        def work():
            from . import shots
            if win is not None:
                hdr = on is not None and sources.hdr_on(on)
                img = shots.grab_window(win.hwnd, hdr, sources.sdr_white(on) if hdr else 0.0)
            else:
                img = shots.grab_monitor(m)
                if img is not None and progs:
                    img = covers.cover_image(img, progs, (m.x, m.y), img.width() / max(1, m.width))
            self._keep_picture(img, name)

        threading.Thread(target=work, daemon=True).start()

    def freeze(self, then):
        """Every screen's picture at once, for drawing a part on while the screens hold still:
        then({HMONITOR: QImage}, the name for the file), on the GUI thread; {} when none could be taken."""
        name = self._shot_name()
        mons = sources.monitors()

        def work():
            from . import shots
            pics: dict[str, object] = {}

            progs = covers.programs(self.s)

            def one(m):
                img = shots.grab_monitor(m)
                if img is not None:
                    if progs:
                        img = covers.cover_image(img, progs, (m.x, m.y), img.width() / max(1, m.width))
                    pics[m.hmonitor] = img
            ts = [threading.Thread(target=one, args=(m,), daemon=True) for m in mons]
            for t in ts:
                t.start()
            for t in ts:
                t.join(20)
            self._done.emit(lambda: then(dict(pics), name))

        threading.Thread(target=work, daemon=True).start()

    def save_picture(self, img, name: str):
        """A picture already taken (a part of a frozen screen): saved and copied as screenshots are."""
        threading.Thread(target=self._keep_picture, args=(img, name), daemon=True).start()

    def _keep_picture(self, img, name: str):
        """On a worker thread: the picture into Screenshots, then said on the GUI thread (and copied there)."""
        from . import shots
        ok, out = False, None
        if img is not None and not img.isNull():
            try:
                out_dir = self.s.output_folder() / "Screenshots"
                out_dir.mkdir(parents=True, exist_ok=True)
                out = unique(out_dir / f"{safe_name(name)} {time.strftime('%Y-%m-%d %H-%M-%S')}.png")
                ok = shots.save(img, out)
            except OSError:
                ok = False

        def back():
            if not ok:
                self.notice.emit(tr("The screenshot couldn't be taken."), "bad", "")
                return
            copied = bool(self.s["screenshot_copy"])
            if copied:
                shots.to_clipboard(img)
            self.notice.emit(tr("Screenshot saved and copied") if copied else tr("Screenshot saved"), "good", str(out))
            self.saved.emit(str(out), "screenshot")
        self._done.emit(back)

    # ---------------------------------------------------------------- settings that change what's captured
    def _setting_changed(self, key: str):
        if key == "play_mode":
            if self.s["play_mode"] == "off":
                self._play_timer.stop()
                self._playing, self._play_replay, self._play_rec = 0, False, False
            else:
                self._play_timer.start()
                QTimer.singleShot(0, self._play_check)
        if key in ("system_audio", "mic", "system_device", "mic_device", "separate_tracks", "game_track", "program_tracks",
                   "app_volumes"):
            self.hub.ensure(self._audio_needed())
        if key in ("ptt", "ptt_key", "mic"):
            self._ptt_update()
        if key == "webcam":
            self._cam_failed = ""
        if key in ("webcam", "webcam_key"):
            self._person_failed = False
        if key == "game_profiles":
            self._profile_check()
        if key.startswith("auto_clip"):
            self._loud_update()
        if key in ("cover_on", "cover_programs"):
            self._covers_changed()
            return
        restart = key in RESTARTS
        if key in ("encoder", "codec", "quality"):
            self._shown_format()
            self.stateChanged.emit()
        if not restart or self.session is None:
            return
        if key in SOUND_KEYS and self._sound_fits(key):
            return                                      # the running capture takes it as it is
        if self.recording or self._rec_waiting or self._pending_clips:
            if not self._apply_later:
                self._apply_later = True
                if self.recording:
                    self.notice.emit(tr("The change applies when this recording ends."), "info", "")
            return
        self._restart()

    def _sound_fits(self, key: str) -> bool:
        """A change to the PC sound or the microphone that the running capture takes as it is: it has a track for it
        (silent while switched off), and the device chosen gives sound in that track's format."""
        sess = self.session
        k = "system" if key in ("system_audio", "system_device") else "mic"
        if sess is None or k not in sess.sound:
            return False                                # switched on, and this capture has no track for it
        if not self.s["system_audio" if k == "system" else "mic"]:
            return True                                 # switched off: silence on its track
        cap = self.hub.get(k)
        if cap is None:
            return True                                 # not open (yet): silence until it is
        return (cap.rate, cap.channels, cap.bits, cap.is_float) == tuple(sess.sound[k][0][:4])

    def _restart(self):
        """Capture starts again with the new settings, once the one running has ended. Instant replay keeps what it
        holds if the new capture makes the same kind of pieces (see _keep)."""
        sess = self.session
        if sess is None or self.recording or self._rec_waiting or self._pending_clips:
            return
        was = self.replay_active
        self._carry_sound = dict(sess.sound) if was else None
        self.replay_active = False
        self.replay_starting = was

        def ended(old):
            self._ending = None
            if was:
                self._keep(old)
            elif old is not None:
                self._remove_folder(old.folder)
            if was:
                QTimer.singleShot(100, lambda: self.replay_starting and self.session is None and self.start_replay())

        self._ending = sess if was else None
        self._stop_session(ended)
        self.stateChanged.emit()

    def _form_with(self, changes: dict) -> tuple | None:
        """The kind of pieces a capture would make with these settings changed (as _start_session's form); None when it
        couldn't start (the window to capture isn't open)."""
        v = _With(self.s, changes)
        enc, codec = encoders.choose(v["encoder"], v["codec"])
        codec, quality = encoders.for_quality(enc, codec, self._opt("quality", v))
        fps = self.target_fps(v)
        cam = v["webcam"] or ""
        cam = "" if not cam or cam == self._cam_failed else cam
        res = self._opt("resolution", v)
        mons = sources.monitors()
        frames = ""
        if v["source"] == "screens" and len(mons) >= 2:
            layout = v["layout"] if v["layout"] in ("side", "stack", "pip", "follow") else "side"
            W, H, _ = self._layout_geometry(mons, layout, res, codec)
            same = all((m.width, m.height) == (W, H) and m.adapter == 0 for m in mons)
            size = (W, H)
            frames = "" if layout == "follow" and enc.key == "nvenc" and not cam and same else "sw"
        elif v["source"] == "card":
            mode = card_mode(v)
            size = _fit(*(mode[:2] if mode else (1920, 1080)), res)
            frames = "sw"
        else:
            if v["source"] == "window":
                w = sources.find_window(v["window_title"], v["window_exe"])
                if w is None:
                    return None
                size = _fit(*sources.window_size(w.hwnd), res)
            elif v["source"] == "region":
                r = self.region(mons, v)
                if r is None:
                    return None
                size = _fit(r[3], r[4], res)
            else:
                if not mons:
                    return None
                m = mons[min(int(v["monitor"]), len(mons) - 1)]
                game = self._overlay_free_window(m) if v["game_only"] else 0
                gw = sources.window_of(game)
                size = _fit(*sources.window_size(gw.hwnd), res) if gw is not None else _fit(m.width, m.height, res)
                if v["hdr"] and gw is None and sources.hdr_on(m) and m.adapter == 0:
                    hc = encoders.hdr_codec(enc, codec)
                    if hc is not None:
                        codec, frames = hc, "hdr"
            if cam and frames != "hdr":
                frames = "sw"
        sound = set(self.session.sound) if self.session is not None else set()
        labels = [k for k in SOURCES if _source_on(v, k) or k in sound]
        titles = _track_titles(labels, bool(v["separate_tracks"]), _own_tracks(v))
        ext = "ts" if codec in ("h264", "hevc") and frames != "hdr" and not v["audio_lossless"] else "mkv"
        return (codec, encoders.summary(enc, codec), tuple(size), fps, tuple(titles), quality,
                bool(v["vfr"]),
                frames, ext, str(encoders.Advanced.of(v).bframes), bool(v["audio_lossless"]))

    def replay_loss(self, changes: dict) -> tuple[float, str]:
        """What instant replay would let go of if these settings changed: (seconds, why: "A new picture size", …). The
        capture that follows would make another kind of pieces, which can't be joined to those kept, so the replay
        starts over. (0, "") when the change is taken as capture runs, or the replay keeps what it holds."""
        sess = self.session
        if sess is None or not self.replay_active or not any(k in RESTARTS for k in changes):
            return 0.0, ""
        try:
            form = self._form_with(changes)
        except Exception:                               # noqa: BLE001 - a guess that fails warns of nothing
            return 0.0, ""
        if form == sess.form:
            return 0.0, ""
        if form is None:
            why = tr("The window to capture isn't open, so capture stops.")
        else:
            # what differs first, in the order the form has it (see _start_session)
            words = [tr("Another codec"), tr("Another encoder"), tr("A new picture size"), tr("A new frame rate"), tr("Other sound tracks"),
                     tr("Another quality"), tr("A frame rate that changes") if form[6] else tr("A steady frame rate"),
                     tr("A change to the camera or to how the screens are put together"), tr("Another kind of piece")]
            i = next((i for i, (a, b) in enumerate(zip(form, sess.form)) if a != b), len(words) - 1)
            why = tr("{words} can't be joined to what instant replay holds.", words=words[min(i, len(words) - 1)])
        return self.buffered_seconds(), why

    def _covers_end(self, sess):
        """The windows stop being followed when the capture whose covers they move has ended (not a newer one's)."""
        if sess is not None and getattr(self, "_covers_sess", None) is sess:
            covers.stop()
            self._covers_sess = None

    def _covers_changed(self):
        """Hide windows switched, or its programs changed: the running capture's covers follow the new choice at
        once; a capture without covers in its graph starts again with them (after a recording)."""
        sess = self.session
        if sess is None:
            return
        progs = covers.programs(self.s)
        if sess.covers:
            self._cover_progs = progs
            covers.set_programs(progs)                  # none: every cover off
            return
        if not progs or self.s["source"] not in ("screen", "screens", "region"):
            return
        if self.recording or self._rec_waiting or self._pending_clips:
            if not self._apply_later:
                self._apply_later = True
                if self.recording:
                    self.notice.emit(tr("Windows are hidden from when this recording ends."), "warn", "")
            return
        self._restart()

    def shutdown(self):
        """Quitting: a running recording, and one stopped a moment ago, are saved first (synchronously)."""
        self.wait_for_joins()
        covers.stop()
        sess = self.session
        waiting, self._rec_waiting = self._rec_waiting, []
        if sess is not None:
            self.session = None
            self._poll.stop()
            if sess.proc and sess.proc.poll() is None:
                try:
                    sess.proc.stdin.write(b"q")
                    sess.proc.stdin.flush()
                    sess.proc.wait(8)
                except (OSError, subprocess.TimeoutExpired):
                    sess.proc.kill()
            for f in sess.feeds:
                f.stop()
            self._read_list(sess)
        keep = set()                                    # folders of recordings not saved: the next start saves them
        for w in waiting:
            g = w["sess"]
            if not self._join_now(g, _kept([x for x in g.segments if x.end > w["from"] and x.start < w["to"]],
                                           w["pauses"]), w.get("sound_only", False), w.get("game"), w.get("mark")):
                keep.add(g.folder)
        if sess is not None and self.recording:
            if self.paused and self._pauses:
                self._pauses[-1][1] = sess.now()
            if not self._join_now(sess, _kept([g for g in sess.segments if g.end > self._rec_from],
                                              [tuple(p) for p in self._pauses]),
                                  self.rec_sound_only, self._rec_game, self._rec_mark):
                keep.add(sess.folder)
        self.recording = False
        keep |= {m.parent for m in self._marks.values()}   # still being joined (past the wait): saved next time
        for folder in ({w["sess"].folder for w in waiting} | {e.folder for e in self._earlier}
                       | {e.folder for e in (sess, self._ending) if e is not None}) - keep:
            shutil.rmtree(folder, ignore_errors=True)
        self.hub.close()

    def _join_now(self, sess: Session, segs: list[Segment], sound_only: bool = False, game=None,
                  mark: Path | None = None) -> bool:
        """Quitting: a recording joined at once, on this thread. False if it couldn't be: its note and pieces stay,
        and the next start saves it (recover_recordings)."""
        if not segs:
            self._rec_note_done(mark)
            return True
        out = self._recording_file(sess, sound_only)
        self._claimed.add(out)
        meta = self._recording_meta(sess, segs, sound_only, game)
        self._clip_tracks(sess, segs, meta)
        for k in self._paths(segs):                     # instant replay in memory: its last pieces
            data = self.mem.get(k)
            if data is not None and not os.path.exists(k):
                try:
                    with open(k, "wb") as fh:
                        fh.write(data)
                except OSError:
                    pass
        r = None
        for faststart in (False, True):
            try:
                r = subprocess.run(self._join_command(sess, segs, out, meta, sess.folder / "join.txt", faststart),
                                   creationflags=paths.no_window())
            except OSError:
                r = None
            if (r is not None and r.returncode == 0) or out.suffix.lower() != ".mp4":
                break
        ok = r is not None and r.returncode == 0 and out.exists()
        if ok:
            self._write_sidecar(out, "recording", meta, segs)
            self._rec_note_done(mark)
        return ok


def _kept(segs: list, pauses) -> list:
    """The pieces of a recording without those its pauses cover entirely (one that a pause only touches stays)."""
    out = []
    for g in segs:
        if any(a <= g.start and (b is None or g.end <= b) for a, b in pauses):
            continue
        out.append(g)
    return out


def _placed(segs: list, markers: list) -> list:
    """Markers (times on time.perf_counter()'s clock) at their place in the joined file; those in pieces left out are
    dropped."""
    out = []
    for t in sorted(markers):
        acc = 0.0
        for g in segs:
            if g.t0 + g.start <= t <= g.t0 + g.end:
                out.append(acc + t - g.t0 - g.start)
                break
            acc += g.end - g.start
    return out


NOT_GAMES = {"explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
             "textinputhost.exe", "applicationframehost.exe", "lockapp.exe"}      # the desktop's own windows


def _length_words(seconds: float) -> str:
    m = int(round(seconds / 60))
    if m >= 60 and m % 60 == 0:
        return trn("{n} hour", "{n} hours", m // 60)
    if m >= 60:
        return tr("{h} h {m} min", h=m // 60, m=m % 60)
    return trn("{n} minute", "{n} minutes", m)


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def _hide(p: Path):
    ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x2)          # FILE_ATTRIBUTE_HIDDEN


def _length(secs: float) -> str:
    s = int(round(secs))
    if s < 60:
        return f"{s} s"
    return tr("{value} min {value2:02d} s", value=s // 60, value2=s % 60) if s < 3600 else tr("{value} h {value2:02d} min", value=s // 3600, value2=s // 60 % 60)
