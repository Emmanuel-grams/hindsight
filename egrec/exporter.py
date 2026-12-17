"""Saving a part of a clip: as it is (no new encoding), again in high quality, small enough for where it's going
(Discord, WhatsApp, X…), as a GIF, or its sound alone. Upright 9:16 for TikTok, Shorts and Reels (cropped, or with
blurred sides), and slower or faster, when it's encoded again."""
from __future__ import annotations

import dataclasses
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import children, edits, encoders, i18n, paths
from .i18n import tr
from .sequence import as_part

PRESETS = {
    "copy": (tr("Same quality"), tr("No new encoding, so it's instant. Starts on the nearest second before.")),
    "high": (tr("High quality"), tr("Cut to the exact frame and encoded again on the graphics card.")),
    "share": (tr("For sharing"), tr("Small enough for where it's going, and plays everywhere.")),
    "gif": (tr("GIF"), tr("A moving picture without sound, for chats and pages that take no video.")),
    "audio": (tr("Sound only"), tr("What you hear, one track, or each track in a file of its own: MP3, M4A, WAV or FLAC.")),
}
AUDIO_FORMATS = [("mp3", tr("MP3")), ("m4a", tr("M4A (AAC)")), ("wav", tr("WAV")), ("flac", tr("FLAC"))]
AUDIO_NOTES = {"mp3": tr("MP3 plays everywhere (about 190 kbit/s)."),
               "m4a": tr("M4A keeps a single track exactly as it was recorded, with no new encoding."),
               "wav": tr("WAV isn't compressed: about 10 MB a minute, and every editor opens it."),
               "flac": tr("FLAC loses nothing and is about half the size of WAV.")}
SOUND = {"all": tr("Every track"), "mix": tr("PC sound and microphone together"), "system": tr("PC sound only"),
         "mic": tr("Microphone only"), "none": tr("No sound")}
SPEEDS = [(0.25, tr("0.25× (slow motion)")), (0.5, tr("0.5× (slow motion)")), (1.0, tr("Normal speed")), (2.0, tr("2× (faster)"))]
GIF_WIDTHS = [(320, tr("320 px wide")), (480, tr("480 px wide")), (640, tr("640 px wide"))]
GIF_FPS = [(10, tr("10 fps")), (15, tr("15 fps")), (20, tr("20 fps")), (25, tr("25 fps"))]


@dataclass(frozen=True)
class Target:
    key: str
    name: str           # in the list
    tag: str            # in the saved file's name
    limit_mb: int       # 0: no limit; -1: the size chosen beside it
    short: int          # the picture's short side at most (0: as it is)
    fps: int            # frames a second at most (0: as it is)
    longest: int        # seconds at most (0: any length); only said, since some accounts may post longer
    vertical: bool
    note: str


# Limits as the sites state them (December 2026): Discord's File Attachments FAQ, WhatsApp's help pages, X's help on
# video lengths. YouTube and the upright sites have no limit worth meeting: their recommended upload quality instead.
TARGETS = [
    Target("discord", "Discord", "Discord", 20, 0, 60, 0, False,
           tr("Under 20 MB, what Discord takes without Nitro.")),
    Target("nitro_basic", tr("Discord with Nitro Basic"), tr("Discord"), 50, 0, 60, 0, False, tr("Under 50 MB.")),
    Target("nitro", tr("Discord with Nitro"), tr("Discord"), 500, 0, 60, 0, False, tr("Under 500 MB.")),
    Target("whatsapp", tr("WhatsApp"), tr("WhatsApp"), 100, 720, 30, 0, False,
           tr("720p at 30 frames a second, under 100 MB: WhatsApp makes bigger videos smaller anyway.")),
    Target("email", tr("Email"), "email", 18, 1080, 30, 0, False,
           tr("Under 18 MB, so it fits a 25 MB mail once it's attached.")),
    Target("x", "X", "X", 512, 1080, 60, 140, False,
           tr("1080p, under 512 MB. Without Premium, X takes up to 2:20.")),
    Target("youtube", tr("YouTube"), tr("YouTube"), 0, 0, 0, 0, False,
           tr("The quality YouTube recommends for uploads, at the clip's own size.")),
    Target("vertical", tr("TikTok, Shorts and Reels"), "upright", 0, 1080, 60, 0, True,
           tr("Upright 1080 × 1920, in the quality those sites recommend.")),
    Target("custom", tr("Another size"), "", -1, 0, 60, 0, False, tr("Under the size you choose.")),
]
TARGET = {t.key: t for t in TARGETS}

# HDR (PQ, BT.2020) to SDR (BT.709): what players and sites show right
TONEMAP = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv")
# an HDR picture kept HDR in a file made on the way (a stretch played backwards): its colours said, for TONEMAP
HDR_KEEP = ["-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]


@dataclass
class Job:
    source: str
    start: float
    end: float
    preset: str = "copy"                # copy | high | share | gif | audio
    limit_mb: int = 20                  # "Another size"
    sound: str = "all"
    tracks: list | None = None          # titles of the source's sound tracks, in order
    width: int = 0
    height: int = 0
    fps: float = 60.0
    target: str = "discord"             # TARGETS, for share
    shape: str = "keep"                 # keep | vertical | square | portrait (edits.SHAPES)
    fill: str = "crop"                  # a picture of another shape: crop | blur | bars | split (edits.FILLS)
    crop_pos: float = 0.5               # cropped to the shape: 0 the left (or top) edge … 1 the right (or bottom)
    speed: float = 1.0
    gif_width: int = 480
    gif_fps: int = 15
    hdr: bool = False                   # the source is HDR: saved in SDR (everything but "Same quality")
    audio_format: str = "mp3"           # Sound only: AUDIO_FORMATS
    edit: edits.Edit = field(default_factory=edits.Edit)    # parts left out, sound and picture changes
    dest: str = ""                      # the file to make (Save as, or Save over the clip); "" beside the source
    draft: bool = False                 # quick, for the editor's player (a Matroska file, its sound as it is)

    @property
    def tgt(self) -> Target:
        return TARGET.get(self.target, TARGETS[0])

    @property
    def aspect(self) -> float:
        """The saved picture's width over height when it's framed to a shape (upright, square, 4:5), 0 as it is."""
        if self.preset in ("copy", "audio"):
            return 0.0
        if self.preset == "share" and self.tgt.vertical:
            return edits.ASPECT["vertical"]
        return edits.ASPECT.get(self.shape, 0.0)

    @property
    def vertical(self) -> bool:
        """Framed to a shape of its own (upright 9:16, square or 4:5), not the picture's."""
        return self.aspect > 0

    @property
    def split(self) -> bool:
        """Two parts of the picture one above the other (only in a frame taller than it's wide)."""
        return self.vertical and self.fill == "split" and self.aspect < 1 and self.edit.split is not None

    @property
    def pic_size(self) -> tuple[int, int]:
        """The picture's size after the free crop."""
        return edits.cropped_size(self.edit, self.width or 1920, self.height or 1080)

    @property
    def limit(self) -> int:
        """The size limit in MB (0: none)."""
        if self.preset != "share":
            return 0
        return self.limit_mb if self.tgt.limit_mb < 0 else self.tgt.limit_mb

    @property
    def parts(self) -> list:
        """The parts kept (Part), in the clip's time: the whole of start…end unless some were left out. Same quality
        copies the picture as it was recorded: each part plays as recorded there, and stills are left out."""
        got = edits.kept(self.start, self.end, self.edit.keep)
        if self.preset == "copy" and not edits.plain_parts(got):
            got = edits.kept(self.start, self.end, [(p[0], p[1]) for p in got if not p.hold])
        return got

    @property
    def plays_as_recorded(self) -> bool:
        """Every part at its own speed, forwards, none a still (as the editor's timeline asks; Same quality can't)."""
        return edits.plain_parts(edits.kept(self.start, self.end, self.edit.keep))

    @property
    def kept_seconds(self) -> float:
        return max(0.05, edits.kept_seconds(self.parts))

    @property
    def out_seconds(self) -> float:
        speed = self.speed if self.preset != "copy" else 1.0
        return self.kept_seconds / max(0.05, speed)

    @property
    def codec(self) -> str:
        """H.264 plays everywhere; HEVC or AV1 only where they were chosen: High quality and YouTube."""
        if self.preset == "high" or (self.preset == "share" and self.tgt.key == "youtube"):
            return self.edit.codec if self.edit.codec in ("h264", "hevc", "av1") else "h264"
        return "h264"


def _speed_text(speed: float) -> str:
    return f"{speed:g}x"


def out_path(job: Job) -> Path:
    if job.dest:
        return Path(job.dest)
    src = Path(job.source)
    if job.preset == "copy":
        tags = ["cut"]
    elif job.preset == "high":
        tags = ["edit"]
    elif job.preset == "gif":
        tags = ["GIF"]
    else:
        tags = [job.tgt.tag or f"{job.limit} MB"]
    if job.vertical and not (job.preset == "share" and job.tgt.vertical):
        tags.append(edits.SHAPE_TAG.get(job.shape, "upright"))
    if job.preset != "copy" and job.speed != 1:
        tags.append(_speed_text(job.speed))
    tag = ", ".join(tags)
    ext = ".gif" if job.preset == "gif" else ".mp4"
    return _free(src, tag, ext)


def _free(src: Path, tag: str, ext: str, taken=()) -> Path:
    """"name (tag).ext" beside the source, or "name (tag 2).ext"… if that's there."""
    base = src.with_name(f"{src.stem} ({tag}){ext}")
    if not base.exists() and base not in taken:
        return base
    i = 2
    while True:
        p = src.with_name(f"{src.stem} ({tag} {i}){ext}")
        if not p.exists() and p not in taken:
            return p
        i += 1


def sound_paths(job: Job) -> list[tuple[Path, int | None, str]]:
    """Sound only: the files it makes, (path, the track or None for a mix, its title)."""
    src = Path(job.source)
    titles = list(job.tracks or [])
    kind, parts = _chosen(job)
    ext = "." + (job.audio_format if job.audio_format in dict(AUDIO_FORMATS) else "mp3")
    speed = f", {_speed_text(job.speed)}" if job.speed != 1 else ""
    if kind == "none":
        return []
    if kind == "all" and len(titles) <= 1:
        kind, parts = "one", [(0, 1.0)]
    out, taken = [], []
    pick = [(i, titles[i] if i < len(titles) else "sound") for i, _ in parts] if kind in ("all", "one") else [(None, "sound")]
    if job.dest and len(pick) == 1:                 # the file chosen
        return [(Path(job.dest).with_suffix(ext), pick[0][0], pick[0][1])]
    if job.dest:                                    # a file for each track, named after the one chosen
        src = Path(job.dest)
    for i, title in pick:
        p = _free(src, safe_tag(title if len(titles) > 1 or i is None else "sound") + speed, ext, taken)
        taken.append(p)
        out.append((p, i, title))
    return out


def safe_tag(text: str) -> str:
    return "".join(c for c in text if c not in '<>:"/\\|?*').strip() or "sound"


def video_codec(path: str) -> str:
    """The first picture's format ("h264", "hevc"…), "" when it can't be read."""
    try:
        r = subprocess.run([paths.ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name", "-of", "default=nw=1:nk=1", path], capture_output=True, timeout=30,
                           creationflags=paths.no_window())
        return r.stdout.decode("ascii", "replace").strip().lower()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def apple_tag(codec: str) -> list[str]:
    """HEVC copied into MP4 marked hvc1, as Apple's players need: FFmpeg marks it hev1 otherwise, which iPhones, Macs
    and the apps that use their player (Discord's, on iPhone) won't play."""
    return ["-tag:v", "hvc1"] if codec == "hevc" else []


def needs_apple_tag(path: str) -> bool:
    """An MP4 or MOV whose HEVC picture is marked hev1 (as FFmpeg marks it), which iPhones and Macs won't play: read
    from the file's index, without FFmpeg (quick enough for a menu)."""
    if os.path.splitext(path)[1].lower() not in (".mp4", ".mov", ".m4v"):
        return False
    try:
        with open(path, "rb") as f:
            end = os.fstat(f.fileno()).st_size
            at = 0
            while at + 8 <= end:
                f.seek(at)
                head = f.read(16)
                size, kind = int.from_bytes(head[:4], "big"), head[4:8]
                body = 8
                if size == 1 and len(head) >= 16:
                    size, body = int.from_bytes(head[8:16], "big"), 16
                elif size == 0:
                    size = end - at
                if size < body:
                    return False
                if kind == b"moov":
                    if size > 256 << 20:
                        return False
                    f.seek(at + body)
                    moov = f.read(size - body)
                    return b"hev1" in moov and b"hvcC" in moov
                at += size
    except OSError:
        pass
    return False


def retag_for_apple(path: str) -> str:
    """The clip's HEVC marked hvc1 in place: copied as it is (no new encoding, nothing about the picture or sound
    changes), its tracks, names and date kept. "" when done, else why not."""
    src = Path(path)
    tmp = src.with_name("~" + src.stem + ".hvc1" + src.suffix)
    st = os.stat(src)
    try:
        r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
                            "-map", "0", "-c", "copy", "-map_metadata", "0", "-tag:v", "hvc1", "-movflags", "+faststart",
                            str(tmp)], capture_output=True, creationflags=paths.no_window())
        if r.returncode or not tmp.exists() or tmp.stat().st_size < st.st_size // 2:
            raise OSError(r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["FFmpeg stopped."])
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))         # the clip list's order and date stay as they were
        for n in range(12):                                         # a player may hold it a moment longer
            try:
                os.replace(tmp, src)
                return ""
            except PermissionError:
                if n == 11:
                    raise
                time.sleep(0.25)
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        detail = e.args[0] if e.args and isinstance(e.args[0], list) else [str(e)]
        return str(detail[0] if detail else e)
    return ""


