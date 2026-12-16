"""What the clip editor changes in a part before it's saved, and the FFmpeg filters that make each change: parts left
out of the middle, each sound track's clean-up, time and volume in parts (silence is 0), music under it, fades, the
loudness online videos use, zoom, colour, text and captions. Saving (exporter) and playing (the editor's player, which
mixes the tracks with the same filters) both build from here, so what's heard is what's saved."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from .i18n import tr

# ---------------------------------------------------------------- the changes

CLEAN = [
    ("strong", tr("Strong noise removal"), tr("Fans, keyboards and hum go; the voice stays (a model trained on voices).")),
    ("light", tr("Light noise removal"), tr("Takes steady hiss out.")),
    ("gate", tr("Noise gate"), tr("Silence between words, so the room isn't heard.")),
    ("even", tr("Even out"), tr("Quiet words louder, loud ones not clipped.")),
    ("rumble", tr("Less rumble"), tr("Cuts the lowest sounds: desk knocks, hum, wind.")),
    ("clear", tr("Clearer"), tr("A little more presence, so a voice cuts through.")),
    ("deess", tr("Softer s sounds"), tr("Sharp s and sh sounds turned down.")),
]
CLEAN_NAME = {k: n for k, n, _ in CLEAN}

LOUD_VIDEO, LOUD_SOUND = -14.0, -16.0       # LUFS: YouTube, Discord and most sites; podcasts and sound files


@dataclass
class TrackFx:
    offset: float = 0.0                                 # seconds: more is later, less is earlier
    parts: list = field(default_factory=list)           # [(start, end, gain)] in the clip's time; gain 0 is silence
    clean: list = field(default_factory=list)           # CLEAN keys

    def is_default(self) -> bool:
        return not self.offset and not self.parts and not self.clean

    def combined(self, other: "TrackFx | None") -> "TrackFx":
        """This track with another's changes on top (a program's track standing in for PC sound gets PC sound's)."""
        if other is None or other.is_default():
            return self
        return TrackFx(self.offset + other.offset, list(self.parts) + list(other.parts),
                       list(dict.fromkeys(list(self.clean) + list(other.clean))))


@dataclass
class Music:
    path: str
    gain: float = 0.5
    start: float = 0.0          # seconds into the saved part
    fade: bool = True           # fades out over the last two seconds


@dataclass
class Text:
    text: str
    where: str = "bottom"       # top | bottom | tl | tr | bl | br
    seconds: float = 4.0        # from the start; 0: the whole part


@dataclass
class Logo:
    path: str                   # a picture (PNG keeps its see-through parts)
    where: str = "br"           # tl | tr | bl | br
    size: float = 0.15          # its width, as a share of the saved picture's
    opacity: float = 0.9


HIDE_STYLES = [("blur", tr("Blurred")), ("pixels", tr("Pixelated")), ("black", tr("Black"))]
ZOOM_MOVES = [("", tr("The whole time")), ("slow", tr("Slowly closer over the part")), ("at", tr("Closer at a moment")),
              ("keys", tr("Along points you set"))]
ZOOM_KEYS_MAX = 60              # points a zoom can move along (each one lengthens the filter FFmpeg works out per frame)
PUNCH = 0.4                     # seconds a zoom "at a moment" takes to close in


@dataclass
class Inputs:
    """The controller's command history drawn on the saved picture (padview), from the clip's .inputs file."""
    dev: int = -1               # which controller (-1: the one used most)
    side: str = "left"          # left | right
    size: str = "m"             # s | m | l
    lines: int = 12
    counts: bool = True         # how many frames each line lasted
    notation: str = "arrows"    # arrows | numbers


