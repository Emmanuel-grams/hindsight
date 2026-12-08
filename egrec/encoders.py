"""Which video encoders this PC has, and the FFmpeg arguments for each.

The graphics card's own encoder is used when there is one (NVIDIA NVENC, AMD AMF, Intel Quick Sync): the picture goes
from the screen to the encoder without leaving the card, so a game loses almost nothing. Without one, x264 on the
processor. Each is tried once with a tiny picture; the answers are kept until FFmpeg or the graphics card changes.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from dataclasses import dataclass, field

from . import paths
from .i18n import tr


@dataclass
class Encoder:
    key: str
    name: str
    codecs: dict[str, str]          # h264 / hevc / av1 -> FFmpeg encoder
    gpu: bool
    feed: str                       # d3d11 (takes the captured frames as they are), qsv (mapped), sw (copied to memory)
    works: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)       # formats that didn't start just now (until Hindsight starts again)

    def ready(self, codec: str) -> bool:
        return codec in self.works and codec not in self.failed


ENCODERS = [
    Encoder("nvenc", "NVIDIA NVENC", {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"}, True, "d3d11"),
    Encoder("amf", "AMD AMF", {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"}, True, "d3d11"),
    Encoder("qsv", "Intel Quick Sync", {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"}, True, "qsv"),
    Encoder("x264", tr("Processor (x264)"), {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}, False, "sw"),
]
CODEC_NAMES = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1"}

# quality steps: standard, high, very high, near lossless (Lossless is apart: see lossless_codec)
_Q = {"standard": 0, "high": 1, "very_high": 2, "near_lossless": 3}
# Lossless: what each encoder can make bit for bit, best first. NVENC: H.264 and HEVC (not AV1), at 4:4:4 so the colour
# of every pixel is kept too (4:2:0 halves it: coloured text measured 33 dB against the screen, 4:4:4 51 dB, the most
# 8-bit YUV holds). Measured on an RTX 4070 at 1080p60: ~330 fps; game footage 610-620 Mb/s, desktop text 4-7 Mb/s.
# The processor: x264 (High 4:4:4 Predictive), ~420 fps at 1080p. AMD's and Intel's encoders can't: Near lossless.
# H.264 first: the same size as HEVC (610 against 620 Mb/s on a game) and far easier to play: 331 fps decoded on the
# processor against 78 (NVIDIA's decoder: 149), and Direct3D's decoding takes neither at 4:4:4.
LOSSLESS = {"nvenc": ("h264", "hevc"), "x264": ("h264",)}


def lossless_codec(enc: "Encoder", codec: str) -> str | None:
    """The format Lossless records in with this encoder: the one chosen if it can be lossless, else the best that
    can; None when this encoder can't record lossless."""
    can = [c for c in LOSSLESS.get(enc.key, ()) if c in enc.works]
    if not can:
        return None
    return codec if codec in can else can[0]


def for_quality(enc: "Encoder", codec: str, quality: str) -> tuple[str, str]:
    """(format, quality) as a capture uses them: Lossless takes a format that can be lossless (AV1 can't: H.264), or
    becomes Near lossless with an encoder that can't."""
    if quality != "lossless":
        return codec, quality
    c = lossless_codec(enc, codec)
    return (c, quality) if c else (codec, "near_lossless")


def is_lossless(enc: "Encoder", codec: str, quality: str) -> bool:
    return quality == "lossless" and codec in LOSSLESS.get(enc.key, ())
_CQ = {
    "nvenc": {"h264": (25, 21, 18, 14), "hevc": (27, 23, 20, 16), "av1": (33, 29, 25, 20)},
    "amf": {"h264": (24, 20, 17, 13), "hevc": (26, 22, 19, 15), "av1": (120, 96, 80, 60)},
    "qsv": {"h264": (26, 22, 19, 15), "hevc": (27, 23, 20, 16), "av1": (32, 28, 24, 19)},
    "x264": {"h264": (24, 20, 17, 12), "hevc": (26, 22, 19, 14), "av1": (36, 31, 27, 21)},
}

_state = {"done": False, "running": False}
_lock = threading.Lock()


def _cache_key() -> str:
    try:
        st = os.stat(paths.ffmpeg())
        return f"{st.st_size}-{int(st.st_mtime)}-{gpu_names()}"
    except OSError:
        return "none"