def _names(titles: list[str]) -> list[str]:
    """Track names for the file being written, so players still show "PC sound", "Microphone", "Discord"."""
    out = []
    for i, t in enumerate(titles):
        out += [f"-metadata:s:a:{i}", f"title={t}", f"-metadata:s:a:{i}", f"handler_name={t}"]
    return out


def sound_key(sound: str, titles: list[str]) -> str:
    """The sound choice in today's words: "all", "none", "t:2" (one track) or "mix:0,2@0.5,3" (tracks mixed into one,
    each at its volume, 1 when it isn't given). Older choices by name ("mix", "system", "mic") become the track with
    that name."""
    if sound in ("all", "none") or sound.startswith(("t:", "mix:")):
        return sound
    want = {"mix": "PC sound and microphone", "system": "PC sound", "mic": "Microphone"}.get(sound, "")
    return f"t:{titles.index(want)}" if want in titles else "all"


def _chosen(job: Job) -> tuple[str, list[tuple[int, float]]]:
    """("none" | "all" | "one" | "mix", the tracks with their volumes). One track at another volume is a mix of one."""
    titles = list(job.tracks or [])
    n = len(titles)
    sound = sound_key(job.sound, titles)
    if sound == "none" or job.preset == "gif":
        return "none", []
    if sound == "all" or n <= 1:
        return "all", [(i, 1.0) for i in range(max(n, 1))]
    parts = []
    for v in sound.split(":", 1)[1].split(","):
        i, _, g = v.partition("@")
        try:
            i, g = int(i), float(g) if g else 1.0
        except ValueError:
            continue
        if 0 <= i < n and g > 0:
            parts.append((i, g))
    if not parts:
        return "none", []
    return ("one", parts) if len(parts) == 1 and abs(parts[0][1] - 1.0) < 1e-6 else ("mix", parts)


def mix_name(titles: list[str], parts: list[tuple[int, float]], shown: bool = False) -> str:
    """The tracks mixed, in words: in the saved file in English (as its tracks are named), `shown` in the user's."""
    if shown:
        names = [i18n.name(titles[i]) + (tr(" at {percent} %", percent=round(g * 100)) if abs(g - 1.0) > 0.005 else "")
                 for i, g in parts]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + tr(" and ") + names[-1]
    names = [titles[i] + (f" at {round(g * 100)} %" if abs(g - 1.0) > 0.005 else "") for i, g in parts]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _atempo(speed: float) -> str:
    """atempo takes 0.5…2 at a time: 0.25 is 0.5 twice."""
    parts = []
    s = speed
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    if abs(s - 1.0) > 1e-6:
        parts.append(f"atempo={s:g}")
    return ",".join(parts)


# ---------------------------------------------------------------- the filter graph

class _Graph:
    """A filter graph being put together, each pad named once."""

    def __init__(self):
        self.parts: list[str] = []
        self.n = 0

    def label(self, p: str) -> str:
        self.n += 1
        return f"[{p}{self.n}]"

    def add(self, s: str):
        self.parts.append(s)

    def chain(self, src: str, filters, p: str = "x") -> str:
        f = filters if isinstance(filters, str) else ",".join(x for x in filters if x)
        if not f:
            return src
        out = self.label(p)
        self.add(f"{src}{f}{out}")
        return out

    def split(self, src: str, n: int, audio: bool = True) -> list[str]:
        if n <= 1:
            return [src]
        outs = [self.label("s") for _ in range(n)]
        self.add(f"{src}{'asplit' if audio else 'split'}={n}{''.join(outs)}")
        return outs

    def mix(self, srcs: list[tuple[str, float]]) -> str:
        """Pads, each at its volume, as one."""
        if len(srcs) == 1:
            lab, gain = srcs[0]
            return lab if abs(gain - 1.0) < 1e-6 else self.chain(lab, f"volume={gain:.4f}", "m")
        ins = [lab if abs(gain - 1.0) < 1e-6 else self.chain(lab, f"volume={gain:.4f}", "m") for lab, gain in srcs]
        out = self.label("mx")
        self.add(f"{''.join(ins)}amix=inputs={len(ins)}:normalize=0:duration=longest:dropout_transition=0{out}")
        return out

    def text(self) -> str:
        return ";".join(self.parts)


def _outputs(job: Job, first_only: bool) -> tuple[str, list[tuple[list[tuple[int, float]], str]]]:
    """The sound tracks written: each the source tracks mixed into it (track, volume) and its title. With every track
    kept, the track of PC sound and microphone together is made again from the two when either was changed (a silenced
    part of the microphone is silent there too)."""
    titles = list(job.tracks or [])
    kind, parts = _chosen(job)
    if kind == "none":
        return "none", []
    idx = {t: i for i, t in enumerate(titles)}
    mixed, sys_, mic = (idx.get("PC sound and microphone"), idx.get("PC sound"), idx.get("Microphone"))
    srcs = [i for i in (sys_, mic, idx.get("Microphone 2"), idx.get("Capture card")) if i is not None]   # the mix's
    changed = lambda i: i is not None and not job.edit.fx.get(i, edits.TrackFx()).is_default()   # noqa: E731
    again = mixed is not None and sys_ is not None and mic is not None and any(changed(i) for i in srcs)
    remix = [(i, 1.0) for i in srcs]
    if kind == "all" and (first_only or len(titles) <= 1):
        if again and mixed == 0:
            return "mix", [(remix, titles[0])]
        kind, parts = "one", [(0, 1.0)]
    if kind == "all":
        return "all", [(remix if again and i == mixed else [(i, 1.0)], t) for i, t in enumerate(titles)]
    if kind == "one":
        return "one", [(parts, titles[parts[0][0]] if titles else "Sound")]
    return "mix", [(parts, mix_name(titles, parts) if titles else "Sound")]


def ordered(parts: list[tuple[float, float]]) -> bool:
    """The parts in the recording's own order, none over another."""
    return all(parts[i][1] <= parts[i + 1][0] + 1e-3 for i in range(len(parts) - 1))


REVERSE_BYTES = 400e6       # the most a stretch played backwards keeps in memory while it's made (its pictures)


def reverse_chunk(w: int, h: int, fps: float) -> float:
    """How long each piece of a stretch played backwards is made at a time (FFmpeg keeps all its pictures until the
    end of each): 2 s or so of 1080p, half a second of 4K."""
    frames = REVERSE_BYTES / max(1.0, (w or 1920) * (h or 1080) * 3.0)
    return max(0.25, min(4.0, frames / max(1.0, float(fps or 60.0))))


