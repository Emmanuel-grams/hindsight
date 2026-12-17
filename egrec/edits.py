"""What the clip editor changes in a part before it's saved, and the FFmpeg filters that make each change: parts left
out of the middle, each sound track's clean-up, time and volume in parts (silence is 0), music under it, fades, the
loudness online videos use, zoom, colour, text and captions. Saving (exporter) and playing (the editor's player, which
mixes the tracks with the same filters) both build from here, so what's heard is what's saved."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import fonts, paths
from .i18n import tr
from .sequence import Part, as_part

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
    duck: bool = False          # quieter while someone talks on the microphone (heard in the mix)


@dataclass
class Sound:
    """A sound effect: a file of your own, played once at a moment of the saved part."""
    path: str
    at: float = 0.0             # seconds into the saved part (before the clip's own speed)
    gain: float = 1.0
    length: float = 0.0         # how long the file is (0: not known)


def sounds_chain(s: Sound, length: float) -> str:
    """A sound effect where it's heard in a part this long, as long as the part (silence around it)."""
    f = ["aresample=48000", "aformat=channel_layouts=stereo", f"volume={s.gain:.4f}"]
    if s.at > 0:
        f.append(f"adelay=delays={int(round(s.at * 1000))}:all=1")
    f += ["apad", f"atrim=duration={max(0.05, length):.3f}"]
    return ",".join(f)


@dataclass
class Text:
    text: str
    where: str = "bottom"       # top | bottom | tl | tr | bl | br
    seconds: float = 4.0        # from the start; 0: the whole part


@dataclass
class Title:
    """Words on the video, from one moment to another."""
    text: str
    x: float = 0.5              # its middle, as shares of the saved video
    y: float = 0.12
    size: float = 0.07          # the letters' height, as a share of the video's shorter side
    colour: str = "#FFFFFF"
    look: str = "outline"       # TITLE_LOOKS
    start: float = 0.0          # seconds of the saved part, before its speed
    end: float = 0.0            # 0: to the end
    move: str = "none"          # TITLE_MOVES
    lines: tuple = ()           # the words broken into lines that fit (worked out with the font, where it's shown)
    font: str = ""              # a font's family; "": Hindsight's own (EG Tessel)
    bold: bool = True


@dataclass
class Sticker:
    """A picture of your own over the video (a still one, or an animated GIF), from one moment to another."""
    path: str
    x: float = 0.5              # its middle, as shares of the saved video
    y: float = 0.5
    size: float = 0.3           # its height, as a share of the video's shorter side
    start: float = 0.0          # seconds of the saved part, before its speed
    end: float = 0.0            # 0: to the end
    move: str = "none"          # TITLE_MOVES
    opacity: float = 1.0


@dataclass
class Logo:
    path: str                   # a picture (PNG keeps its see-through parts)
    where: str = "br"           # tl | tr | bl | br
    size: float = 0.15          # its width, as a share of the saved picture's
    opacity: float = 0.9


HIDE_STYLES = [("blur", tr("Blurred")), ("pixels", tr("Pixelated")), ("black", tr("Black"))]
# the saved picture's shape: as it is, or framed (width over height)
SHAPES = [("keep", tr("As it is")), ("vertical", tr("Upright 9:16")), ("square", tr("Square 1:1")),
          ("portrait", tr("Portrait 4:5"))]
ASPECT = {"vertical": 9 / 16, "square": 1.0, "portrait": 4 / 5}
SHAPE_TAG = {"vertical": "upright", "square": "square", "portrait": "4x5"}         # in the saved file's name
# how a picture of another shape fills the frame
FILLS = [("crop", tr("Crop")), ("blur", tr("Blurred sides")), ("bars", tr("Black bars")),
         ("split", tr("Two parts, one above the other"))]
# the free crop's shapes: (key, name, width over height; 0 any)
CROP_SHAPES = [("free", tr("Any shape"), 0.0), ("16:9", "16:9", 16 / 9), ("9:16", "9:16", 9 / 16), ("1:1", "1:1", 1.0),
               ("4:5", "4:5", 4 / 5), ("4:3", "4:3", 4 / 3), ("21:9", "21:9", 21 / 9)]