@dataclass
class Edit:
    keep: list = field(default_factory=list)            # [(start, end)] saved in this order, in the clip's time
                                                        # ([]: the job's start…end)
    fx: dict = field(default_factory=dict)              # sound track -> TrackFx
    loud: bool = False
    fade: float = 0.0                                   # seconds of fade at each end
    fade_picture: bool = False
    music: Music | None = None
    zoom: tuple | None = None                           # (factor, centre across 0…1, centre down 0…1)
    zoom_move: str = ""                                 # "": the same all the time | "slow" | "at" (ZOOM_MOVES)
    zoom_at: float = 0.0                                # "at": when, in seconds into the part (before its speed)
    zoom_keys: list = field(default_factory=list)       # "keys": [(t, factor, across, down)], t as zoom_at
    hide: list = field(default_factory=list)            # [(x, y, w, h, style)]: parts of the picture hidden, as shares
                                                        # of it (0…1), in the recording's picture (HIDE_STYLES)
    logo: Logo | None = None                            # a picture over the saved one
    follow: list = field(default_factory=list)          # upright crop: [(t, pos)] where it is as the part goes on
                                                        # (t in seconds into the part before its speed; pos 0 left…1)
    bright: int = 0                                     # -100…100
    contrast: int = 0
    sat: int = 0
    lut: str = ""                                       # a .cube file
    sharpen: bool = False
    text: Text | None = None
    captions: list = field(default_factory=list)        # [(start, end, words)] in the clip's time
    captions_burn: bool = False
    captions_lang: str = ""
    smooth: bool = False                                # slow motion with frames made in between
    codec: str = "h264"
    short: int = 0                                      # the picture's short side at most (0: as it is)
    fps: int = 0                                        # frames a second at most (0: as it is)
    inputs: Inputs | None = None                        # the command history on the picture

    def sound_changed(self) -> bool:
        return (self.loud or self.fade > 0 or self.music is not None
                or any(not f.is_default() for f in self.fx.values()))

    def picture_changed(self) -> bool:
        return bool(self.zoom or self.bright or self.contrast or self.sat or self.lut or self.sharpen or
                    self.hide or (self.logo and self.logo.path) or
                    (self.text and self.text.text.strip()) or (self.captions and self.captions_burn) or
                    (self.fade > 0 and self.fade_picture) or self.inputs is not None)


# ---------------------------------------------------------------- time: the parts kept

def kept(start: float, end: float, keep: list) -> list[tuple[float, float]]:
    """The parts saved, inside start…end, in the order given (the editor's timeline can put a later part first, or use
    one twice); a part that carries straight on from the one before joined to it. The whole of start…end if keep is
    empty."""
    if not keep:
        return [(start, end)]
    out: list[list[float]] = []
    for a, b in ((float(a), float(b)) for a, b in keep):
        a, b = max(a, start), min(b, end)
        if b - a < 0.004:                           # less than a frame at 240 frames a second
            continue
        if out and abs(a - out[-1][1]) <= 1e-3:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out] or [(start, end)]


def kept_seconds(parts: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in parts)


def to_output(parts: list[tuple[float, float]], t: float) -> float | None:
    """A moment of the clip, in the saved part's time (before any speed change; the first time it's shown, if a part
    is used twice); None if it's left out."""
    at = 0.0
    for a, b in parts:
        if a - 1e-6 <= t <= b + 1e-6:
            return at + (t - a)
        at += b - a
    return None