def chunks_back(a: float, b: float, each: float, fps: float = 60.0) -> list[tuple[float, float]]:
    """a…b in pieces of about each seconds, the last first (played backwards, one after another). Where two meet is
    half way between two frames, so each frame is in one piece only."""
    n = max(1, int(math.ceil((b - a) / max(0.05, each) - 1e-6)))
    fps = max(1.0, float(fps or 60.0))
    edges = [a] + [(math.floor((a + (b - a) * k / n) * fps) + 0.5) / fps for k in range(1, n)] + [b]
    edges = [x for i, x in enumerate(edges) if i in (0, n) or a < x < b]
    return [(edges[k], edges[k + 1]) for k in range(len(edges) - 2, -1, -1) if edges[k + 1] > edges[k]]


def _at(x: float) -> float:
    """A time as it's given to FFmpeg's -ss (to the millisecond), so a trim worked out from it is exact."""
    return round(max(0.0, x), 3)


def seg_video(a: float, b: float, how: tuple | None, fps: float = 60.0, smooth: bool = False) -> list[str]:
    """One part's picture from its input (a…b: seconds into it), as it plays: how (speed, backwards, still seconds[,
    made: from pieces made on the way, its frames timed again one after another]) or None (as recorded)."""
    if how is None:
        return [f"trim=start={a:.4f}:end={b:.4f}", "setpts=PTS-STARTPTS"]
    speed, back, hold = how[:3]
    if len(how) > 3 and how[3]:
        r = max(1.0, fps or 60)         # (a time base a frame is a whole number of: no rounding to undo later)
        return [f"settb=1/{max(1, round(r * 1000))}", f"setpts=N/({r:g}*TB)", f"trim=start={a:.4f}:end={b:.4f}",
                "setpts=PTS-STARTPTS",
                *seg_video(0.0, b - a, (speed, back, 0.0), fps, smooth)[2:]]
    if hold:
        return [f"trim=start={a:.4f}", "setpts=PTS-STARTPTS", "trim=end_frame=1",
                f"tpad=stop_mode=clone:stop_duration={hold + 0.1:.4f}", f"trim=duration={hold:.4f}",
                "setpts=PTS-STARTPTS"]
    f = [f"trim=start={a:.4f}:end={b:.4f}", "setpts=PTS-STARTPTS"]
    if back:
        f.append("reverse")
    if speed != 1:
        f.append(f"setpts=(PTS-STARTPTS)/{speed:g}")
        if smooth and speed < 1:
            f.append(f"minterpolate=fps={max(1.0, fps or 60):g}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1")
        elif speed > 1:         # the frames dropped here, evenly (once joined, their times are rounded to the µs, and
            f.append(f"fps={max(1.0, fps or 60):g}")       # which of two frames is nearer a later frame comes and goes)
    return f


def seg_audio(a: float, b: float, how: tuple | None) -> list[str]:
    """One part's sound from its input, as it plays (a still: silence as long)."""
    if how is None:
        return [f"atrim=start={a:.4f}:end={b:.4f}", "asetpts=PTS-STARTPTS"]
    speed, back, hold = how[:3]
    if len(how) > 3 and how[3]:
        return ["asettb=1/sr", "asetpts=N/SR/TB", *seg_audio(a, b, (speed, back, 0.0))]
    if hold:
        return [f"atrim=start={a:.4f}:end={a + 0.02:.4f}", "asetpts=PTS-STARTPTS", "volume=0",
                f"apad=whole_dur={hold:.4f}", f"atrim=duration={hold:.4f}"]
    f = [f"atrim=start={a:.4f}:end={b:.4f}", "asetpts=PTS-STARTPTS"]
    if back:
        f.append("areverse")
    if speed != 1:
        f.append(_atempo(speed))
    return f


def piece_inputs(job: Job, parts: list, first: int, prepared: dict | None = None) -> tuple[list[str], list[tuple]]:
    """The recording as FFmpeg inputs for these parts, numbered from first: (arguments, [(input, the clip's time at
    its start, the part's start and end in its time, how it plays)]); how: None as recorded, else (speed, backwards,
    still seconds). Parts in the recording's order are taken in turn from one input; parts in another order (moved,
    or a piece used twice) get an input each, so none waits in memory while an earlier one is saved, and so does a
    part played another way. Those inputs start a little early and end a little late, for a track moved in time.
    prepared: {part's index: a concat list of it already played backwards (its tracks' own changes made)}."""
    if not parts:
        return [], []
    parts = [as_part(p) for p in parts]
    if ordered(parts) and all(p.plain for p in parts):
        s, e = _at(parts[0][0]), parts[-1][1]
        return (["-ss", f"{s:.3f}", "-t", f"{max(0.05, e - s):.3f}", "-i", job.source],
                [(str(first), s, a - s, b - s, None) for a, b in parts])
    pad = 0.5 + max([abs(f.offset) for f in job.edit.fx.values()] + [0.0])
    args, ins = [], []
    n = first
    run: list = []                                      # parts as recorded that follow on: one input

    def flush():
        nonlocal n, run
        if run:
            s = _at(run[0][0] - pad)
            args.extend(["-ss", f"{s:.3f}", "-t", f"{run[-1][1] + pad - s:.3f}", "-i", job.source])
            ins.extend((str(n), s, a - s, b - s, None) for a, b in run)
            n += 1
        run = []

    for j, p in enumerate(parts):
        a, b = p
        if p.plain:
            if run and run[-1][1] <= a + 1e-3:
                run.append(p)
            else:
                flush()
                run = [p]
            continue
        flush()
        if p.hold:
            s = _at(a - 0.25)
            args += ["-ss", f"{s:.3f}", "-t", f"{a - s + 0.5:.3f}", "-i", job.source]
            ins.append((str(n), s, a - s, a - s + 0.04, (1.0, False, p.hold)))
        elif p.back and prepared and j in prepared:     # made backwards already: played at its speed
            args += ["-f", "concat", "-safe", "0", "-i", prepared[j]]
            ins.append((str(n), None, 0.0, b - a, (p.speed, False, 0.0, True)))
        else:
            s = _at(a - pad)
            args += ["-ss", f"{s:.3f}", "-t", f"{b + pad - s:.3f}", "-i", job.source]
            ins.append((str(n), s, a - s, b - s, (p.speed, p.back, 0.0)))
        n += 1
    flush()
    return args, ins


def _sound(g: _Graph, job: Job, ins: list[tuple], first_only: bool, music_in: str | None,
           video: bool, sfx: dict | None = None) -> tuple[str | None, str, list[tuple[str, str]]]:
    """The sound (and the picture's parts) from the inputs piece_inputs made: each track's own changes, the parts
    joined in order, then mixed as chosen, with the music and the sound effects (sfx: each file's input). Returns
    (the picture's pad after the parts, the kind, [(pad, title)])."""
    kind, outs = _outputs(job, first_only)
    uses: dict[int, int] = {}
    for mix, _ in outs:
        for i, _g in mix:
            uses[i] = uses.get(i, 0) + 1
    duck = None                                         # the microphone's track, once more, to make the music quieter
    m = job.edit.music
    if m is not None and m.duck and music_in is not None and kind != "none" and "Microphone" in (job.tracks or []):
        mi = job.tracks.index("Microphone")
        if any(i == mi and gain > 0 for mix, _ in outs for i, gain in mix):
            duck = mi
            uses[mi] = uses.get(mi, 0) + 1
    order = sorted(uses)
    fx = lambda i, base: edits.track_chain(job.edit.fx.get(i), base)     # noqa: E731
    vpad = None
    if len({x[0] for x in ins}) <= 1 and all(len(x) < 5 or x[4] is None for x in ins):    # one input: each part
        ain, base = (ins[0][0], ins[0][1]) if ins else ("0", 0.0)                        # trimmed from it in turn
        rel = [(x[2], x[3]) for x in ins]
        vpad = f"[{ain}:v:0]" if video else None
        labels = {i: g.chain(f"[{ain}:a:{i}]", fx(i, base), "t") for i in order}
        whole = len(rel) == 1 and rel[0][0] < 0.0005
        if not whole and (labels or vpad):
            k = len(rel)
            vs = g.split(vpad, k, audio=False) if vpad else []
            per = {i: g.split(labels[i], k) for i in order}
            segs = ""
            for j, (a, b) in enumerate(rel):
                if vpad:
                    segs += g.chain(vs[j], f"trim=start={a:.4f}:end={b:.4f},setpts=PTS-STARTPTS", "v")
                for i in order:
                    segs += g.chain(per[i][j], f"atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS", "a")
            vc = g.label("vc") if vpad else ""
            ac = {i: g.label("c") for i in order}
            g.add(f"{segs}concat=n={k}:v={1 if vpad else 0}:a={len(order)}{vc}{''.join(ac[i] for i in order)}")
            vpad = vc or vpad
            labels = ac
    else:                                               # an input for each part (or for parts that follow on)
        segs = ""
        users: dict[str, int] = {}
        for x in ins:
            users[x[0]] = users.get(x[0], 0) + 1
        vsrc: dict[str, list[str]] = {}
        asrc: dict[tuple, list[str]] = {}
        for n, k in users.items():
            x = next(y for y in ins if y[0] == n)
            base, how = x[1], x[4] if len(x) > 4 else None
            if video:
                vsrc[n] = g.split(f"[{n}:v:0]", k, audio=False)
            for i in order:                             # (a still: silence; made backwards: changed already)
                chain = fx(i, base) if base is not None and not (how and how[2]) else ""
                asrc[(n, i)] = g.split(g.chain(f"[{n}:a:{i}]", chain, "t"), k)
        smooth, rate = bool(job.edit.smooth), float(job.fps or 60.0)
        for x in ins:
            n, _base, a, b = x[:4]
            how = x[4] if len(x) > 4 else None
            if video:
                segs += g.chain(vsrc[n].pop(0), seg_video(a, b, how, rate, smooth), "v")
            for i in order:
                segs += g.chain(asrc[(n, i)].pop(0), seg_audio(a, b, how), "a")
        vc = g.label("vc") if video else ""
        ac = {i: g.label("c") for i in order}
        if video or order:
            g.add(f"{segs}concat=n={len(ins)}:v={1 if video else 0}:a={len(order)}{vc}"
                  f"{''.join(ac[i] for i in order)}")
        vpad = vc or None
        labels = ac
    avail = {i: g.split(labels[i], uses[i]) for i in labels}
    length = job.kept_seconds
    mus = None
    if job.edit.music and music_in is not None and kind != "none":
        mus = g.chain(f"[{music_in}:a:0]", edits.music_chain(job.edit.music, length), "mu")
        if duck is not None:
            sc = g.chain(avail[duck].pop(), edits.STEREO, "sc")
            dk = g.label("dk")
            g.add(f"{mus}{sc}{edits.DUCK}{dk}")
            mus = dk
    effects = None                                      # the sound effects, together
    wanted = [x for x in job.edit.sounds if sfx and x.path in sfx] if kind != "none" else []
    if wanted:
        uses_f: dict[str, list[str]] = {}
        for x in wanted:
            uses_f.setdefault(x.path, []).append("")
        for path, u in uses_f.items():
            uses_f[path] = g.split(f"[{sfx[path]}:a:0]", len(u))
        effects = g.mix([(g.chain(uses_f[x.path].pop(0), edits.sounds_chain(x, length), "fx"), 1.0) for x in wanted])
        if len(wanted) > 1:                             # (mixed: as long as the longest, which is the part)
            effects = g.chain(effects, f"atrim=duration={max(0.05, length):.3f}", "fx")
    result = []
    for n, (mix, title) in enumerate(outs):
        srcs = [(avail[i].pop(0), gain) for i, gain in mix]
        if mus and kind != "all" and n == 0:
            srcs.append((mus, 1.0))
            title = f"{title} and music"                # track names in the file stay English
        if effects and kind != "all" and n == 0:
            srcs.append((effects, 1.0))
        result.append((g.mix(srcs), title))
    if mus and kind == "all":
        result.append((mus, "Music"))
    if effects and kind == "all":
        result.append((effects, "Sound effects"))
    return vpad, kind, result