SPLIT_SHARES = (0.3, 0.7)       # the top part's share of the height, at least and at most
# words on the video
TITLE_LOOKS = [("outline", tr("Outlined")), ("box", tr("On a box")), ("shadow", tr("With a shadow")),
               ("plain", tr("Plain"))]
COLOURS = [("#FFFFFF", tr("White")), ("#FFD400", tr("Yellow")), ("#FF7A3D", tr("Orange")), ("#FF3B30", tr("Red")),
           ("#FF5FC8", tr("Pink")), ("#3DA5FF", tr("Blue")), ("#36D27A", tr("Green")), ("#111111", tr("Black"))]
TITLE_MOVES = [("none", tr("Just there")), ("fade", tr("Fades in and out")), ("pop", tr("Pops in")),
               ("slide", tr("Slides up"))]
TITLE_PLACES = [("top", tr("At the top"), 0.12), ("upper", tr("Above the middle"), 0.3),
                ("middle", tr("In the middle"), 0.5), ("lower", tr("Below the middle"), 0.7),
                ("bottom", tr("At the bottom"), 0.88)]
CAPTION_LOOKS = [("line", tr("A line at a time")), ("words", tr("Word by word, big"))]
CUT_LOOKS = [("none", tr("A plain cut")), ("flash", tr("A white flash")), ("black", tr("A dip to black")),
             ("punch", tr("A zoom punch"))]
FLASH, DIP, PUNCH_CUT = 0.18, 0.14, 0.28   # how long each lasts, in seconds of the saved video (a dip: each side)
FONT = fonts.FONT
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
    sounds: list = field(default_factory=list)          # [Sound]: sound effects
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
    titles: list = field(default_factory=list)          # [Title]
    stickers: list = field(default_factory=list)        # [Sticker]
    caption_look: str = "line"                          # CAPTION_LOOKS: a line at a time, or word by word on the video
    caption_colour: str = "#FFD400"                     # word by word: the word being said
    caption_y: float = 0.7                              # word by word: their middle, as a share of the height
    caption_size: float = 0.085                         # word by word: as a share of the shorter side
    caption_font: str = ""                              # a font's family; "": Hindsight's own
    cut_look: str = "none"                              # CUT_LOOKS: what each cut between the parts saved looks like
    bar: str = ""                                       # a bar along the bottom that fills as it plays: its colour
    crop: tuple | None = None                           # (x, y, w, h): the part of the recording's picture kept, as
                                                        # shares of it (0…1), before anything else but parts hidden
    split: tuple | None = None                          # two parts one above the other: (top box, bottom box, the
                                                        # top's share of the height), each box (x, y, w, h) as shares
                                                        # of the picture after the crop

    def sound_changed(self) -> bool:
        return (self.loud or self.fade > 0 or self.music is not None or bool(self.sounds)
                or any(not f.is_default() for f in self.fx.values()))

    def picture_changed(self) -> bool:
        return bool(self.crop or self.split or self.titles or self.stickers or self.zoom or self.bright or self.contrast or self.sat or self.lut or self.sharpen or
                    self.hide or (self.logo and self.logo.path) or
                    (self.text and self.text.text.strip()) or (self.captions and self.captions_burn) or
                    (self.fade > 0 and self.fade_picture) or self.inputs is not None)


# ---------------------------------------------------------------- time: the parts kept

def kept(start: float, end: float, keep: list) -> list[Part]:
    """The parts saved (Part: how each plays too), inside start…end, in the order given (the editor's timeline can put
    a later part first, or use one twice); a part played as it is that carries straight on from the one before joined
    to it. The whole of start…end if keep is empty."""
    if not keep:
        return [Part(start, end)]
    out: list[Part] = []
    for p in (as_part(x) for x in keep):
        a, b = max(p[0], start), min(p[1], end)
        if p.hold:                                  # a still: its moment inside
            if start - 1e-3 <= p[0] <= end + 1e-3 and p.hold >= 0.004:
                a = min(max(p[0], start), max(start, end - 0.001))
                out.append(Part(a, max(a + 0.001, min(p[1], end)), hold=p.hold))
            continue
        if b - a < 0.004 * p.speed:                 # less than a frame at 240 frames a second, as it plays
            continue
        if p.plain and out and out[-1].plain and abs(a - out[-1][1]) <= 1e-3:
            out[-1] = Part(out[-1][0], b)
        else:
            out.append(Part(a, b, p.speed, p.back))
    return out or [Part(start, end)]


