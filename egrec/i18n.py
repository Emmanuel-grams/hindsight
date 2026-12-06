"""Hindsight in the user's language: Spanish, Portuguese (Brazil), French or German; English otherwise.

Every word shown goes through tr(), with the English as its key. A language is a file of English → its words in
assets\\lang\\<code>.json; anything a file lacks stays English. Words with a slot in them: tr("Saved {name}.",
name=...): a translation keeps the slots by their names (and may move them). The language is chosen once, when
Hindsight starts (Settings › Startup › Language, or the language of Windows); changing it takes a restart.

Names Hindsight keeps in files (a track's "PC sound", a game's name) stay English inside and are translated only where
they're shown."""
from __future__ import annotations

import ctypes
import json
import locale
import re

from . import paths

LANGUAGES = [("", "The language of Windows"), ("en", "English"), ("es", "Español"), ("pt-BR", "Português (Brasil)"),
             ("fr", "Français"), ("de", "Deutsch")]
CODES = [c for c, _ in LANGUAGES if c]

# names kept in English inside (track titles, kinds of sound): shown in the user's language, also in a sentence
NAMES = {"PC sound", "Microphone", "Second microphone", "Microphone 2", "Mic 2", "Microphones",
         "PC sound and microphone", "Capture card", "Game", "Music", "Sound"}

_PROGRAM = re.compile(r"Program (\d+)$")    # a track of a program chosen by hand: "Program 1", "Program 2"…

code = "en"                         # the language in use
_words: dict[str, str] = {}


def windows_language() -> str:
    """The one of ours closest to the language Windows is shown in (English when it's none of them)."""
    name = ""
    try:
        name = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    except Exception:
        pass
    name = name.replace("_", "-").lower()
    if name.startswith("pt"):
        return "pt-BR"
    for c in ("es", "fr", "de"):
        if name.startswith(c):
            return c
    return "en"


def use(choice: str) -> str:
    """Words from now on in `choice` ("" for the language of Windows); the code in use is returned."""
    global code, _words
    c = choice if choice in CODES else windows_language()
    words: dict[str, str] = {}
    if c != "en":
        try:
            raw = json.loads((paths.assets() / "lang" / f"{c}.json").read_text(encoding="utf-8"))
            words = {k: v for k, v in raw.items() if isinstance(v, str) and v and not k.startswith("@")}
        except (OSError, ValueError, AttributeError):
            words = {}
    code, _words = c, words
    return c


def would_use(choice: str) -> str:
    """The language `choice` stands for ("" is the language of Windows)."""
    return choice if choice in CODES else windows_language()


def tr_in(c: str, text: str, /, **slots) -> str:
    """`text` in another language than the one in use (to say something about it in its own words)."""
    words: dict = {}
    if c != "en":
        try:
            words = json.loads((paths.assets() / "lang" / f"{c}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            words = {}
    s = words.get(text) or text
    try:
        return s.format(**slots) if slots else s
    except (KeyError, IndexError, ValueError):
        return text.format(**slots)


def tr(text: str, /, **slots) -> str:
    """`text` in the user's language, its {slots} filled in."""
    s = _words.get(text, text)
    if not slots:
        return s
    if _words:
        slots = {k: _shown(v) if isinstance(v, str) else v for k, v in slots.items()}
    try:
        return s.format(**slots)
    except (KeyError, IndexError, ValueError):
        return text.format(**slots)             # a translation with a slot misspelled: the English rather than nothing


def trn(one: str, many: str, n: int, /, **slots) -> str:
    """One of two wordings by how many there are ({n} is filled in): tr("{n} clip", "{n} clips", n). French counts 0
    as one; the other languages, only 1."""
    single = n in (0, 1) if code == "fr" else n == 1
    return tr(one if single else many, n=n, **slots)


def _shown(v: str) -> str:
    """A slot's value as it's shown: one of the NAMES or "Program 3" in the user's language, anything else as it is."""
    if v in NAMES:
        return _words.get(v, v)
    m = _PROGRAM.match(v)
    if m:
        return _words.get("Program {n}", "Program {n}").replace("{n}", m.group(1))
    return v


def name(text: str) -> str:
    """A name Hindsight keeps in English inside (a track, a kind of sound), as it's shown."""
    if not text:
        return text
    m = _PROGRAM.match(text)
    if m:
        return _words.get("Program {n}", "Program {n}").replace("{n}", m.group(1))
    return _words.get(text, text)


def language_name(c: str) -> str:
    return dict(LANGUAGES).get(c, c)


def _start():
    """At the first import: the language chosen in the settings, so words made when a module loads are right too."""
    try:
        v = json.loads((paths.data_dir() / "settings.json").read_text(encoding="utf-8")).get("language", "")
    except (OSError, ValueError, AttributeError):
        v = ""
    use(v if isinstance(v, str) else "")


_start()