def _sound_tail(g: _Graph, job: Job, outs: list[tuple[str, str]], measured: dict | None, target: float,
                measure: bool = False) -> list[tuple[str, str]]:
    """After the mix, in the saved part's time: the speed, the fades, and the loudness (one track only)."""
    speed = job.speed if job.preset != "copy" else 1.0
    tail = [_atempo(speed) if speed != 1 else "", edits.fades(job.out_seconds, job.edit.fade)]
    res = []
    for lab, title in outs:
        f = list(tail)
        if job.edit.loud and len(outs) == 1:
            f.append(edits.loudnorm(target, None if measure else measured))
        res.append((g.chain(lab, f, "o"), title))
    return res


def _picture(g: _Graph, job: Job, p: Plan, video: str, textfile: str = "", srt: str = "", ass: str = "",
             hist: dict | None = None, layer: str | None = None) -> str:
    """The picture, from its pad (the parts already joined) to [v]: HDR to SDR, zoom and colour, the speed, the frame
    rate, its size and shape, then text, burned-in captions and fades in the saved part's time."""
    pre = []
    if job.hdr:
        pre.append(TONEMAP)
    for box in job.edit.hide:                       # parts hidden: on the picture as recorded, before anything else
        f = edits.hide_box(box, job.width, job.height)
        if f[0] == "draw":
            video = g.chain(video, f[1], "hd")
        else:
            a, b = g.split(video, 2, audio=False)
            c, o = g.label("hc"), g.label("ho")
            g.add(f"{b}{f[1]}{c}")
            g.add(f"{a}{c}overlay={f[2]}:{f[3]}{o}")
            video = o
    cr = edits.crop_px(job.edit.crop, job.width, job.height)
    if cr:                                          # the free crop: the rest works on the part kept
        pre.append(f"crop={cr[2]}:{cr[3]}:{cr[0]}:{cr[1]}")
    pw, ph = job.pic_size
    edit = job.edit
    if job.split:                                   # two parts: their boxes say what's seen, no zoom
        edit = dataclasses.replace(edit, zoom=None, zoom_move="", zoom_keys=[])
    pre += edits.picture_chain(edit, pw, ph, job.fps or 60.0, job.kept_seconds)
    if job.speed != 1:
        pre.append(f"setpts=(PTS-STARTPTS)/{job.speed:g}")
        if job.edit.smooth and job.speed < 1:
            pre.append(f"minterpolate=fps={max(1.0, job.fps or 60):g}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1")
    if job.preset != "high" or job.speed != 1 or job.edit.fps or not edits.plain_parts(job.parts):
        pre.append(f"fps={p.fps:g}")
    head = g.chain(video, pre, "p")
    W, H = p.width, p.height
    pic = g.label("pic")
    if job.split:
        g.add(f"{head}{edits.split_graph(job.edit.split, pw, ph, W, H)}{pic}")
    elif job.vertical and job.fill == "blur":
        bw, bh = _even(W / 10), _even(H / 10)
        bg0, fg0 = g.split(head, 2, audio=False)
        bg, fg = g.label("bg"), g.label("fg")
        g.add(f"{bg0}scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=6:2,"
              f"scale={W}:{H},eq=brightness=-0.05{bg}")
        g.add(f"{fg0}scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos{fg}")
        g.add(f"{bg}{fg}overlay=(W-w)/2:(H-h)/2{pic}")
    elif job.vertical and job.fill == "bars":
        g.add(f"{head}scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1{pic}")
    elif job.vertical:
        pos = min(1.0, max(0.0, job.crop_pos))
        where = edits.follow_expr(job.edit.follow, job.speed) if job.edit.follow and not cr else f"{pos:.4f}"
        a = W / H
        g.add(f"{head}crop=w='min(iw,trunc(ih*{a:.6f}/2)*2)':h='min(ih,trunc(iw/{a:.6f}/2)*2)'"
              f":x='trunc((iw-ow)*({where})/2)*2':y='trunc((ih-oh)*({pos:.4f})/2)*2',scale={W}:{H}:flags=lanczos{pic}")
    elif (W, H) != (pw, ph):
        g.add(f"{head}scale={W}:{H}:flags=lanczos{pic}")
    else:
        g.add(f"{head}null{pic}")
    if job.edit.cut_look != "none" and len(job.parts) > 1:      # a flash, a dip or a punch at each cut
        pic = g.chain(pic, edits.cut_filters(job.edit.cut_look, edits.cut_times(job.parts, job.speed or 1.0),
                                             p.fps), "ct")
    if job.edit.bar and job.preset != "gif":                    # under the words, faded with the picture
        bl, bo = g.label("br"), g.label("bo")
        g.add(edits.bar_graph(job.edit.bar, job.out_seconds, W, H, p.fps, pic, bl, bo))
        pic = bo
    post = []
    if textfile and job.edit.text:
        post.append(edits.text_filter(job.edit.text, H, textfile))
    if srt and job.edit.captions_burn:
        post.append(edits.subtitles_filter(srt, H, job.edit.caption_font))
    if ass:                                         # the titles, and captions word by word
        post.append(edits.ass_filter(ass, edits.used_fonts(job.edit)))
    logo = job.edit.logo
    if logo and logo.path and os.path.exists(logo.path):     # a picture over it: under the text, faded with the rest
        lw, mx, my = edits.logo_place(logo, W, H)
        lg, o = g.label("lg"), g.label("lo")
        g.add(f"movie={edits.esc(logo.path)},scale={lw}:-2:flags=lanczos,format=rgba,"
              f"colorchannelmixer=aa={min(1.0, max(0.05, logo.opacity)):.3f}{lg}")
        x = f"{mx}" if logo.where in ("tl", "bl") else f"W-w-{mx}"
        y = f"{my}" if logo.where in ("tl", "tr") else f"H-h-{my}"
        g.add(f"{pic}{lg}overlay={x}:{y}:format=auto{o}")
        pic = o
    if hist:                                        # the command history: a picture for each change, in turn
        for lst, x, y in ((hist["panels"], hist["x"], hist["y"]), (hist.get("counts"), hist.get("cx"), hist.get("cy"))):
            if not lst:
                continue
            hl, o = g.label("hl"), g.label("ho")
            g.add(f"movie=filename={edits.esc(lst)}:f=concat:format_opts='safe=0',format=rgba{hl}")
            g.add(f"{pic}{hl}overlay={x}:{y}:format=auto:eof_action=repeat{o}")
            pic = o
    if layer:                                       # pictures of your own, and words with emoji (under the others)
        ll, o = g.label("ll"), g.label("lo")
        g.add(f"movie=filename={edits.esc(layer)}:f=concat:format_opts='safe=0',format=rgba{ll}")
        g.add(f"{pic}{ll}overlay=0:0:format=auto:eof_action=repeat{o}")
        pic = o
    pic = g.chain(pic, post, "q")
    if job.edit.fade_picture and job.preset != "gif":
        pic = g.chain(pic, edits.fades(job.out_seconds, job.edit.fade, picture=True), "q")
    if job.preset == "gif":
        g1, g2 = g.split(pic, 2, audio=False)
        g.add(f"{g1}palettegen=stats_mode=diff[pal];{g2}[pal]paletteuse=dither=sierra2_4a:diff_mode=rectangle[v]")
    else:
        g.add(f"{pic}format=yuv420p[v]")
    return "[v]"