def kept_seconds(parts: list) -> float:
    """How long the parts play (each at its own speed; the whole saved part's speed not counted)."""
    return sum(as_part(p).out_len for p in parts)


def plain_parts(parts: list) -> bool:
    return all(as_part(p).plain for p in parts)


def to_output(parts: list, t: float) -> float | None:
    """A moment of the clip, in the saved part's time (before the whole part's speed change; the first time it's
    shown, if a part is used twice); None if it's left out."""
    at = 0.0
    for x in parts:
        p = as_part(x)
        o = p.out_of(t)
        if o is not None:
            return at + o
        at += p.out_len
    return None


def captions_out(edit: Edit, parts: list) -> list[list]:
    """The captions in the saved part's time (before the whole part's speed): each line wherever its words are in a
    part saved (in a part used twice, twice), cut short at the part's ends, each part's own speed counted; lines in
    parts left out, backwards or stills are dropped. [[start, end, words]]"""
    found: list[list] = []
    at = 0.0
    for x in parts:
        p = as_part(x)
        pa, pb = p
        if not p.back and not p.hold:
            for a, b, words in edit.captions:
                lo, hi = max(float(a), pa), min(float(b), pb)
                if hi - lo > 0.05 * p.speed and str(words).strip():
                    found.append([at + (lo - pa) / p.speed, at + (hi - pa) / p.speed, str(words).strip()])
        at += p.out_len
    found.sort(key=lambda r: r[0])
    lines: list[list] = []
    for r in found:                             # one line across a cut stays one line
        if lines and lines[-1][2] == r[2] and abs(lines[-1][1] - r[0]) < 0.06:
            lines[-1][1] = r[1]
        else:
            lines.append(r)
    return lines