def captions_srt(edit: Edit, parts: list[tuple[float, float]], speed: float = 1.0) -> str:
    """The captions in the saved part's time, as SRT: each line wherever its words are in a part saved (in a part used
    twice, twice), cut short at the part's ends; lines in parts left out are dropped."""
    def stamp(t: float) -> str:
        ms = int(round(max(0.0, t) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    found: list[list] = []
    at = 0.0
    for pa, pb in parts:
        for a, b, words in edit.captions:
            lo, hi = max(float(a), pa), min(float(b), pb)
            if hi - lo > 0.05 and str(words).strip():
                found.append([at + lo - pa, at + hi - pa, str(words).strip()])
        at += pb - pa
    found.sort(key=lambda r: r[0])
    lines: list[list] = []
    for r in found:                             # one line across a cut stays one line
        if lines and lines[-1][2] == r[2] and abs(lines[-1][1] - r[0]) < 0.06:
            lines[-1][1] = r[1]
        else:
            lines.append(r)
    return "\n".join(f"{n}\n{stamp(oa / speed)} --> {stamp(ob / speed)}\n{words}\n"
                     for n, (oa, ob, words) in enumerate(lines, 1))


# ---------------------------------------------------------------- files named inside filters

def esc(path: str) -> str:
    """A file as a value inside an FFmpeg filter graph (C\\:/Users/…, quoted)."""
    return "'" + str(path).replace("\\", "/").replace(":", r"\:") + "'"


def safe_file(path: str) -> str:
    """A file a filter can name: as it is, or a copy in the cache when its name has a quote or a bracket."""
    if not any(c in str(path) for c in "'[];,"):
        return str(path)
    d = paths.cache_dir() / "filterfiles"
    d.mkdir(parents=True, exist_ok=True)
    out = d / (hashlib.sha1(str(path).encode()).hexdigest()[:16] + Path(path).suffix)
    if not out.exists():
        shutil.copyfile(path, out)
    return str(out)


def model_file() -> str:
    return str(paths.bin_dir() / "bd.rnnn")


def font_file(bold: bool = True) -> str:
    """EG Tessel for text on the picture, or Segoe UI."""
    for name in (("EGTessel-SemiBold.ttf", "EGTessel-Bold.ttf") if bold else ("EGTessel-Regular.ttf",)):
        p = paths.fonts_dir() / name
        if p.exists():
            return str(p)
    win = os.environ.get("WINDIR", r"C:\Windows")
    for name in (("segoeuib.ttf", "segoeui.ttf") if bold else ("segoeui.ttf",)):
        p = Path(win, "Fonts", name)
        if p.exists():
            return str(p)
    return ""


# ---------------------------------------------------------------- sound

def clean_filters(keys: list[str], gate: float | None = None) -> list[str]:
    """The clean-up chosen, in the order that works: rumble out, noise out, gate, evening out, s sounds, presence.
    gate: the gate's threshold (linear), when the microphone test measured one."""
    f = []
    ks = set(keys)
    if "rumble" in ks:
        f.append("highpass=f=80")
    if "strong" in ks and os.path.exists(model_file()):
        f.append(f"arnndn=m={esc(safe_file(model_file()))}")
    elif "light" in ks or "strong" in ks:
        f.append("afftdn=nf=-40:tn=1")
    if "gate" in ks:
        f.append(f"agate=threshold={gate if gate else 0.01:.5f}:ratio=4:attack=5:release=250:range=0.06")
    if "even" in ks:
        f.append("acompressor=threshold=0.1:ratio=3:attack=10:release=200:makeup=2.5")
    if "deess" in ks:
        f.append("deesser=i=0.4")
    if "clear" in ks:
        f.append("equalizer=f=3500:t=q:w=1:g=3")
    if "even" in ks:
        f.append("alimiter=limit=0.89:level=disabled")
    return f


def voice_keys(s) -> list[str]:
    """The microphone's clean-up while recording, from the settings, in the editor's words."""
    keys = [k for k in (s["mic_tone"] or []) if k in ("rumble", "clear", "deess")]
    if s["mic_noise"] in ("light", "strong"):
        keys.append(s["mic_noise"])
    if s["mic_gate"]:
        keys.append("gate")
    if s["mic_even"]:
        keys.append("even")
    return keys


def voice_filters(s, gate: bool = True) -> list[str]:
    """The microphone's clean-up while recording, as filters (its gate at the level the microphone test found).
    gate=False: without the gate (the second microphone: the level found is the first one's)."""
    try:
        level = 10 ** (float(s["mic_gate_db"]) / 20)
    except (TypeError, ValueError):
        level = None
    return clean_filters([k for k in voice_keys(s) if gate or k != "gate"], level)


DUCK = "sidechaincompress=threshold=0.03:ratio=8:attack=20:release=500:makeup=1"   # PC sound down while you talk


def vol_expr(parts: list, base: float = 0.0) -> str:
    """A volume that changes in parts (times in the clip's, base the clip time at 0 here), with 30 ms ramps so a cut
    in the sound doesn't click."""
    expr = "1"
    for a, b, g in sorted(parts, key=lambda p: p[0]):
        a, b, g = float(a) - base, float(b) - base, max(0.0, float(g))
        if b <= 0:
            continue
        inner = f"{g:.4f}+({1 - g:.4f})*max(0\\,1-min(t-{a:.3f}\\,{b:.3f}-t)/0.03)"
        expr = f"if(between(t\\,{a:.3f}\\,{b:.3f})\\,{inner}\\,{expr})"
    return expr


def track_chain(fx: TrackFx | None, base: float = 0.0, preview: bool = False) -> str:
    """One track's own changes, as a filter chain ("" for none): its time, its clean-up, its volume in parts."""
    if fx is None or fx.is_default():
        return ""
    f = []
    if fx.offset:
        if preview:                                     # the player: the sound's own timestamps, moved
            f.append(f"asetpts=PTS{fx.offset:+.4f}/TB")
        elif fx.offset > 0:
            f.append(f"adelay=delays={int(round(fx.offset * 1000))}:all=1")
        else:
            f.append(f"atrim=start={-fx.offset:.4f},asetpts=PTS-STARTPTS")
    f += clean_filters(fx.clean)
    if fx.parts:
        f.append(f"volume='{vol_expr(fx.parts, base)}':eval=frame")
    return ",".join(f)


def music_chain(m: Music, length: float, delay: float = 0.0) -> str:
    """Music: its volume, where it starts (delay, seconds) and its fade at the end of a part this long."""
    f = ["aresample=48000", "aformat=channel_layouts=stereo", f"volume={m.gain:.4f}"]
    d = delay + m.start
    if d > 0:
        f.append(f"adelay=delays={int(round(d * 1000))}:all=1")
    f.append("apad")
    f.append(f"atrim=duration={max(0.05, length):.3f}")
    if m.fade and length > 3:
        f.append(f"afade=t=out:st={length - 2:.3f}:d=2")
    return ",".join(f)


def fades(length: float, d: float, picture: bool = False) -> str:
    if d <= 0 or length <= 2 * d:
        return ""
    name = "fade" if picture else "afade"
    return f"{name}=t=in:st=0:d={d:g},{name}=t=out:st={length - d:.3f}:d={d:g}"


def loudnorm(target: float, measured: dict | None) -> str:
    """Two passes: the first measures (measured None), the second makes it so, in one even step (linear)."""
    base = f"loudnorm=I={target:g}:TP=-1:LRA=11"
    if not measured:
        return base + ":print_format=json"
    try:
        m = {k: float(measured[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (KeyError, ValueError, TypeError):
        return base
    if m["input_i"] < -70:                              # silence: nothing to bring up
        return ""
    return (base + f":measured_I={m['input_i']:.2f}:measured_TP={m['input_tp']:.2f}:measured_LRA={m['input_lra']:.2f}"
            f":measured_thresh={m['input_thresh']:.2f}:offset={m['target_offset']:.2f}:linear=true,aresample=48000")


def parse_loudnorm(stderr: str) -> dict | None:
    i = stderr.rfind("{")
    j = stderr.rfind("}")
    if i < 0 or j < i:
        return None
    try:
        return json.loads(stderr[i:j + 1])
    except ValueError:
        return None


# ---------------------------------------------------------------- picture

def zoom_rect(zoom: tuple | None, w: int, h: int) -> tuple[int, int, int, int] | None:
    """The part of a w × h picture a zoom keeps: (x, y, width, height), even numbers."""
    if not zoom or zoom[0] <= 1.0 or not w or not h:
        return None
    z, cx, cy = zoom
    zw, zh = max(2, int(w / z) // 2 * 2), max(2, int(h / z) // 2 * 2)
    x = int(min(max(0.0, cx * w - zw / 2), w - zw)) // 2 * 2
    y = int(min(max(0.0, cy * h - zh / 2), h - zh)) // 2 * 2
    return x, y, zw, zh


def _smooth(p: str) -> str:
    return f"({p}*{p}*(3-2*{p}))"


def zoom_at_time(edit: Edit, t: float, length: float) -> float:
    """How close the zoom is at t seconds into the part (before its speed): 1 is not at all."""
    if not edit.zoom or edit.zoom[0] <= 1.0:
        return 1.0
    z = edit.zoom[0]
    if edit.zoom_move == "slow":
        p = min(1.0, max(0.0, t / max(0.1, length)))
    elif edit.zoom_move == "at":
        p = min(1.0, max(0.0, (t - edit.zoom_at) / PUNCH))
    else:
        return z
    return 1 + (z - 1) * p * p * (3 - 2 * p)


def zoom_keys_at(keys: list, t: float) -> tuple[float, float, float]:
    """Along points (t, factor, across, down): where the zoom is at t, easing in and out of each point."""
    pts = sorted(tuple(float(v) for v in k) for k in keys)
    if not pts:
        return 1.0, 0.5, 0.5
    if t <= pts[0][0]:
        return pts[0][1], pts[0][2], pts[0][3]
    for a, b in zip(pts, pts[1:]):
        if a[0] <= t < b[0]:
            p = (t - a[0]) / max(1e-6, b[0] - a[0])
            q = p * p * (3 - 2 * p)
            return tuple(a[i] + (b[i] - a[i]) * q for i in (1, 2, 3))
    return pts[-1][1], pts[-1][2], pts[-1][3]


def zoom_now(edit: Edit, t: float, length: float) -> tuple | None:
    """(factor, across, down) at t seconds into the part (before its speed); None with no zoom."""
    if edit.zoom_move == "keys" and edit.zoom_keys:
        return zoom_keys_at(edit.zoom_keys, t)
    if not edit.zoom:
        return None
    return zoom_at_time(edit, t, length), edit.zoom[1], edit.zoom[2]


def _keys_expr(pts: list, i: int, T: str) -> str:
    """One of a point's values (1 factor, 2 across, 3 down) along the points at time T, as FFmpeg works it out."""
    terms = [f"lt({T},{pts[0][0]:.4f})*{pts[0][i]:.4f}"]
    for a, b in zip(pts, pts[1:]):
        if b[0] - a[0] < 1e-4:
            continue
        if abs(b[i] - a[i]) < 1e-6:
            terms.append(f"gte({T},{a[0]:.4f})*lt({T},{b[0]:.4f})*{a[i]:.4f}")
        else:
            p = f"(({T}-{a[0]:.4f})/{b[0] - a[0]:.4f})"
            terms.append(f"gte({T},{a[0]:.4f})*lt({T},{b[0]:.4f})*({a[i]:.4f}+{b[i] - a[i]:.4f}*{_smooth(p)})")
    terms.append(f"gte({T},{pts[-1][0]:.4f})*{pts[-1][i]:.4f}")
    return _balanced(terms)


def moving_zoom(edit: Edit, w: int, h: int, fps: float, length: float) -> list[str]:
    """A zoom that closes in or moves over time, smoothly (a fraction of a pixel at a time): the frames counted at a
    steady rate first, so the n-th is at n / fps seconds."""
    z, cx, cy = edit.zoom
    f = max(1.0, float(fps or 60.0))
    t = f"(in/{f:g})"
    if edit.zoom_move == "keys" and edit.zoom_keys:
        pts = sorted(tuple(float(v) for v in k) for k in edit.zoom_keys)[:ZOOM_KEYS_MAX]
        pts = [(a, max(1.0, min(8.0, zf)), min(1.0, max(0.0, x)), min(1.0, max(0.0, y))) for a, zf, x, y in pts]
        # each corner's expression works out the factor and the centre once (st/ld: kept while it's worked out)
        zs, xs, ys = _keys_expr(pts, 1, t), _keys_expr(pts, 2, t), _keys_expr(pts, 3, t)
        X = f"st(0,{zs});st(1,{xs});max(0,min(W-W/ld(0),ld(1)*W-W/ld(0)/2))"
        Y = f"st(0,{zs});st(2,{ys});max(0,min(H-H/ld(0),ld(2)*H-H/ld(0)/2))"
        XR = f"st(0,{zs});st(1,{xs});max(0,min(W-W/ld(0),ld(1)*W-W/ld(0)/2))+W/ld(0)"
        YB = f"st(0,{zs});st(2,{ys});max(0,min(H-H/ld(0),ld(2)*H-H/ld(0)/2))+H/ld(0)"
        return [f"fps={f:g}", f"perspective=x0='{X}':y0='{Y}':x1='{XR}':y1='{Y}':x2='{X}':y2='{YB}'"
                              f":x3='{XR}':y3='{YB}':interpolation=cubic:eval=frame"]
    if edit.zoom_move == "slow":
        prog = f"min(1,{t}/{max(0.1, length):.4f})"
    else:
        prog = f"min(1,max(0,({t}-{edit.zoom_at:.4f})/{PUNCH:g}))"
    zz = f"(1+{z - 1:.4f}*{_smooth(prog)})"
    ww, hh = f"(W/{zz})", f"(H/{zz})"
    x = f"max(0,min(W-{ww},{cx:.4f}*W-{ww}/2))"
    y = f"max(0,min(H-{hh},{cy:.4f}*H-{hh}/2))"
    return [f"fps={f:g}", f"perspective=x0='{x}':y0='{y}':x1='{x}+{ww}':y1='{y}':x2='{x}':y2='{y}+{hh}'"
                          f":x3='{x}+{ww}':y3='{y}+{hh}':interpolation=cubic:eval=frame"]


def hide_box(box, w: int, h: int) -> tuple:
    """A part hidden, in pixels: ("draw", filter) for a black box, or ("over", filter on its own crop, x, y)."""
    x, y, bw, bh, style = box
    X = int(min(max(0.0, x), 1.0) * w) // 2 * 2
    Y = int(min(max(0.0, y), 1.0) * h) // 2 * 2
    BW = max(8, min(w - X, int(bw * w)) // 2 * 2)
    BH = max(8, min(h - Y, int(bh * h)) // 2 * 2)
    if style == "black":
        return ("draw", f"drawbox=x={X}:y={Y}:w={BW}:h={BH}:color=black:t=fill")
    if style == "pixels":
        n = max(8, min(BW, BH) // 10)
        return ("over", f"crop={BW}:{BH}:{X}:{Y},scale={max(1, BW // n)}:{max(1, BH // n)}:flags=area,"
                        f"scale={BW}:{BH}:flags=neighbor", X, Y)
    r = max(2, min(min(BW, BH) // 4 - 1, max(6, min(BW, BH) // 6)))
    return ("over", f"crop={BW}:{BH}:{X}:{Y},boxblur={r}:3", X, Y)


def hide_graph(hide: list, w: int, h: int) -> str:
    """The parts hidden as one graph with an unnamed input and output (for the editor's player)."""
    out, n = [], 0
    src = ""
    for box in hide:
        f = hide_box(box, w, h)
        n += 1
        if f[0] == "draw":
            out.append(f"{src}{f[1]}[h{n}o]")
        else:
            out.append(f"{src}split[h{n}a][h{n}b]")
            out.append(f"[h{n}b]{f[1]}[h{n}c]")
            out.append(f"[h{n}a][h{n}c]overlay={f[2]}:{f[3]}[h{n}o]")
        src = f"[h{n}o]"
    if not out:
        return ""
    out[-1] = out[-1][:-len(src)]                       # the last one's output is the graph's
    return ";".join(out)


def follow_expr(follow: list, speed: float = 1.0) -> str:
    """Where the upright crop is (0 left…1 right) at the saved part's t, as an FFmpeg expression: straight lines
    between the points (the time is after the speed, so it's turned back first)."""
    pts = sorted((float(t), min(1.0, max(0.0, float(p)))) for t, p in follow)
    if not pts:
        return "0.5"
    if len(pts) == 1:
        return f"{pts[0][1]:.4f}"
    tt = f"(t*{speed:g})" if speed != 1 else "t"
    terms = [f"lt({tt},{pts[0][0]:.3f})*{pts[0][1]:.4f}"]
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t1 - t0 < 1e-4:
            continue
        k = (p1 - p0) / (t1 - t0)
        terms.append(f"gte({tt},{t0:.3f})*lt({tt},{t1:.3f})*({p0:.4f}+{k:.5f}*({tt}-{t0:.3f}))")
    terms.append(f"gte({tt},{pts[-1][0]:.3f})*{pts[-1][1]:.4f}")
    return _balanced(terms)


def _balanced(terms: list[str]) -> str:
    """a+b+c+d as (a+b)+(c+d): FFmpeg's expressions only nest so deep, and a long sum in a row is that deep."""
    if len(terms) == 1:
        return terms[0]
    mid = len(terms) // 2
    return f"({_balanced(terms[:mid])}+{_balanced(terms[mid:])})"


def follow_at(follow: list, t: float) -> float:
    """The same in Python: where the crop is at t (seconds into the part, before its speed)."""
    pts = sorted(follow)
    if not pts:
        return 0.5
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t0 <= t < t1:
            return p0 + (p1 - p0) * (t - t0) / max(1e-6, t1 - t0)
    return pts[-1][1]


def logo_place(logo: Logo, W: int, H: int) -> tuple[int, int, int]:
    """The picture's width and where its top left goes, in the saved picture's pixels."""
    lw = max(8, int(W * min(0.6, max(0.03, logo.size))) // 2 * 2)
    m = int(min(W, H) * 0.04)
    return lw, m, m


def picture_chain(edit: Edit, w: int, h: int, fps: float = 60.0, length: float = 0.0) -> list[str]:
    """Zoom (back to the picture's own size, so everything after it is the same) and colour."""
    f = []
    r = zoom_rect(edit.zoom, w, h)
    if r and edit.zoom_move in ("slow", "at", "keys"):
        f += moving_zoom(edit, w, h, fps, length)
    elif r:
        x, y, zw, zh = r
        f.append(f"crop={zw}:{zh}:{x}:{y},scale={w}:{h}:flags=lanczos")
    if edit.bright or edit.contrast or edit.sat:
        f.append(f"eq=brightness={edit.bright / 100 * 0.25:.3f}:contrast={1 + edit.contrast / 200:.3f}"
                 f":saturation={max(0.0, 1 + edit.sat / 100):.3f}")
    if edit.lut and os.path.exists(edit.lut):
        f.append(f"lut3d=file={esc(safe_file(edit.lut))}")
    if edit.sharpen:
        f.append("unsharp=5:5:0.6:5:5:0")
    return f


def text_filter(t: Text, height: int, textfile: str) -> str:
    """Text on the picture, from a file (so no word needs escaping), in EG Tessel on a soft dark box."""
    size = max(14, int(height * 0.055))
    m = int(height * 0.05)
    pos = {"top": ("(w-text_w)/2", f"{m}"), "bottom": ("(w-text_w)/2", f"h-text_h-{m}"),
           "tl": (f"{m}", f"{m}"), "tr": (f"w-text_w-{m}", f"{m}"),
           "bl": (f"{m}", f"h-text_h-{m}"), "br": (f"w-text_w-{m}", f"h-text_h-{m}")}.get(t.where, ("(w-text_w)/2", f"h-text_h-{m}"))
    font = font_file()
    f = (f"drawtext=textfile={esc(textfile)}:expansion=none:fontsize={size}:fontcolor=white:"
         f"box=1:boxcolor=black@0.45:boxborderw={max(4, size // 3)}:x={pos[0]}:y={pos[1]}")
    if font:
        f += f":fontfile={esc(font)}"
    if t.seconds > 0:
        f += f":enable='lt(t\\,{t.seconds:g})'"
    return f


def subtitles_filter(srt: str, height: int) -> str:
    size = max(12, int(height * 0.045 * 288 / max(1, height)))    # libass sizes against a 288-high script
    f = (f"subtitles=filename={esc(srt)}:force_style='Fontname=EG Tessel,Fontsize={size},Bold=1,BorderStyle=3,"
         f"Outline=1,Shadow=0,BackColour=&H70000000,MarginV=24'")
    if (paths.fonts_dir() / "EGTessel-SemiBold.ttf").exists():     # the app's own font, not installed in Windows
        f += f":fontsdir={esc(paths.fonts_dir())}"
    return f


# ---------------------------------------------------------------- the clip's key pictures (for Same quality)

_kf_cache: dict[str, list[float]] = {}


def keyframes(path: str) -> list[float]:
    """When each key picture of the clip's video is (Same quality can only start a part there)."""
    try:
        key = f"{path}|{os.path.getmtime(path)}"
    except OSError:
        return [0.0]
    if key in _kf_cache:
        return _kf_cache[key]
    out = []
    try:
        r = subprocess.run([paths.ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "packet=pts_time,flags", "-of", "csv=p=0", path], capture_output=True, timeout=120,
                           creationflags=paths.no_window())
        for line in r.stdout.decode("ascii", "replace").splitlines():
            t, _, flags = line.partition(",")
            if "K" in flags:
                try:
                    out.append(float(t))
                except ValueError:
                    pass
    except (OSError, subprocess.TimeoutExpired):
        pass
    out = sorted(out) or [0.0]
    _kf_cache[key] = out
    return out


def key_before(kf: list[float], t: float) -> float:
    best = kf[0] if kf else 0.0
    for k in kf:
        if k <= t + 1e-3:
            best = k
        else:
            break
    return max(0.0, best)