def _long_graph(args: list[str]) -> tuple[list[str], str]:
    """A filter graph too long for Windows' command line (32,767 characters in all) goes in a file FFmpeg reads."""
    for i, a in enumerate(args[:-1]):
        if a == "-filter_complex" and len(args[i + 1]) > 12000:
            import tempfile
            fd, path = tempfile.mkstemp(prefix="hindsight-graph-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(args[i + 1])
            return args[:i] + ["-/filter_complex", path] + args[i + 2:], path
    return args, ""


def _gone(path: str):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


# YouTube's recommended upload bitrates (SDR, H.264), kbit/s at 24–30 and at 48–60 frames a second, by pixels
_RATES = [(854 * 480, 2500, 4000), (1280 * 720, 5000, 7500), (1920 * 1080, 8000, 12000), (2560 * 1440, 16000, 24000),
          (3840 * 2160, 40000, 53000)]
_CODEC_RATE = {"h264": 1.0, "hevc": 0.7, "av1": 0.6}        # the same picture in fewer bits


def good_kbps(w: int, h: int, fps: float) -> int:
    """The recommended bitrate for this many pixels, between the sizes YouTube names (every screen side by side,
    3840 × 1080, is half of 4K's pixels)."""
    px = w * h
    col = 2 if fps > 31 else 1
    if px <= _RATES[0][0]:
        return _RATES[0][col]
    for a, b in zip(_RATES, _RATES[1:]):
        if px <= b[0]:
            f = (px - a[0]) / (b[0] - a[0])
            return int(a[col] + (b[col] - a[col]) * f)
    return _RATES[-1][col]


@dataclass
class Plan:
    width: int
    height: int
    fps: float
    video_kbps: int             # 0: constant quality ("High quality")
    audio_kbps: int
    note: str = ""              # what was given up to fit ("720p to fit")


def plan(job: Job) -> Plan | str:
    """The picture's size, frame rate and bitrates for a job encoded again, or why it can't be done."""
    W, H = job.pic_size
    src_fps = job.fps or 60
    speed = job.speed or 1.0
    t = job.tgt if job.preset == "share" else None
    fps = src_fps * speed if speed < 1 and not job.edit.smooth else src_fps    # slow: the frames there are, spread out
    cap = (t.fps if t and t.fps else 0) or (job.gif_fps if job.preset == "gif" else 0)
    if cap:
        fps = min(fps, cap)
    if job.edit.fps and job.preset != "gif":
        fps = min(fps, job.edit.fps)
    fps = max(1.0, round(fps, 3))
    # the picture's size: upright 9:16, or the source's shape. A cap (X's 1080p, or less to fit a size) fits the whole
    # picture in a 16:9 box of that height, so every screen side by side gets narrower too.
    if job.vertical:
        a = job.aspect          # its short side as long as the recording's, cropped or not (the apps want 1080 wide)
        short = min(1080, _even(min(job.width or 1920, job.height or 1080)))
        size = lambda s: (s, _even(s / a)) if a <= 1 else (_even(s * a), s)     # noqa: E731
    else:
        short = min(W, H)

        def size(s):
            if not capped[0]:
                return _even(W), _even(H)
            bw, bh = (_even(s * 16 / 9), s) if W >= H else (s, _even(s * 16 / 9))
            k = min(1.0, bw / W, bh / H)
            return _even(W * k), _even(H * k)
    capped = [False]
    if t and t.short and t.short <= short:
        short, capped[0] = t.short, True
    if job.edit.short and job.preset in ("high", "share") and job.edit.short < short:
        short, capped[0] = job.edit.short, True
    if job.preset == "gif":
        w = min(job.gif_width, W if not job.vertical else short)
        return Plan(_even(w), _even(w / job.aspect) if job.vertical else _even(H * w / W), fps, 0, 0)
    if job.preset == "high":
        w, h = size(short)
        return Plan(w, h, fps, 0, 192)
    limit = job.limit
    note = ""
    w, h = size(short)
    if not limit:
        return Plan(w, h, fps, int(good_kbps(w, h, fps) * _CODEC_RATE.get(job.codec, 1.0)),
                    192 if t and t.key == "youtube" else 160)
    dur = job.out_seconds
    has_sound = _chosen(job)[0] != "none"
    total = limit * 8 * 1000 * 1000 * 0.94 / dur / 1000               # kbit/s, with room for the container
    audio = (96 if total < 2000 else 128 if total < 6000 else 160) if has_sound else 0
    video = int(total - audio)
    if video < 180:
        return (tr("This part is too long to fit in {limit} MB and still look right. Make it shorter than {longest_for} s.", limit=limit, longest_for=longest_for(limit, has_sound, speed)))
    for most, under in ((480, 700), (720, 1400), (1080, 4000)):
        if video < under and short > most:
            short, capped[0] = most, True
            note = tr("{most}p to fit", most=most)
            break
    if video < 1800 and fps > 30:
        fps = 30.0
        note = (note + ", " if note else "") + tr("30 frames a second to fit")
    w, h = size(short)
    return Plan(w, h, fps, min(video, good_kbps(w, h, fps)), audio, note)


def longest_for(limit_mb: int, sound: bool = True, speed: float = 1.0) -> int:
    """The longest part, in seconds of the clip, that still fits the limit at a picture worth watching."""
    return int(limit_mb * 8 * 1000 * 1000 * 0.94 / 1000 / (180 + (96 if sound else 0)) * speed)


def _bitrate_args(enc, kbps: int, fps: float, codec: str = "h264") -> list[str]:
    g = str(int(round(fps * 2)))
    name = enc.codecs.get(codec, enc.codecs["h264"])
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.4)}k", "-bufsize", f"{kbps * 2}k"]
    if enc.key == "nvenc":
        return ["-c:v", name, "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-multipass", "fullres", *rate,
                *(["-profile:v", "high"] if codec == "h264" else []), "-g", g,
                "-bf", "0" if codec == "av1" else "2", "-spatial-aq", "1"]
    if enc.key == "amf":
        return ["-c:v", name, "-quality", "quality", "-rc", "vbr_peak", *rate, "-g", g]
    if enc.key == "qsv":
        return ["-c:v", name, "-preset", "slower", *rate, "-g", g]
    if codec == "av1":
        return ["-c:v", name, "-preset", "8", *rate, "-g", g]
    return ["-c:v", name, "-preset", "medium", *rate, "-g", g]


SDR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]


def _map(lab: str) -> str:
    """What -map takes for a pad: a filter's output as it is ([o3]), an input's track left alone as 0:a:2."""
    return lab[1:-1] if re.fullmatch(r"\[\d+:[av]:\d+\]", lab) else lab