def gpu_names() -> str:
    try:
        from .sources import monitors
        return ",".join(sorted({m.gpu for m in monitors()}))
    except Exception:
        return ""


def _try(encoder: str) -> bool:
    args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
            "color=c=black:s=640x360:r=30:d=0.2", "-pix_fmt", "yuv420p", "-c:v", encoder, "-f", "null", "-"]
    try:
        r = subprocess.run(args, capture_output=True, timeout=20, creationflags=paths.no_window())
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def probe(force: bool = False) -> list[Encoder]:
    """Tries every encoder (in parallel; about a second), or reads the last answers."""
    cache = paths.cache_dir() / "encoders.json"
    key = _cache_key()
    if not force:
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("key") == key:
                for e in ENCODERS:
                    e.works = set(data["works"].get(e.key, []))
                _state["done"] = True
                return ENCODERS
        except (OSError, ValueError, KeyError):
            pass
    results: dict[tuple[str, str], bool] = {}

    def run(ek, codec, name):
        results[(ek, codec)] = _try(name)

    threads = [threading.Thread(target=run, args=(e.key, c, n)) for e in ENCODERS for c, n in e.codecs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for e in ENCODERS:
        e.works = {c for c in e.codecs if results.get((e.key, c))}
    try:
        cache.write_text(json.dumps({"key": key, "works": {e.key: sorted(e.works) for e in ENCODERS}}), encoding="utf-8")
    except OSError:
        pass
    _state["done"] = True
    return ENCODERS


def probed() -> bool:
    return _state["done"]


FALLBACK = ("h264", "hevc", "av1")


def choose(want: str, codec: str) -> tuple[Encoder, str]:
    """The encoder to use for the setting ("auto" or a key) and codec. A chosen encoder makes the format asked for, or
    another of its own. Automatic takes a graphics card first: the format asked for, or, when the card can't make it
    (or it didn't start just now), another the card makes; the processor makes a format only no graphics card here
    makes, or the video when no graphics card's encoder works (in H.264 once a card's formats failed: x264 takes several
    times less of the processor than x265). The processor's HEVC is never taken in place of a card's that failed once:
    it took more than a third of a 24-thread processor, at the cost of the game."""
    usable = [e for e in ENCODERS if e.works] or [ENCODERS[-1]]
    picked = [e for e in usable if e.key == want]
    gpus = [e for e in usable if e.gpu]
    cpus = [e for e in usable if not e.gpu]
    for e in picked:
        for c in (codec,) + FALLBACK:
            if e.ready(c):
                return e, c
    for e in gpus:
        if e.ready(codec):
            return e, codec
    if not any(codec in e.works for e in gpus):
        for e in cpus:
            if e.ready(codec):
                return e, codec
    for e in gpus + cpus:
        for c in FALLBACK:
            if e.ready(c):
                return e, c
    return ENCODERS[-1], "h264"


# speed against quality, 1 (fastest) to 7 (best), for each encoder; "auto" is what each used before there was a choice
SPEEDS = {
    "nvenc": ["p1", "p2", "p3", "p4", "p5", "p6", "p7"],
    "amf": ["speed", "speed", "balanced", "balanced", "balanced", "quality", "quality"],
    "qsv": ["veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"],
    "x264": ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"],
    "svtav1": ["12", "11", "10", "9", "8", "7", "6"],
}
AUTO_SPEED = {"nvenc": 4, "amf": 4, "qsv": 2, "x264": 3, "svtav1": 3}


@dataclass
class Advanced:
    """Settings › Video › Advanced encoding. The defaults are what recordings had before these could be chosen."""
    rate: str = "quality"           # quality (constant quality) | vbr (around a bitrate) | cbr (a steady bitrate)
    mbps: float = 20.0              # the bitrate, for vbr and cbr
    key_s: float = 1.0              # seconds between key pictures
    speed: str | int = "auto"       # 1 fastest .. 7 best, or "auto"
    bframes: str | int = "auto"     # "auto", or 0..4
    lookahead: bool = False

    @classmethod
    def of(cls, s) -> "Advanced":
        def num(v, default, lo, hi):
            try:
                return max(lo, min(hi, float(v)))
            except (TypeError, ValueError):
                return default
        speed = s["enc_speed"]
        bf = s["enc_bframes"]
        return cls(rate=s["rate_control"] if s["rate_control"] in ("quality", "vbr", "cbr") else "quality",
                   mbps=num(s["enc_mbps"], 20.0, 1, 300), key_s=num(s["keyframe_s"], 1.0, 0.5, 2.0),
                   speed=int(speed) if str(speed).isdigit() and 1 <= int(speed) <= 7 else "auto",
                   bframes=int(bf) if str(bf).isdigit() and 0 <= int(bf) <= 4 else "auto",
                   lookahead=bool(s["enc_lookahead"]))

    def mb_a_minute(self) -> float | None:
        """The picture's MB a minute for a bitrate (None for constant quality: that depends on the picture)."""
        return None if self.rate == "quality" else self.mbps * 60 / 8


def speed_name(enc: Encoder, codec: str, speed: str | int) -> str:
    """The encoder's own name for a speed step ("p4", "veryfast"), as shown beside the choice."""
    key = "svtav1" if enc.key == "x264" and codec == "av1" else enc.key
    n = AUTO_SPEED[key] if speed == "auto" else int(speed)
    return SPEEDS[key][n - 1]


def video_args(enc: Encoder, codec: str, quality: str, fps: int, vfr: bool = False, ten_bit: bool = False,
               adv: Advanced | None = None) -> list[str]:
    """Encoder settings: constant quality, a key picture every second (the replay is cut there). With a variable frame
    rate the key pictures are put in by the clock (there's a frame only when the picture changes); ten_bit for HDR.
    adv: Settings › Video › Advanced encoding (recordings and instant replay; saves in the editor keep the defaults)."""
    adv = adv or Advanced()
    a = _video_args(enc, codec, quality, fps, ten_bit, adv)
    if vfr:
        a += ["-force_key_frames", f"expr:gte(t,n_forced*{adv.key_s:g})", "-fps_mode", "passthrough"]
    return a


def _rate_args(enc: Encoder, adv: Advanced, codec: str = "") -> list[str]:
    """A bitrate (vbr: up to half as much again for hard moments; cbr: steady, a second's buffer). SVT-AV1 (AV1 on the
    processor) takes a bitrate and a buffer only: a top rate stops it."""
    b = f"{adv.mbps:g}M"
    if enc.key == "x264" and codec == "av1":
        return ["-b:v", b, "-bufsize", f"{adv.mbps * (1 if adv.rate == 'cbr' else 2):g}M"]
    if adv.rate == "vbr":
        return ["-b:v", b, "-maxrate", f"{adv.mbps * 1.5:g}M", "-bufsize", f"{adv.mbps * 2:g}M"]
    return ["-b:v", b, "-maxrate", b, "-minrate", b, "-bufsize", b] if enc.key in ("x264", "qsv") else \
        ["-b:v", b, "-maxrate", b, "-bufsize", b]


def _advanced(enc: Encoder, codec: str, a: list[str], adv: Advanced, q: int) -> list[str]:
    """The default arguments changed as chosen in Settings › Video › Advanced encoding."""
    def put(opt: str, value: str | None):
        if opt in a:
            i = a.index(opt)
            if value is None:
                del a[i:i + 2]
            else:
                a[i + 1] = value
        elif value is not None:
            a.extend([opt, value])

    key = "svtav1" if enc.key == "x264" and codec == "av1" else enc.key
    if adv.speed != "auto":
        name = SPEEDS[key][int(adv.speed) - 1]
        put("-quality" if enc.key == "amf" else "-preset", name)
    if adv.bframes != "auto" and codec != "av1":
        put("-bf", str(adv.bframes))
        if enc.key == "amf" and codec == "hevc":
            put("-bf", None)                # AMF's HEVC has no B-frames
    if adv.rate != "quality":
        if enc.key == "nvenc":
            for opt in ("-cq", "-b:v"):
                put(opt, None)
            put("-rc", "cbr" if adv.rate == "cbr" else "vbr")
        elif enc.key == "amf":
            for opt in ("-qp_i", "-qp_p", "-qp_b"):
                put(opt, None)
            put("-rc", "cbr" if adv.rate == "cbr" else "vbr_peak")
        elif enc.key == "qsv":
            put("-global_quality", None)
        else:
            put("-crf", None)
        a += _rate_args(enc, adv, codec)
    if adv.lookahead:
        if enc.key == "nvenc":
            put("-rc-lookahead", "20")
        elif enc.key == "amf":
            put("-preanalysis", "1")
        elif enc.key == "qsv" and codec == "h264":
            put("-look_ahead", "1")
            put("-look_ahead_depth", "20")
        elif enc.key == "x264" and codec == "h264":
            put("-rc-lookahead", "40")
    return a


def _video_args(enc: Encoder, codec: str, quality: str, fps: int, ten_bit: bool, adv: Advanced) -> list[str]:
    name = enc.codecs[codec]
    gop = str(max(1, int(round(fps * adv.key_s))))
    if is_lossless(enc, codec, quality):
        # bit for bit; Advanced encoding's bitrate, B-frames and speed don't apply. NVENC turns the captured RGB into
        # 4:4:4 itself (rgb_mode); frames made on the processor come as 4:4:4 already (Engine: _sw_format).
        if enc.key == "nvenc":
            profile = "main10" if ten_bit else ("high444p" if codec == "h264" else "rext")
            return ["-c:v", name, "-preset", "p4", "-tune", "lossless", "-rgb_mode", "yuv444", "-profile:v", profile,
                    "-g", gop]
        return ["-c:v", name, "-preset", "ultrafast", "-qp", "0", "-g", gop]
    if quality == "lossless":
        quality = "near_lossless"
    q = _CQ[enc.key][codec][_Q.get(quality, 1)]
    if enc.key == "nvenc":
        a = ["-c:v", name, "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", str(q), "-b:v", "0", "-g", gop,
             "-bf", "2" if codec != "av1" else "0", "-spatial-aq", "1"]
        if codec == "h264":
            a += ["-profile:v", "high"]
        elif ten_bit and codec == "hevc":
            a += ["-profile:v", "main10"]
    elif enc.key == "amf":
        if codec == "av1":
            a = ["-c:v", name, "-usage", "transcoding", "-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p",
                 str(q), "-g", gop]
        else:
            a = ["-c:v", name, "-usage", "transcoding", "-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p",
                 str(q + 2), "-qp_b", str(q + 4), "-g", gop]
    elif enc.key == "qsv":
        a = ["-c:v", name, "-preset", "faster", "-global_quality", str(q), "-look_ahead", "0", "-g", gop]
    elif codec == "hevc":
        a = ["-c:v", name, "-preset", "superfast", "-crf", str(q), "-g", gop, "-x265-params",
             "log-level=error" + (":hdr10=1:repeat-headers=1" if ten_bit else "")]
    elif codec == "av1":
        a = ["-c:v", name, "-preset", "10", "-crf", str(q), "-g", gop]
    else:
        a = ["-c:v", name, "-preset", "veryfast", "-crf", str(q), "-g", gop]
    return _advanced(enc, codec, a, adv, q)


def colour_args(enc: Encoder, frames: str = "") -> list[str]:
    """The colour tags that match the conversion each path makes. frames: "" (as the encoder's feed takes them), "sw"
    (converted on the processor, by its BT.709 matrix), "hdr" (BT.2020 with the PQ curve, 10-bit)."""
    if frames == "hdr":
        return ["-colorspace", "bt2020nc", "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-color_range", "tv"]
    if frames == "sw" or enc.feed == "sw":
        return ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    return []


def hdr_codec(enc: Encoder, codec: str) -> str | None:
    """The codec for HDR with this encoder: the chosen one if it can carry 10 bits (HEVC, AV1), else HEVC or AV1 if
    this encoder works with them; None if it can't."""
    for c in ([codec] if codec != "h264" else []) + ["hevc", "av1"]:
        if c in enc.works:
            return c
    return None


def colour_filter(enc: Encoder) -> str:
    """The captured frames say "RGB, full range"; the encoder copies that into the file unless told otherwise, and
    players then show wrong colours. Measured: NVENC turns RGB into BT.601, limited range, at every size (pure red
    gives Y 81, U 90, V 240), so the frames are labelled for what they become. AMF converts by the label it is given."""
    if enc.key == "nvenc":
        return ",setparams=colorspace=smpte170m:range=tv:color_primaries=bt709:color_trc=bt709"
    if enc.key in ("amf", "qsv"):
        return ",setparams=colorspace=bt709:range=tv:color_primaries=bt709:color_trc=bt709"
    return ""


def summary(enc: Encoder, codec: str) -> str:
    return f"{enc.name} · {CODEC_NAMES.get(codec, codec)}"          # (the processor's name says so: "Processor (x264)")
