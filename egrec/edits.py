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

# ---------------------------------------------------------------- the changes

CLEAN = [
    ("strong", "Strong noise removal", "Fans, keyboards and hum go; the voice stays (a model trained on voices)."),
    ("light", "Light noise removal", "Takes steady hiss out."),
    ("gate", "Noise gate", "Silence between words, so the room isn't heard."),
    ("even", "Even out", "Quiet words louder, loud ones not clipped."),
    ("rumble", "Less rumble", "Cuts the lowest sounds: desk knocks, hum, wind."),
    ("clear", "Clearer", "A little more presence, so a voice cuts through."),
    ("deess", "Softer s sounds", "Sharp s and sh sounds turned down."),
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
class Edit:
    keep: list = field(default_factory=list)            # [(start, end)] kept, in the clip's time ([]: the job's part)
    fx: dict = field(default_factory=dict)              # sound track -> TrackFx
    loud: bool = False
    fade: float = 0.0                                   # seconds of fade at each end
    fade_picture: bool = False
    music: Music | None = None
    zoom: tuple | None = None                           # (factor, centre across 0…1, centre down 0…1)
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

    def sound_changed(self) -> bool:
        return (self.loud or self.fade > 0 or self.music is not None
                or any(not f.is_default() for f in self.fx.values()))

    def picture_changed(self) -> bool:
        return bool(self.zoom or self.bright or self.contrast or self.sat or self.lut or self.sharpen or
                    (self.text and self.text.text.strip()) or (self.captions and self.captions_burn) or
                    (self.fade > 0 and self.fade_picture))


# ---------------------------------------------------------------- time: the parts kept

def kept(start: float, end: float, keep: list) -> list[tuple[float, float]]:
    """The parts kept between start and end, in order, joined where they touch; the whole of it if keep is empty."""
    if not keep:
        return [(start, end)]
    out: list[list[float]] = []
    for a, b in sorted((float(a), float(b)) for a, b in keep):
        a, b = max(a, start), min(b, end)
        if b - a < 0.05:
            continue
        if out and a <= out[-1][1] + 1e-3:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out] or [(start, end)]


def kept_seconds(parts: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in parts)


def to_output(parts: list[tuple[float, float]], t: float) -> float | None:
    """A moment of the clip, in the saved part's time (before any speed change); None if it's left out."""
    at = 0.0
    for a, b in parts:
        if a - 1e-6 <= t <= b + 1e-6:
            return at + (t - a)
        at += b - a
    return None


def captions_srt(edit: Edit, parts: list[tuple[float, float]], speed: float = 1.0) -> str:
    """The captions in the saved part's time, as SRT (lines in parts left out are dropped, ones crossing a cut are
    shortened)."""
    def stamp(t: float) -> str:
        ms = int(round(max(0.0, t) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    rows, n = [], 0
    for a, b, words in edit.captions:
        oa, ob = None, None
        for pa, pb in parts:                    # the first and last kept moment of the line
            lo, hi = max(a, pa), min(b, pb)
            if hi - lo > 0.05:
                if oa is None:
                    oa = to_output(parts, lo)
                ob = to_output(parts, hi)
        if oa is None or ob is None or not str(words).strip():
            continue
        n += 1
        rows.append(f"{n}\n{stamp(oa / speed)} --> {stamp(ob / speed)}\n{str(words).strip()}\n")
    return "\n".join(rows)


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


def picture_chain(edit: Edit, w: int, h: int) -> list[str]:
    """Zoom (back to the picture's own size, so everything after it is the same) and colour."""
    f = []
    r = zoom_rect(edit.zoom, w, h)
    if r:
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