def captions_srt(edit: Edit, parts: list[tuple[float, float]], speed: float = 1.0) -> str:
    """The captions in the saved part's time, as SRT (see captions_out)."""
    def stamp(t: float) -> str:
        ms = int(round(max(0.0, t) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return "\n".join(f"{n}\n{stamp(oa / speed)} --> {stamp(ob / speed)}\n{words}\n"
                     for n, (oa, ob, words) in enumerate(captions_out(edit, parts), 1))


# ---------------------------------------------------------------- words on the video (ASS, drawn by libass)

def word_events(lines: list, most_chars: int = 18, most_words: int = 3) -> list[tuple]:
    """Captions shown word by word: each line's words timed by their length across the line's time, in groups of up
    to most_words (a group ends at a full stop or a comma, and before it would pass most_chars). One event a word:
    [(start, end, the group's words, the one being said)]."""
    out = []
    for a, b, text in lines:
        words = str(text).split()
        if not words or b <= a:
            continue
        weights = [max(2, len(w.strip(".,!?;:\"'"))) + 1 for w in words]
        total = float(sum(weights))
        times, t = [], float(a)
        for wt in weights:
            times.append(t)
            t += (b - a) * wt / total
        times.append(float(b))
        groups, cur = [], []
        for i, w in enumerate(words):
            if cur and (len(cur) >= most_words or len(" ".join(words[j] for j in cur + [i])) > most_chars):
                groups.append(cur)
                cur = []
            cur.append(i)
            if w[-1:] in ".,!?;:":
                groups.append(cur)
                cur = []
        if cur:
            groups.append(cur)
        for g in groups:
            gw = [words[i] for i in g]
            for k, i in enumerate(g):
                out.append((times[i], times[i + 1], gw, k))
    return out


def word_chars(aspect: float, size: float) -> int:
    """How many letters a group of words shown word by word may have, to fit across a video of this shape."""
    return max(6, int(0.9 * max(1.0, aspect) / (max(0.01, size) * 0.58)))


def ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_colour(hexc: str) -> str:
    """#RRGGBB as ASS has it: &HBBGGRR&."""
    h = (hexc or "#FFFFFF").lstrip("#")
    h = (h + "FFFFFF")[:6]
    return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def ass_text(s: str) -> str:
    """Words as ASS shows them as they are (its own marks taken out)."""
    return str(s).replace("\\", "\u29f5").replace("{", "(").replace("}", ")").replace("\n", " ")


def dark(hexc: str) -> bool:
    h = (hexc or "#FFFFFF").lstrip("#")[:6].ljust(6, "F")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b < 90


def title_tags(t: Title, W: int, H: int, length: float) -> tuple[str, str]:
    """A title's style and its tags: (style name, override tags) for a W × H video, shown `length` seconds."""
    fs = max(6.0, t.size * min(W, H))
    x, y = t.x * W, t.y * H
    edge = "&HFFFFFF&" if dark(t.colour) else "&H000000&"
    tags = f"\\an5\\fs{fs:.1f}\\1c{ass_colour(t.colour)}"
    if fonts.clean(t.font) and t.font != FONT:
        tags += f"\\fn{fonts.clean(t.font)}"
    if not t.bold:
        tags += "\\b0"
    style = "T"
    if t.look == "outline":
        tags += f"\\bord{fs * 0.09:.1f}\\3c{edge}\\shad0"
    elif t.look == "box":
        style = "B"
        tags += f"\\bord{fs * 0.22:.1f}\\3c&H000000&\\3a&H50&\\shad0"
    elif t.look == "shadow":
        tags += f"\\bord0\\shad{fs * 0.07:.1f}\\4c{edge}\\4a&H30&"
    else:
        tags += "\\bord0\\shad0"
    ms = int(max(0.0, length) * 1000)
    if t.move == "slide":
        d = min(300, ms // 2)
        tags += f"\\move({x:.1f},{y + H * 0.06:.1f},{x:.1f},{y:.1f},0,{d})\\fad({min(200, ms // 3)},{min(150, ms // 3)})"
    else:
        tags += f"\\pos({x:.1f},{y:.1f})"
        if t.move == "fade":
            f = min(250, ms // 3)
            tags += f"\\fad({f},{f})"
        elif t.move == "pop":
            a, b = min(150, ms // 3), min(250, ms // 2)
            tags += f"\\fscx40\\fscy40\\t(0,{a},\\fscx110\\fscy110)\\t({a},{b},\\fscx100\\fscy100)\\fad({min(100, ms // 4)},0)"
    return style, tags


def ass_document(edit: Edit, parts: list[tuple[float, float]], speed: float, W: int, H: int, length: float) -> str:
    """The words on the video, as an ASS file libass draws (W × H pixels, the saved video's time): the titles, and the
    captions when they're shown word by word. "" when there's nothing to draw. length: the saved part's seconds
    (before its speed)."""
    from .pic_layer import has_emoji           # (words with emoji: Qt draws those, in colour)
    speed = speed or 1.0
    events = []
    for t in edit.titles:
        text = "\\N".join(ass_text(x) for x in (t.lines or (t.text,)) if x.strip())
        if not text.strip() or has_emoji(t.text) or any(has_emoji(x) for x in t.lines or ()):
            continue
        a = max(0.0, float(t.start))
        b = float(t.end) if t.end and t.end > a else length
        b = min(b, length)
        if b - a < 0.05:
            continue
        style, tags = title_tags(t, W, H, (b - a) / speed)
        events.append(f"Dialogue: 1,{ass_time(a / speed)},{ass_time(b / speed)},{style},,0,0,0,,{{{tags}}}{text}")
    if edit.captions and edit.caption_look == "words":
        fs = max(6.0, edit.caption_size * min(W, H))
        most = word_chars(W / max(1, H), edit.caption_size)
        hi = ass_colour(edit.caption_colour)
        base = f"\\an5\\pos({W / 2:.1f},{edit.caption_y * H:.1f})\\fs{fs:.1f}\\1c&HFFFFFF&\\bord{fs * 0.1:.1f}" \
               f"\\3c&H000000&\\shad{fs * 0.05:.1f}\\4c&H000000&\\4a&H40&"
        if fonts.clean(edit.caption_font) and edit.caption_font != FONT:
            base += f"\\fn{fonts.clean(edit.caption_font)}"
        for a, b, words, k in word_events(captions_out(edit, parts), most):
            if any(has_emoji(w) for w in words):
                continue
            text = " ".join(f"{{\\1c{hi}}}{ass_text(w)}{{\\1c&HFFFFFF&}}" if i == k else ass_text(w)
                            for i, w in enumerate(words))
            pop = "\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)" if k == 0 else ""
            events.append(f"Dialogue: 0,{ass_time(a / speed)},{ass_time(b / speed)},T,,0,0,0,,{{{base}{pop}}}{text}")
    if not events:
        return ""
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nScaledBorderAndShadow: yes\n"
            f"WrapStyle: 2\nYCbCr Matrix: None\n\n[V4+ Styles]\n"
            f"Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            f"Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
            f"MarginR, MarginV, Encoding\n"
            f"Style: T,{FONT},48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n"
            f"Style: B,{FONT},48,&H00FFFFFF,&H00FFFFFF,&H50000000,&H50000000,-1,0,0,0,100,100,0,0,3,0,0,5,0,0,0,1\n\n"
            f"[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    return head + "\n".join(events) + "\n"


def used_fonts(edit: "Edit") -> set[str]:
    """The fonts the words on the video are in."""
    return {t.font for t in edit.titles if t.font} | ({edit.caption_font} if edit.caption_font else set())


def ass_filter(path: str, used=()) -> str:
    f = f"ass=filename={esc(path)}"
    if (paths.fonts_dir() / "EGTessel-SemiBold.ttf").exists():     # the app's own font, not installed in Windows
        f += f":fontsdir={esc(fonts.saves_dir(used))}"
    return f


# ---------------------------------------------------------------- files named inside filters

def esc(path: str) -> str:
    """A file as a value inside an FFmpeg filter graph, any name at all (C\\:/Users/O\\'Brien/…, quoted). A graph is
    read twice: the graph's level takes the quotes away, the filter's then reads \\: and \\' as a colon and a quote.
    Inside quotes nothing can be escaped, so a quote closes them, is given as \\' and they open again."""
    return "'" + str(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'\''") + "'"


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
        f.append(f"arnndn=m={esc(model_file())}")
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


# the music made quieter by the microphone: about 15 dB down while someone talks, back up over 0.4 s after
DUCK = "sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400:makeup=1"
STEREO = "aresample=48000,aformat=channel_layouts=stereo"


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


def bar_height(H: int) -> int:
    return max(4, int(round(H * 0.008 / 2)) * 2)


def bar_graph(colour: str, length: float, W: int, H: int, fps: float, src: str, bar: str, out: str) -> str:
    """A bar along the bottom that fills from the left as the video plays (length: the saved video's seconds): a strip
    of colour slid in from the left over the picture at src, to out (bar: a pad name for the strip)."""
    h = bar_height(H)
    c = (colour or "#FFFFFF").lstrip("#")[:6]
    return (f"color=c=0x{c}@0.95:s={W}x{h}:r={max(1.0, fps):g},format=rgba{bar};"
            f"{src}{bar}overlay=x='-w+W*min(1,t/{max(0.1, length):.3f})':y=H-h:shortest=1:eval=frame{out}")


def cut_times(parts: list, speed: float = 1.0) -> list[float]:
    """Where the parts saved meet, in the saved video's seconds."""
    out, at = [], 0.0
    for x in parts[:-1]:
        at += as_part(x).out_len
        out.append(at / (speed or 1.0))
    return out


def cut_shape(kind: str, d: float) -> float:
    """How strong a cut's flash, dip or punch is, d seconds after the cut (before it, for a dip): 0…1."""
    if kind == "flash":
        return max(0.0, 1 - d / FLASH) if d >= 0 else 0.0
    if kind == "black":
        return max(0.0, 1 - abs(d) / DIP)
    if kind == "punch":
        return max(0.0, 1 - d / PUNCH_CUT) if d >= 0 else 0.0
    return 0.0


def cut_filters(kind: str, cuts: list[float], fps: float) -> list[str]:
    """The picture's filters for a flash, a dip to black or a zoom punch at each cut (times in the saved video)."""
    cuts = [c for c in cuts if c > 0.05][:400]
    if kind not in ("flash", "black", "punch") or not cuts:
        return []
    if kind == "flash":
        terms = "+".join(f"if(gte(t,{c:.3f}),max(0,1-(t-{c:.3f})/{FLASH:g}),0)" for c in cuts)
        return [f"eq=brightness='0.85*min(1,{terms})':eval=frame"]
    if kind == "black":
        terms = "+".join(f"max(0,1-abs(t-{c:.3f})/{DIP:g})" for c in cuts)
        return [f"eq=brightness='-min(1,{terms})':eval=frame"]
    f = max(1.0, float(fps or 60.0))
    T = f"(in/{f:g})"
    terms = "+".join(f"if(gte({T},{c:.3f}),max(0,1-({T}-{c:.3f})/{PUNCH_CUT:g}),0)" for c in cuts)
    zz = f"(1+0.12*min(1,{terms}))"
    ww, hh = f"(W/{zz})", f"(H/{zz})"
    x, y = f"((W-{ww})/2)", f"((H-{hh})/2)"
    return [f"fps={f:g}", f"perspective=x0='{x}':y0='{y}':x1='{x}+{ww}':y1='{y}':x2='{x}':y2='{y}+{hh}'"
                          f":x3='{x}+{ww}':y3='{y}+{hh}':interpolation=linear:eval=frame"]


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


def _box_px(box, w: int, h: int, least: int = 16) -> tuple[int, int, int, int]:
    """A box given as shares of a w × h picture, in whole even pixels inside it (at least `least` a side)."""
    x, y, bw, bh = (float(v) for v in box[:4])
    X = min(max(0, int(round(min(max(0.0, x), 1.0) * w / 2)) * 2), max(0, w - least))
    Y = min(max(0, int(round(min(max(0.0, y), 1.0) * h / 2)) * 2), max(0, h - least))
    BW = max(least, min(w - X, int(round(bw * w / 2)) * 2))
    BH = max(least, min(h - Y, int(round(bh * h / 2)) * 2))
    return X, Y, BW // 2 * 2, BH // 2 * 2


def crop_px(crop, w: int, h: int) -> tuple[int, int, int, int] | None:
    """The free crop in the recording's pixels (x, y, w, h), even; None when it keeps the whole picture."""
    if not crop or not w or not h:
        return None
    X, Y, CW, CH = _box_px(crop, w, h, 32)
    if (X, Y) == (0, 0) and CW >= w - 1 and CH >= h - 1:
        return None
    return X, Y, CW, CH


def cropped_size(edit: Edit, w: int, h: int) -> tuple[int, int]:
    """The picture's size after the free crop."""
    r = crop_px(edit.crop, w, h)
    return (r[2], r[3]) if r else (w, h)


def split_heights(H: int, share: float) -> tuple[int, int]:
    """The two parts' heights in a frame H high: the top one's share of it, even, the rest below."""
    share = min(SPLIT_SHARES[1], max(SPLIT_SHARES[0], float(share)))
    top = max(2, int(round(H * share / 2)) * 2)
    return top, H - top


def fit_box(box, slot_aspect: float, pic_aspect: float) -> list[float]:
    """A box (shares of a picture whose width over height is pic_aspect) made the shape of its slot (width over
    height), about its centre, as big as it can stay inside the picture."""
    x, y, bw, bh = (float(v) for v in box[:4])
    cx, cy = x + bw / 2, y + bh / 2
    k = slot_aspect / pic_aspect                    # its width over height, in shares
    w = bw
    h = w / k
    if h > 1.0:
        h = 1.0
        w = h * k
    if w > 1.0:
        w = 1.0
        h = w / k
    x = min(max(0.0, cx - w / 2), 1.0 - w)
    y = min(max(0.0, cy - h / 2), 1.0 - h)
    return [x, y, w, h]


def split_slots(frame_aspect: float, share: float) -> tuple[float, float]:
    """The two parts' shapes (width over height) in a frame of this shape, the top one taking `share` of it."""
    share = min(SPLIT_SHARES[1], max(SPLIT_SHARES[0], float(share)))
    return frame_aspect / share, frame_aspect / (1 - share)


def split_fitted(split, frame_aspect: float, pic_aspect: float) -> tuple:
    """A layout (top box, bottom box, share) with each box the shape of its part of the frame; None for the first
    layout: the top right corner above (where a camera often is), as much of the middle as fits below."""
    if split:
        top, bottom, share = split
    else:
        share = 0.4
        top, bottom = [0.7, 0.0, 0.3, 0.3], [0.0, 0.0, 1.0, 1.0]
    s1, s2 = split_slots(frame_aspect, share)
    t = fit_box(top, s1, pic_aspect)
    if not split:
        t[0], t[1] = 1.0 - t[2], 0.0                    # in the corner
    return t, fit_box(bottom, s2, pic_aspect), min(SPLIT_SHARES[1], max(SPLIT_SHARES[0], float(share)))


def split_graph(split, w: int, h: int, W: int, H: int, origin=(0, 0), tag: str = "spl") -> str:
    """The two parts one above the other, W × H, from a picture w × h (its corner at origin in the input, for a
    picture not yet cropped): an unnamed input and output, its own pads named from tag (none of the graph's)."""
    top, bottom, share = split
    h1, h2 = split_heights(H, share)
    parts = []
    for k, (box, sh) in enumerate(((top, h1), (bottom, h2))):
        X, Y, BW, BH = _box_px(box, w, h)
        parts.append(f"[{tag}i{k}]crop={BW}:{BH}:{X + origin[0]}:{Y + origin[1]},scale={W}:{sh}:"
                     f"force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{sh},setsar=1[{tag}o{k}]")
    return f"split=2[{tag}i0][{tag}i1];{parts[0]};{parts[1]};[{tag}o0][{tag}o1]vstack=inputs=2"


def frame_size(aspect: float, most: int) -> tuple[int, int]:
    """A frame of this shape (width over height), its long side `most` pixels, even."""
    if aspect >= 1:
        return most // 2 * 2, max(2, int(round(most / aspect / 2)) * 2)
    return max(2, int(round(most * aspect / 2)) * 2), most // 2 * 2


def frame_preview(edit: Edit, w: int, h: int, fill: str, aspect: float, most: int = 720) -> str:
    """For the editor's player: the picture as a save framed to a shape will have it, small (`most` pixels its long
    side): the free crop and the zoom (held where it starts), then blurred sides, black bars or the two parts. An
    unnamed input and output, its own pads named "fp…"; "" when the player's own crop shows it (Crop)."""
    W, H = frame_size(aspect, most)
    cr = crop_px(edit.crop, w, h)
    if fill == "split" and edit.split is not None and aspect < 1:
        pw, ph = (cr[2], cr[3]) if cr else (w, h)
        return split_graph(edit.split, pw, ph, W, H, origin=(cr[0], cr[1]) if cr else (0, 0), tag="fps")
    if fill not in ("blur", "bars"):
        return ""
    pre = []
    pw, ph = w, h
    if cr:
        pre.append(f"crop={cr[2]}:{cr[3]}:{cr[0]}:{cr[1]}")
        pw, ph = cr[2], cr[3]
    zr = zoom_rect(edit.zoom, pw, ph)
    if zr:
        pre.append(f"crop={zr[2]}:{zr[3]}:{zr[0]}:{zr[1]}")
    head = ",".join(pre) + "," if pre else ""
    if fill == "bars":
        return (f"{head}scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
    bw, bh = max(2, W // 10 // 2 * 2), max(2, H // 10 // 2 * 2)
    return (f"{head}split=2[fpb0][fpf0];[fpb0]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
            f"boxblur=6:2,scale={W}:{H},eq=brightness=-0.05[fpb1];[fpf0]scale={W}:{H}:"
            f"force_original_aspect_ratio=decrease:force_divisible_by=2[fpf1];[fpb1][fpf1]overlay=(W-w)/2:(H-h)/2,"
            f"setsar=1")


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
        f.append(f"lut3d=file={esc(edit.lut)}")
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


def subtitles_filter(srt: str, height: int, font: str = "") -> str:
    size = max(12, int(height * 0.045 * 288 / max(1, height)))    # libass sizes against a 288-high script
    name = fonts.clean(font) or FONT
    f = (f"subtitles=filename={esc(srt)}:force_style='Fontname={name},Fontsize={size},Bold=1,BorderStyle=3,"
         f"Outline=1,Shadow=0,BackColour=&H70000000,MarginV=24'")
    if (paths.fonts_dir() / "EGTessel-SemiBold.ttf").exists():     # the app's own font, not installed in Windows
        f += f":fontsdir={esc(fonts.saves_dir({font} if font else ()))}"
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