class Exporter(QObject):
    progress = Signal(float)                 # 0…1
    finished = Signal(bool, str, str)        # ok, path, message

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.busy = False
        self.saved: list[str] = []          # what the last save made (Sound only can make a file for each track)
        self.made_parts = None              # where in the source its parts really start (Same quality: a key
                                            # picture; None: the one before the part's start, ffmpeg's choice)
        self._temps: list[Path] = []
        self._pre = 0.0                     # the part of the progress bar taken by what's made first
        self._sfx_in: dict[str, str] = {}   # each sound effect's file: its input

    def start(self, job: Job):
        self.cancelled = False
        self.busy = True
        self._pre = 0.0
        threading.Thread(target=self._run, args=(job,), daemon=True).start()

    def cancel(self):
        self.cancelled = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def _ffmpeg(self, args: list[str], dur: float, part: tuple[float, float] = (0.0, 1.0),
                loglevel: str = "error") -> tuple[bool, str]:
        args, script = _long_graph(list(args))
        full = [paths.ffmpeg(), "-hide_banner", "-loglevel", loglevel, "-nostdin", "-y", "-progress", "pipe:1",
                "-nostats", *args]
        try:
            self.proc = children.adopt(subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                        creationflags=paths.no_window()))
        except OSError as e:
            _gone(script)
            return False, str(e)
        err: list[str] = []
        t = threading.Thread(target=lambda: err.extend(self.proc.stderr.read().decode("utf-8", "replace").splitlines()),
                             daemon=True)
        t.start()
        for line in iter(self.proc.stdout.readline, b""):
            if line.startswith(b"out_time_us=") or line.startswith(b"out_time_ms="):
                try:
                    us = int(line.split(b"=")[1])
                    lo, hi = (self._pre + part[0] * (1 - self._pre), self._pre + part[1] * (1 - self._pre))
                    self.progress.emit(lo + (hi - lo) * min(1.0, us / 1e6 / max(0.1, dur)))
                except ValueError:
                    pass
        self.proc.wait()
        t.join(2)
        _gone(script)
        self._last_err = "\n".join(err)
        bad = [x for x in err if "Parsed_loudnorm" not in x and not x.startswith(("\t", "{", "}", '"', " "))]
        return self.proc.returncode == 0, (bad[-1] if bad else (err[-1] if err else ""))

    # ---------------------------------------------------------------- what every way of saving shares
    def _backwards(self, job: Job) -> dict | str:
        """The parts played backwards, made so first, a short piece at a time (FFmpeg keeps every picture of what it
        turns around): {part's index: a concat list of the pieces}, or what went wrong. Each track's own changes are
        made before it's turned around."""
        parts = job.parts
        todo = [j for j, p in enumerate(parts) if p.back and not p.hold]
        self._pre = 0.0
        if not todo:
            return {}
        pad = 0.5 + max([abs(f.offset) for f in job.edit.fx.values()] + [0.0])
        each = reverse_chunk(job.width, job.height, job.fps)
        ntr = len(job.tracks or []) or len(_streams(job.source).get("audio", []))
        total = sum(parts[j][1] - parts[j][0] for j in todo) or 1.0
        done, share = 0.0, 0.2
        out: dict[int, str] = {}
        for j in todo:
            a, b = parts[j]
            lines = []
            for c0, c1 in chunks_back(a, b, each, job.fps):
                if self.cancelled:
                    return tr("Cancelled.")
                s = _at(c0 - pad)
                fl = [f"[0:v:0]trim=start={c0 - s:.4f}:end={c1 - s:.4f},setpts=PTS-STARTPTS,reverse[v]"]
                maps = ["-map", "[v]"]
                for i in range(ntr):
                    chain = edits.track_chain(job.edit.fx.get(i), s)
                    fl.append(f"[0:a:{i}]{chain + ',' if chain else ''}atrim=start={c0 - s:.4f}:end={c1 - s:.4f},"
                              f"asetpts=PTS-STARTPTS,areverse[a{i}]")
                    maps += ["-map", f"[a{i}]"]
                seg = self._temp(".mov")            # (exact times: Matroska's are to the millisecond)
                span = (share * done / total, share * (done + c1 - c0) / total)
                ok, msg = self._ffmpeg(["-ss", f"{s:.3f}", "-t", f"{c1 + pad - s:.3f}", "-i", job.source,
                                        "-filter_complex", ";".join(fl), *maps, "-c:v", "libx264", "-preset",
                                        "ultrafast", "-crf", "8", *(["-pix_fmt", "yuv420p"] if not job.hdr else HDR_KEEP),
                                        "-c:a", "pcm_s16le", str(seg)], c1 - c0, span)
                if not ok or self.cancelled:
                    return msg or tr("Cancelled.")
                done += c1 - c0
                lines.append("file '" + str(seg).replace("\\", "/").replace("'", "'\\''") + "'\n")
            lst = self._temp(".txt")
            lst.write_text("".join(lines), encoding="utf-8")
            out[j] = str(lst)
        self._pre = share
        return out

    def _temp(self, suffix: str) -> Path:
        d = paths.cache_dir() / "export-tmp"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{os.getpid()}-{threading.get_ident()}-{len(self._temps)}{suffix}"
        self._temps.append(p)
        return p

    def _clear_temps(self):
        for p in self._temps:
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink()
            except OSError:
                pass
        self._temps = []

    def _inputs_burn(self, job: Job, p: Plan) -> dict | str | None:
        """The command history's pictures for this save (padview.burn), in a folder of its own that goes with the
        other temporary files; None when it isn't drawn, or text saying why it can't be."""
        e = job.edit.inputs
        if e is None or job.preset in ("copy", "audio"):
            return None
        from . import padlog, padview
        data = padlog.cut(padlog.read(job.source), job.parts, job.speed)
        if not data:
            return None
        dev = e.dev if e.dev >= 0 and any(x[1] == e.dev for x in data["events"]) else padlog.main_device(data)
        folder = self._temp("-inputs")
        try:
            return padview.burn(data, dev, p.width, p.height,
                                padview.Style(e.side, e.size, e.lines, e.counts, e.notation),
                                padview.Look(self.s), str(folder), job.out_seconds, p.fps)
        except OSError as err:
            return str(err)

    def _layer(self, job: Job, p: Plan) -> tuple[str | None, str]:
        """The pictures over the video that Qt draws (pictures of your own, words with emoji): (their concat list or
        None, what went wrong or "")."""
        if job.preset in ("copy", "audio"):
            return None, ""
        from . import pic_layer
        try:
            if not pic_layer.items(job.edit, job.parts, job.speed or 1.0, p.width, p.height, job.kept_seconds):
                return None, ""
            return pic_layer.burn(job.edit, job.parts, job.speed or 1.0, p.width, p.height, job.kept_seconds,
                                  job.out_seconds, p.fps, str(self._temp("-layer"))), ""
        except OSError as err:
            return None, str(err)

    def _extras(self, job: Job, n_inputs: int, video: bool, parts: list | None = None
                ) -> tuple[list[str], str | None, str, str, list[str]]:
        """Music and captions as inputs, text in a file: (input arguments, music's input, text file, captions file,
        arguments that keep the captions as a track of their own). parts: the parts really saved, when they start
        earlier than asked (Same quality starts each on a key picture), so the captions keep time."""
        args, music_in, textfile, srt, keep = [], None, "", "", []
        e = job.edit
        if e.music and os.path.exists(e.music.path):
            args += ["-i", e.music.path]
            music_in = str(n_inputs)
            n_inputs += 1
        self._sfx_in = {}
        for x in e.sounds:                              # each sound effect's file, once
            if x.path not in self._sfx_in and os.path.exists(x.path):
                args += ["-i", x.path]
                self._sfx_in[x.path] = str(n_inputs)
                n_inputs += 1
        if video and e.text and e.text.text.strip():
            textfile = str(self._temp(".txt"))
            Path(textfile).write_text(e.text.text.strip(), encoding="utf-8")
        if video and e.captions and (e.caption_look != "words" or job.preset == "copy"):
            speed = job.speed if job.preset != "copy" else 1.0
            text = edits.captions_srt(e, parts or job.parts, speed)
            if text.strip():
                srt = str(self._temp(".srt"))
                Path(srt).write_text(text, encoding="utf-8")
                if not e.captions_burn or job.preset == "copy":
                    args += ["-i", srt]
                    keep = ["-map", f"{n_inputs}:s:0", "-c:s", "mov_text", "-metadata:s:s:0", "title=Captions",
                            "-metadata:s:s:0", "handler_name=Captions"]
                    if e.captions_lang:
                        keep += ["-metadata:s:s:0", f"language={e.captions_lang}"]
                    n_inputs += 1
        return args, music_in, textfile, srt, keep

    def _titles_file(self, job: Job, p: Plan) -> str:
        """The words drawn on the video (titles, captions word by word) as an ASS file of the saved size, "" for none."""
        e = job.edit
        if not e.titles and not (e.captions and e.caption_look == "words"):
            return ""
        text = edits.ass_document(e, job.parts, job.speed or 1.0, p.width, p.height, job.kept_seconds)
        if not text:
            return ""
        path = self._temp(".ass")
        Path(path).write_text(text, encoding="utf-8")
        return str(path)

    def _measure(self, job: Job, inputs: list[str], ins: list[tuple], first_only: bool, music_in,
                 target: float) -> dict | None:
        """The first pass of "as loud as videos online": how loud the sound is now."""
        g = _Graph()
        _v, _k, outs = _sound(g, job, ins, first_only, music_in, False, self._sfx_in)
        if len(outs) != 1:
            return None
        outs = _sound_tail(g, job, outs, None, target, measure=True)
        ok, _ = self._ffmpeg([*inputs, "-filter_complex", g.text(), "-map", _map(outs[0][0]), "-f", "null", "-"],
                             job.out_seconds, (0.0, 0.3), loglevel="info")
        return edits.parse_loudnorm(self._last_err) if ok else None

    # ---------------------------------------------------------------- saving
    def _run(self, job: Job):
        self.made_parts = None if job.preset == "copy" else job.parts
        if job.preset == "audio":
            self._sound_only(job)
            return
        out = out_path(job)
        tmp = out.with_name("~" + out.name)
        ok, msg = False, ""
        try:
            if job.preset == "copy":
                ok, msg = self._copy(job, tmp)
            else:
                ok, msg = self._encode(job, tmp)
            if self.cancelled:
                ok, msg = False, tr("Cancelled.")
            if ok:
                os.replace(tmp, out)
        except OSError as e:
            ok, msg = False, str(e)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            self._clear_temps()
            self.proc = None
        self.busy = False
        if ok:
            self.saved = [str(out)]
            self.progress.emit(1.0)
            self.finished.emit(True, str(out), "")
        else:
            self.finished.emit(False, "", msg or tr("It couldn't be saved."))

    def _copy(self, job: Job, tmp: Path) -> tuple[bool, str]:
        """Same quality: the picture as it was recorded. Each part starts on the key picture before it (one part: as
        before; several: each copied, then joined). The sound is copied too, unless it was changed (mixed, a part
        silenced, music, fades, loudness): then it's made again from the clip, for exactly those parts."""
        parts = job.parts
        kind = _chosen(job)[0]
        sound_new = kind == "mix" or job.edit.sound_changed()
        kf = edits.keyframes(job.source) if (len(parts) > 1 or sound_new) else []
        real = [(edits.key_before(kf, a) if kf else a, b) for a, b in parts]
        self.made_parts = real if kf else None
        extra, music_in, _tf, _srt, keep_caps = [], None, "", "", []
        if len(parts) == 1:
            a0, b0 = real[0]
            inputs = ["-ss", f"{a0:.3f}", "-t", f"{b0 - a0:.3f}", "-i", job.source]
            vin = ["-map", "0:v:0?"]
            ins = [("0", a0, 0.0, b0 - a0)]
        else:
            lst = self._temp(".txt")
            lines = []
            for n, (a0, b0) in enumerate(real):
                seg = self._temp(".mp4")
                ok, msg = self._ffmpeg(["-ss", f"{a0:.3f}", "-i", job.source, "-t", f"{b0 - a0:.3f}", "-map", "0:v:0?",
                                        "-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero", str(seg)],
                                       b0 - a0, (n / (len(real) + 1), (n + 1) / (len(real) + 1)))
                if not ok or self.cancelled:
                    return False, msg
                lines.append("file '" + str(seg).replace("\\", "/").replace("'", "'\\''") + "'\n")
            lst.write_text("".join(lines), encoding="utf-8")
            inputs = ["-f", "concat", "-safe", "0", "-i", str(lst)]
            vin = ["-map", "0:v:0?"]
            ins = []
            if sound_new:                       # the sound made again from the clip, for the parts copied
                more, ins = piece_inputs(job, real, 1)
                inputs += more
        n_in = 1 + len({x[0] for x in ins}) if (len(parts) > 1 and sound_new) else 1
        extra, music_in, _tf, _srt, keep_caps = self._extras(job, n_in, True, real)
        dur = job.kept_seconds
        if not sound_new:
            maps, names = self._copy_maps(job, kind)
            args = [*inputs, *extra, *vin, *maps, *keep_caps, "-c", "copy", *(["-c:s", "mov_text"] if keep_caps else []),
                    "-avoid_negative_ts", "make_zero", "-map_metadata", "-1" if len(parts) > 1 else "0", *names,
                    *apple_tag(video_codec(job.source)), "-movflags", "+faststart", str(tmp)]
            return self._ffmpeg(args, dur, (len(real) / (len(real) + 1) if len(parts) > 1 else 0.0, 1.0))
        target = edits.LOUD_VIDEO                           # (the copied parts start at their key pictures)
        measured = self._measure(job, inputs + extra, ins, False, music_in, target) if job.edit.loud else None
        if self.cancelled:
            return False, tr("Cancelled.")
        g = _Graph()
        _v, _k, outs = _sound(g, job, ins, False, music_in, False, self._sfx_in)
        outs = _sound_tail(g, job, outs, measured, target)
        maps = [x for lab, _t in outs for x in ("-map", _map(lab))]
        args = [*inputs, *extra, *(["-filter_complex", g.text()] if g.parts else []), *vin, *maps, *keep_caps,
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", *(["-c:s", "mov_text"] if keep_caps else []),
                "-avoid_negative_ts", "make_zero", *_names([t for _l, t in outs]), *apple_tag(video_codec(job.source)),
                "-movflags", "+faststart", str(tmp)]
        return self._ffmpeg(args, dur, (0.3 if job.edit.loud else 0.0, 1.0))

    def _copy_maps(self, job: Job, kind: str) -> tuple[list[str], list[str]]:
        titles = list(job.tracks or [])
        k, parts = _chosen(job)
        if k == "none":
            return ["-an"], []
        if k == "all":
            return ["-map", "0:a?"], _names(titles)
        return ["-map", f"0:a:{parts[0][0]}"], _names([titles[parts[0][0]]] if titles else [])

    def _sound_only(self, job: Job):
        """The sound alone: what you hear (mixed into one), one track, or each track in a file of its own. A single
        track as M4A, at normal speed and unchanged, is copied as it was recorded."""
        outs_p = sound_paths(job)
        fmt = job.audio_format if job.audio_format in dict(AUDIO_FORMATS) else "mp3"
        enc = {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "m4a": ["-c:a", "aac", "-b:a", "192k"],
               "wav": ["-c:a", "pcm_s16le"], "flac": ["-c:a", "flac"]}[fmt]
        ok, msg, tmps = False, "", []
        try:
            back = self._backwards(job)
            inputs, ins = piece_inputs(job, job.parts, 0, back if isinstance(back, dict) else None)
            if isinstance(back, str):
                ok, msg = False, back
            elif not outs_p:
                ok, msg = False, tr("Choose the sound to save.")
            else:
                extra, music_in, _t, _s, _k = self._extras(job, len({x[0] for x in ins}), False)
                if _chosen(job)[0] == "all":
                    music_in = None                     # each track a file: music isn't one of them, nor are
                    self._sfx_in = {}                   # sound effects
                plain = (job.speed == 1 and not job.edit.sound_changed() and len(job.parts) == 1 and
                         job.parts[0].plain)
                target = edits.LOUD_SOUND
                measured = None
                if job.edit.loud and len(outs_p) == 1:
                    measured = self._measure(job, inputs + extra, ins, False, music_in, target)
                g = _Graph()
                _v, _kind, outs = _sound(g, job, ins, False, music_in, False, self._sfx_in)
                outs = _sound_tail(g, job, outs, measured, target)
                args = [*inputs, *extra]
                if g.parts:
                    args += ["-filter_complex", g.text()]
                for (path, i, title), (lab, otitle) in zip(outs_p, outs):
                    tmp = path.with_name("~" + path.name)
                    tmps.append((tmp, path))
                    copy_one = plain and fmt == "m4a" and i is not None and lab == f"[0:a:{i}]"
                    title = otitle if i is None else title
                    args += ["-map", _map(lab), *(["-c:a", "copy"] if copy_one else enc),
                             "-metadata", f"title={Path(job.source).stem} – {title}", "-metadata:s:a:0", f"title={title}",
                             "-metadata", f"comment={title}",
                             *(["-movflags", "+faststart"] if fmt == "m4a" else []), str(tmp)]
                ok, msg = self._ffmpeg(args, job.out_seconds, (0.3 if measured else 0.0, 1.0))
                if self.cancelled:
                    ok, msg = False, tr("Cancelled.")
                if ok:
                    for tmp, path in tmps:
                        os.replace(tmp, path)
        except OSError as e:
            ok, msg = False, str(e)
        finally:
            for tmp, _ in tmps:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            self._clear_temps()
            self.proc = None
        self.busy = False
        if ok:
            self.saved = [str(p) for p, _, _ in outs_p]
            self.progress.emit(1.0)
            self.finished.emit(True, self.saved[0], "")
        else:
            self.finished.emit(False, "", msg or tr("It couldn't be saved."))

    def _encode(self, job: Job, tmp: Path) -> tuple[bool, str]:
        p = plan(job)
        if isinstance(p, str):
            return False, p
        out_dur = job.out_seconds
        back = self._backwards(job)
        if isinstance(back, str):
            return False, back
        inputs, ins = piece_inputs(job, job.parts, 0, back)        # -t on the inputs: before the speed
        gif = job.preset == "gif"
        extra, music_in, textfile, srt, keep_caps = self._extras(job, len({x[0] for x in ins}), True)
        if gif:
            keep_caps = []
        first_only = job.preset == "share"
        target = edits.LOUD_VIDEO
        measured = None
        if job.edit.loud and not gif:
            measured = self._measure(job, inputs + extra, ins, first_only, music_in, target)
            if self.cancelled:
                return False, tr("Cancelled.")
        hist = self._inputs_burn(job, p)
        if isinstance(hist, str):
            return False, hist
        layer, why = self._layer(job, p)
        if why:
            return False, why
        g = _Graph()
        video, _kind, outs = _sound(g, job, ins, first_only, music_in, True, self._sfx_in)
        outs = _sound_tail(g, job, outs, measured, target)
        ass = self._titles_file(job, p)
        vout = _picture(g, job, p, video, textfile, srt, ass, hist, layer)
        a_maps = [x for lab, _t in outs for x in ("-map", _map(lab))]
        names = _names([t for _l, t in outs])
        common = [*inputs, *extra, "-filter_complex", g.text(), "-map", vout, *a_maps, *keep_caps]
        span = (0.3 if measured else 0.0, 1.0)
        if gif:
            return self._ffmpeg([*inputs, *extra, "-filter_complex", g.text(), "-map", vout, "-an", "-loop", "0",
                                 str(tmp)], out_dur, span)
        enc, codec = encoders.choose(self.s["encoder"], job.codec)
        caps = ["-c:s", "mov_text"] if keep_caps else []
        tail = [*names, *SDR_TAGS, *(["-tag:v", "hvc1"] if codec == "hevc" else []), "-movflags", "+faststart", str(tmp)]
        if job.draft:
            vargs = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-g", str(max(1, int(round(p.fps / 2)))),
                     "-pix_fmt", "yuv420p"]
            return self._ffmpeg([*common, *vargs, *(["-c:a", "pcm_s16le"] if outs else []), *names, str(tmp)],
                                out_dur, span)
        if job.preset == "high":
            vargs = encoders.video_args(enc, codec, "very_high", int(round(p.fps)))
            aargs = ["-c:a", "aac", "-b:a", "192k"] if outs else []
            return self._ffmpeg([*common, *vargs, *aargs, *caps, *tail], out_dur, span)
        aargs = ["-c:a", "aac", "-b:a", f"{p.audio_kbps}k", "-ac", "2"] if outs else []
        vk = p.video_kbps
        limit = job.limit * 1000 * 1000
        ok, msg = False, ""
        for attempt in range(3):
            part = (span[0] + (span[1] - span[0]) * attempt / 3, span[0] + (span[1] - span[0]) * (attempt + 1) / 3) \
                if attempt else span
            ok, msg = self._ffmpeg([*common, *_bitrate_args(enc, vk, p.fps, codec), *aargs, *caps, *tail], out_dur, part)
            if not ok or self.cancelled or not limit:
                break
            size = tmp.stat().st_size
            if size <= limit:
                break
            vk = int(vk * limit / size * 0.93)          # a little over: once more, a little smaller
            if vk < 150:
                return False, tr("It couldn't be made small enough for {limit} MB. Make the part shorter.", limit=job.limit)
        else:
            if limit and tmp.exists() and tmp.stat().st_size > limit:
                return False, tr("It couldn't be made small enough for {limit} MB. Make the part shorter.", limit=job.limit)
        return ok, msg


