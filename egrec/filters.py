"""Filters on each sound going in, like OBS's: noise suppression (steady noise, or anything that isn't a voice, by
RNNoise's model), a noise gate, a compressor and the rest, in a chain
of the person's own for PC sound, each microphone, the capture card and each program. They run in the sound helper
(egcore.dll, native/egcore/src/sound/fx.rs) as the sound is recorded, and change while it runs: nothing restarts,
instant replay goes on.

In Settings, "sound_filters": {source: [filter, ...]}, the source being "system", "mic", "mic2", "card" or
"app:<program file, lower case>", a filter {"id", "kind", "name", "on", "values": {key: number}}."""
from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass
from .i18n import tr, trn


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    lo: float
    hi: float
    step: float
    default: float
    unit: str = ""
    tip: str = ""

    @property
    def decimals(self) -> int:
        return 0 if self.step >= 1 else 1 if self.step >= 0.1 else 2


@dataclass(frozen=True)
class Kind:
    name: str
    about: str
    glyph: str
    params: tuple = ()


def _ms(key, label, default, hi=1000, tip=""):
    return Param(key, label, 0, hi, 1, default, "ms", tip)


KINDS: dict[str, Kind] = {
    "noise": Kind(tr("Noise suppression"), tr("Takes out steady noise: fans, hiss, hum. It learns the noise as it hears it."),
                  "wave", (Param("db", tr("Suppression level"), -60, 0, 1, -30, "dB",
                                 tr("How far the noise is turned down. Lower takes out more, and can make a voice thin.")),)),
    "voice": Kind(tr("AI noise suppression"), tr("Takes out what isn't a voice: keyboards, clicks, fans, traffic, "
                                                  "breathing. A model trained on voices (RNNoise)."), "mic",
                  (Param("strength", tr("Strength"), 0, 100, 1, 100, "%",
                         tr("How much of the noise is taken out. Less lets a little of the room through, and can sound "
                            "more natural.")),)),
    "gate": Kind(tr("Noise gate"), tr("Silence while the sound stays quiet, so the room isn't heard between words."), "mic_off",
                 (Param("open", tr("Open threshold"), -96, 0, 1, -26, "dB", tr("Louder than this, the sound goes through.")),
                  Param("close", tr("Close threshold"), -96, 0, 1, -32, "dB", tr("Quieter than this, it's silenced.")),
                  _ms("attack", tr("Attack"), 25, 500, tr("How quickly it opens.")),
                  _ms("hold", tr("Hold"), 200, 2000, tr("How long it stays open after the sound gets quiet.")),
                  _ms("release", tr("Release"), 150, 2000, tr("How quickly it closes after that.")))),
    "expander": Kind(tr("Expander"), tr("Quiet sounds made quieter, gently: a softer noise gate."), "volume",
                     (Param("ratio", tr("Ratio"), 1, 20, 0.1, 2, ":1", tr("How much quieter: 2 doubles the distance under "
                                                                     "the threshold.")),
                      Param("threshold", tr("Threshold"), -60, 0, 1, -40, "dB", tr("Quieter than this is turned down.")),
                      _ms("attack", tr("Attack"), 10, 100),
                      _ms("release", tr("Release"), 50, 1000),
                      Param("output", tr("Output gain"), -32, 32, 0.1, 0, "dB"))),
    "compressor": Kind(tr("Compressor"), tr("Loud parts brought down, so the level stays even."), "equalizer",
                       (Param("ratio", tr("Ratio"), 1, 32, 0.5, 10, ":1", tr("How much the sound over the threshold is "
                                                                       "brought down: 10 lets a tenth of it through.")),
                        Param("threshold", tr("Threshold"), -60, 0, 1, -18, "dB", tr("Louder than this is brought down.")),
                        _ms("attack", tr("Attack"), 6, 500),
                        _ms("release", tr("Release"), 60, 1000),
                        Param("output", tr("Output gain"), -32, 32, 0.1, 0, "dB", tr("Turns it all up again afterwards.")))),
    "limiter": Kind(tr("Limiter"), tr("Nothing louder than the threshold: no clipping, however loud it gets."), "gauge",
                    (Param("threshold", tr("Threshold"), -30, 0, 0.1, -6, "dB"),
                     _ms("release", tr("Release"), 60, 1000))),
    "eq": Kind(tr("3-band equalizer"), tr("Bass, middle and treble: below 800 Hz, between, and above 5 kHz."), "equalizer",
               (Param("low", tr("Low"), -20, 20, 0.1, 0, "dB"),
                Param("mid", tr("Middle"), -20, 20, 0.1, 0, "dB"),
                Param("high", tr("High"), -20, 20, 0.1, 0, "dB"))),
    "lowcut": Kind(tr("Low cut"), tr("Cuts the lowest sounds: rumble, desk knocks, hum, wind."), "wave",
                   (Param("freq", tr("Frequency"), 20, 500, 1, 80, "Hz", tr("Lower than this is cut.")),)),
    "highcut": Kind(tr("High cut"), tr("Cuts the highest sounds: hiss and harshness."), "wave",
                    (Param("freq", tr("Frequency"), 1000, 20000, 100, 12000, "Hz", tr("Higher than this is cut.")),)),
    "gain": Kind(tr("Gain"), tr("Louder or quieter, before the volume."), "volume",
                 (Param("db", tr("Gain"), -30, 30, 0.1, 0, "dB"),)),
    "invert": Kind(tr("Invert polarity"), tr("Turns the wave upside down: for a microphone wired the other way round, or "
                                      "two that cancel each other out."), "refresh"),
}
MENU = ["noise", "voice", "gate", "expander", "compressor", "limiter", "eq", "lowcut", "highcut", "gain", "invert"]
SOURCES = {"system": "PC sound", "mic": "Microphone", "mic2": "Second microphone", "card": "Capture card"}
MIME = "application/x-hindsight-filters"
# how late each kind gives its sound out, ms at 48 kHz (made up for: the sound is put back where it belongs); the sound
# helper reports the exact frames (egc_fx_set)
LATE_MS = {"noise": 10.7, "voice": 20.0}