# ---------------------------------------------------------------- joining clips into one

def _streams(path: str) -> dict:
    """What a file holds: its length, and its picture and sound in the terms that decide whether files can be joined
    without encoding them again."""
    import json
    try:
        r = subprocess.run([paths.ffprobe(), "-v", "error", "-show_entries",
                            "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,sample_rate,"
                            "channels", "-of", "json", path], capture_output=True, timeout=30,
                           creationflags=paths.no_window())
        d = json.loads(r.stdout or b"{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    video = [s for s in d.get("streams", []) if s.get("codec_type") == "video"]
    audio = [s for s in d.get("streams", []) if s.get("codec_type") == "audio"]
    v = video[0] if video else {}
    return {"duration": float(d.get("format", {}).get("duration") or 0),
            "video": (v.get("codec_name"), v.get("width"), v.get("height"), v.get("pix_fmt"), v.get("r_frame_rate")),
            "audio": [(a.get("codec_name"), a.get("sample_rate"), a.get("channels")) for a in audio],
            "width": v.get("width") or 0, "height": v.get("height") or 0, "rate": v.get("r_frame_rate") or "60/1"}


def join_path(first: str) -> Path:
    src = Path(first)
    out = src.with_name(f"{src.stem} (joined).mp4")
    i = 2
    while out.exists():
        out = src.with_name(f"{src.stem} (joined {i}).mp4")
        i += 1
    return out


def _fps_of(rate: str) -> float:
    num, _, den = rate.partition("/")
    try:
        f = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        f = 60.0
    return f if 0 < f < 1000 else 60.0


class Joiner(Exporter):
    """Clips one after another in one file: as they are when they match (same picture size, frame rate, format and
    sound tracks: instant), or encoded again at the first one's size; with fade (seconds), each fades into the next,
    picture and sound (always encoded again)."""

    def start_join(self, items: list, out: Path, fade: float = 0.0):
        self.cancelled = False
        self.busy = True
        threading.Thread(target=self._join, args=(items, out, fade), daemon=True).start()

    def _join(self, items: list, out: Path, fade: float = 0.0):
        import json
        tmp = out.with_name("~" + out.name)
        lst = paths.cache_dir() / f"join-{os.getpid()}-{threading.get_ident()}.txt"
        ok, msg, how = False, "", ""
        infos = [_streams(it.path) for it in items]
        d = 0.0
        try:
            if any(not i or not i.get("width") for i in infos):
                raise OSError("One of them couldn't be read.")
            if fade > 0:                        # no longer than a third of the shortest, so each is still seen
                d = round(max(0.1, min(fade, min(i["duration"] for i in infos) / 3)), 3)
            total = sum(i["duration"] for i in infos) - d * (len(infos) - 1)
            same = all(i["video"] == infos[0]["video"] and i["audio"] == infos[0]["audio"] for i in infos)
            if same and not d:
                how = tr("as they are")
                lst.parent.mkdir(parents=True, exist_ok=True)
                quoted = (it.path.replace("\\", "/").replace("'", "'\\''") for it in items)
                lst.write_text("".join(f"file '{q}'\n" for q in quoted), encoding="utf-8")
                ok, msg = self._ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-map", "0", "-c", "copy",
                                        "-map_metadata", "0", *_names(list(items[0].tracks or [])),
                                        *apple_tag(infos[0]["video"][0] or ""), "-movflags", "+faststart", str(tmp)],
                                       total)
                tracks = list(items[0].tracks or [])
            else:
                how = tr("encoded again, as they differ")
                W, H = _even(infos[0]["width"]), _even(infos[0]["height"])
                fps = _fps_of(infos[0]["rate"])
                ins, parts, pairs = [], [], []
                for n, (it, inf) in enumerate(zip(items, infos)):
                    ins += ["-i", it.path]
                    parts.append(f"[{n}:v:0]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                                 f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps:g},format=yuv420p[v{n}]")
                    if inf["audio"]:
                        parts.append(f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{n}]")
                    else:
                        parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={inf['duration']:.3f}[a{n}]")
                    pairs.append(f"[v{n}][a{n}]")
                if d:                           # each into the next: xfade for the picture, acrossfade for the sound
                    how = tr("with a fade between each")
                    vcur, acur, offset = "v0", "a0", infos[0]["duration"] - d
                    for n in range(1, len(items)):
                        parts.append(f"[{vcur}][v{n}]xfade=transition=fade:duration={d:g}:offset={offset:.3f}[xv{n}]")
                        parts.append(f"[{acur}][a{n}]acrossfade=d={d:g}:c1=tri:c2=tri[xa{n}]")
                        vcur, acur = f"xv{n}", f"xa{n}"
                        offset += infos[n]["duration"] - d
                    parts.append(f"[{vcur}]null[v];[{acur}]anull[a]")
                else:
                    parts.append(f"{''.join(pairs)}concat=n={len(items)}:v=1:a=1[v][a]")
                enc, codec = encoders.choose(self.s["encoder"], "h264")
                first = list(items[0].tracks or [])
                tracks = first[:1] or []
                ok, msg = self._ffmpeg([*ins, "-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
                                        *encoders.video_args(enc, codec, "very_high", int(round(fps))),
                                        "-c:a", "aac", "-b:a", "192k", *_names(tracks), *SDR_TAGS,
                                        "-movflags", "+faststart", str(tmp)], total)
            if self.cancelled:
                ok, msg = False, tr("Cancelled.")
            if ok:
                os.replace(tmp, out)
                # markers and track names for the clips page, the markers moved to where each clip now starts;
                # the controller's changes too, each clip's after the one before
                from . import padlog
                markers, at, inputs = [], 0.0, []
                for it, inf in zip(items, infos):
                    markers += [round(at + m, 3) for m in (it.markers or [])]
                    inputs.append((padlog.read(it.path), at))
                    at += inf["duration"] - d
                padlog.write(str(out), padlog.join(inputs))
                side = Path(str(out) + ".json")
                side.write_text(json.dumps({"title": out.stem, "markers": markers, "tracks": tracks,
                                            "joined": [Path(it.path).name for it in items], "duration": total,
                                            "created": __import__("time").time(), "kind": "clip"}, indent=1),
                                encoding="utf-8")
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(side), 0x2)        # hidden, as the others
        except OSError as e:
            ok, msg = False, str(e)
        finally:
            for f in (tmp, lst):
                if f.exists():
                    try:
                        f.unlink()
                    except OSError:
                        pass
            self.proc = None
        self.busy = False
        if ok:
            self.progress.emit(1.0)
            self.finished.emit(True, str(out), how)
        else:
            self.finished.emit(False, "", msg or tr("They couldn't be joined."))