def late_ms(filters: list[dict]) -> float:
    """How much later the filters that are on give the sound out, ms (about: at 48 kHz)."""
    return sum(LATE_MS.get(f.get("kind", ""), 0.0) for f in filters if f.get("on", True))


def source_name(source: str, programs: dict | None = None) -> str:
    """"Microphone", or a program's name (from the Capture page's list when known)."""
    if source in SOURCES:
        return SOURCES[source]
    exe = source[4:] if source.startswith("app:") else source
    for a in (programs or {}).values() if isinstance(programs, dict) else programs or []:
        if str(a.get("exe", "")).lower() == exe:
            return a.get("name") or a["exe"]
    return exe[:-4] if exe.endswith(".exe") else exe


def app_source(exe: str) -> str:
    return "app:" + exe.lower()


def chain(s, source: str) -> list[dict]:
    """The source's filters, a copy (changed through set_chain)."""
    got = (s["sound_filters"] or {}).get(source) or []
    return [clean(f) for f in got if isinstance(f, dict) and f.get("kind") in KINDS]


def set_chain(s, source: str, filters: list[dict]):
    every = copy.deepcopy(dict(s["sound_filters"] or {}))       # a new object: the feeds see it changed
    if filters:
        every[source] = [clean(f) for f in filters]
    else:
        every.pop(source, None)
    s.set("sound_filters", every)


def clean(f: dict) -> dict:
    kind = KINDS[f["kind"]]
    vals = f.get("values") if isinstance(f.get("values"), dict) else {}
    out = {}
    for p in kind.params:
        try:
            v = float(vals.get(p.key, p.default))
        except (TypeError, ValueError):
            v = p.default
        out[p.key] = min(p.hi, max(p.lo, v))
    try:
        fid = int(f.get("id"))
    except (TypeError, ValueError):
        fid = new_id()
    return {"id": fid, "kind": f["kind"], "name": str(f.get("name") or kind.name)[:60], "on": f.get("on", True) is not False,
            "values": out}


def new_id() -> int:
    return random.randint(1, 2 ** 31 - 1)


def new(kind: str, taken: list[dict]) -> dict:
    """A filter with its defaults, named after its kind ("Compressor 2" when there's one already)."""
    name = KINDS[kind].name
    names = {f.get("name") for f in taken}
    n = 2
    unique = name
    while unique in names:
        unique = f"{name} {n}"
        n += 1
    return clean({"id": new_id(), "kind": kind, "name": unique, "on": True, "values": {}})


def spec(filters: list[dict]) -> str:
    """The chain as the sound helper takes it: the filters that are on, a line each."""
    lines = []
    for f in filters:
        if not f.get("on", True) or f.get("kind") not in KINDS:
            continue
        vals = f.get("values") or {}
        nums = " ".join(f"{float(vals.get(p.key, p.default)):.4f}" for p in KINDS[f["kind"]].params)
        lines.append(f"{int(f['id'])} {f['kind']} {nums}".rstrip())
    return "\n".join(lines)


def spec_of(s, source: str | None) -> str:
    if not source:
        return ""
    got = (s["sound_filters"] or {}).get(source)
    return spec(got) if got else ""


def count_on(s, source: str) -> int:
    return sum(1 for f in chain(s, source) if f["on"])


def programs(s) -> set[str]:
    """Program files (lower case) with a filter that's on: their sound is mixed here, so it can be filtered."""
    return {k[4:] for k, v in (s["sound_filters"] or {}).items()
            if k.startswith("app:") and any(isinstance(f, dict) and f.get("on", True) is not False for f in v or [])}


def summary(filters: list[dict]) -> str:
    on = [f["name"] for f in filters if f["on"]]
    if not filters:
        return tr("No filters")
    if not on:
        return trn("{n} filter, all off", "{n} filters, all off", len(filters))
    return ", ".join(on)


def to_clipboard(filters: list[dict]) -> bytes:
    return json.dumps({"hindsight_filters": filters}).encode("utf-8")


def from_clipboard(data: bytes) -> list[dict]:
    """Pasted filters, as new ones (ids of their own); [] when it isn't filters."""
    try:
        got = json.loads(bytes(data).decode("utf-8")).get("hindsight_filters")
    except (ValueError, AttributeError, UnicodeDecodeError):
        return []
    out = []
    for f in got if isinstance(got, list) else []:
        if isinstance(f, dict) and f.get("kind") in KINDS:
            g = clean(f)
            g["id"] = new_id()
            out.append(g)
    return out


def value_text(p: Param, v: float) -> str:
    if p.unit == ":1":
        return f"{v:.{p.decimals}f}:1"
    if p.unit == "Hz" and v >= 1000:
        return tr("{value:.1f} kHz", value=v / 1000)
    sign = "+" if p.unit == "dB" and v > 0 and p.lo < 0 < p.hi else ""
    return f"{sign}{v:.{p.decimals}f} {p.unit}".strip()