# ---------------------------------------------------------------- pictures for the timeline

def filmstrip(path: str, duration: float, height: int = 72, most: int = 48) -> tuple[str, int, int, float]:
    """One picture of small frames side by side (key frames only, so it is quick):
    (file, tiles in the picture, tiles with a frame, seconds each)."""
    import hashlib
    key = hashlib.sha1(f"strip|{path}|{os.path.getmtime(path)}|{height}|{most}".encode()).hexdigest()[:20]
    out = paths.cache_dir() / "thumbs" / f"{key}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, min(most, int(math.ceil(duration)) or 1))
    each = max(0.001, duration / n)
    if out.exists():
        return str(out), n, *_real_tiles(str(out), n, duration)
    args = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-skip_frame", "nokey", "-i", path,
            "-an", "-vf", f"fps=1/{each:.4f}:round=down,scale=-2:{height}:flags=bilinear,tile={n}x1", "-frames:v", "1",
            "-q:v", "5", str(out)]
    try:
        subprocess.run(args, capture_output=True, timeout=60, creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        return "", 0, 0, 0.0
    if not out.exists():
        return "", 0, 0, 0.0
    return str(out), n, *_real_tiles(str(out), n, duration)


def _real_tiles(path: str, n: int, duration: float) -> tuple[int, float]:
    """FFmpeg fills tiles it got no frame for with black, at the end: count only the real ones."""
    from PySide6.QtGui import QImage
    img = QImage(path)
    if img.isNull() or n < 2:
        return n, duration / max(1, n)
    tw = img.width() / n
    real = n
    while real > 1:
        x0 = int((real - 1) * tw)
        dark = all(QImage.pixelColor(img, x0 + int(tw * fx), int(img.height() * fy)).value() < 6
                   for fx in (.25, .5, .75) for fy in (.25, .5, .75))
        if not dark:
            break
        real -= 1
    return real, duration / real


def waveform(path: str, track: int = 0, per_second: int = 100) -> list[float]:
    """The loudest sample of every 1/per_second s of one sound track (0…1)."""
    import array
    try:
        r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path, "-map", f"0:a:{track}?",
                            "-ac", "1", "-ar", str(per_second * 40), "-f", "f32le", "-"], capture_output=True, timeout=120,
                           creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        return []
    a = array.array("f")
    a.frombytes(r.stdout[: len(r.stdout) // 4 * 4])
    step = 40
    out = []
    for i in range(0, len(a), step):
        chunk = a[i:i + step]
        out.append(min(1.0, max(max(chunk), -min(chunk))) if chunk else 0.0)
    return out


LEVEL_STEP = 0.05           # seconds: the clip editor's meters show each track's level in steps this long


def track_levels(path: str, n: int, duration: float = 0.0) -> list[list[tuple[float, float, float, float]]]:
    """How loud each of n sound tracks is every LEVEL_STEP s: (left peak, right peak, left RMS, right RMS) in dB, for
    the clip editor's meters. duration: the file's, when known (else it's measured).

    One FFmpeg decodes the tracks side by side into one stream, and numpy adds them up: the same values as FFmpeg's
    astats gave (measured: equal to 0.0001 dB), in 0.75 s for five tracks of a minute where astats took 1.9 s, and a
    long recording took longer than the two minutes it was given, so its meters never came. Kept for the file (its
    size and time), so opening it again is at once."""
    import hashlib
    if n <= 0:
        return []
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = hashlib.sha1(f"levels|{path}|{st.st_mtime}|{st.st_size}|{n}|{LEVEL_STEP}".encode()).hexdigest()[:20]
    kept = paths.cache_dir() / "levels" / f"{key}.npy"
    got = _kept_levels(kept, n)
    if got is not None:
        return got
    rows = _measure_levels(path, n, duration)
    if rows is not None:
        _keep_levels(kept, rows)
        return [[tuple(r) for r in t.tolist()] for t in rows]
    return []


KEEP_LEVELS = 64 << 20      # bytes of kept levels, the newest used; a minute of five tracks is 50 KB


def _kept_levels(f: Path, n: int):
    import numpy as np
    try:
        a = np.load(f, allow_pickle=False)
    except (OSError, ValueError, EOFError):
        return None
    if a.ndim != 3 or a.shape[0] != n or a.shape[2] != 4:
        return None
    try:
        os.utime(f)                         # used now: kept longer
    except OSError:
        pass
    return [[tuple(r) for r in t.astype("float64").tolist()] for t in a]


def _keep_levels(f: Path, rows) -> None:
    import numpy as np
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "wb") as out:
            np.save(out, np.stack(rows).astype("float16"), allow_pickle=False)     # dB to 0.06 dB: plenty for a meter
        os.replace(tmp, f)
        files = sorted(((e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(f.parent)
                        if e.name.endswith(".npy")), reverse=True)
        total = 0
        for _, size, p in files:
            total += size
            if total > KEEP_LEVELS:
                os.remove(p)
    except OSError:
        pass


def _measure_levels(path: str, n: int, duration: float):
    """The rows of each track as numpy arrays (rows x 4, dB), or None if FFmpeg couldn't read them."""
    import numpy as np
    block = int(round(48000 * LEVEL_STEP))
    ch = 2 * n
    each = "aresample=48000,aformat=sample_fmts=flt:channel_layouts=stereo"
    if n == 1:
        graph, until = f"[0:a:0]{each}[m]", []
    else:
        # side by side as one stream of 2n channels; one track ending first goes on as silence (amerge would stop
        # there) until the file's end
        if duration <= 0:
            from . import library
            duration = float(library.probe(path).get("duration") or 0.0)
        if duration <= 0:
            return None
        graph = ";".join(f"[0:a:{i}]{each},apad[a{i}]" for i in range(n))
        graph += ";" + "".join(f"[a{i}]" for i in range(n)) + f"amerge=inputs={n}[m]"
        until = ["-t", f"{duration:.3f}"]
    try:
        proc = children.adopt(subprocess.Popen(
            [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path, "-filter_complex", graph,
             "-map", "[m]", *until, "-f", "f32le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=paths.no_window()))
    except OSError:
        return None
    stop = threading.Timer(600, proc.kill)  # (a stuck FFmpeg: an hour of five tracks takes about 45 s)
    stop.daemon = True
    stop.start()
    peaks, rms = [], []
    try:
        while True:
            data = proc.stdout.read(block * ch * 4 * 100)      # whole steps, but at the end
            if not data:
                break
            x = np.frombuffer(data, dtype="<f4")
            x = x[:len(x) // ch * ch].reshape(-1, ch)
            whole = len(x) // block * block
            if whole:
                a = x[:whole].reshape(-1, block, ch)
                peaks.append(np.abs(a).max(axis=1))
                rms.append(np.sqrt(np.square(a).mean(axis=1)))
            if len(x) > whole:              # the last, shorter step
                a = x[whole:]
                peaks.append(np.abs(a).max(axis=0)[None])
                rms.append(np.sqrt(np.square(a).mean(axis=0))[None])
        proc.wait()
    except (OSError, ValueError):
        proc.kill()
        return None
    finally:
        stop.cancel()
    if proc.returncode != 0 or not peaks:
        return None
    pk, rm = np.concatenate(peaks), np.concatenate(rms)
    out = []
    for i in range(n):
        v = np.concatenate([pk[:, 2 * i:2 * i + 2], rm[:, 2 * i:2 * i + 2]], axis=1)
        out.append(np.maximum(20 * np.log10(np.maximum(v, 1e-7)), -120.0))
    return out
