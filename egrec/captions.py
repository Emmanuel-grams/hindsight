"""Captions from what's said in a clip: one sound track made into 16 kHz mono and written down by whisper.cpp
(bin/whisper, on this PC: nothing leaves it), each line short enough to read. The speech model (148 MB) is downloaded
once, the first time, after asking."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import paths
from .i18n import tr

MODEL_NAME = "ggml-base.bin"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin"
MODEL_MB = 148
LANGUAGES = [("auto", tr("Find the language")), ("en", tr("English")), ("de", tr("German")), ("fr", tr("French")),
             ("es", tr("Spanish")), ("it", tr("Italian")), ("pt", tr("Portuguese")), ("nl", tr("Dutch")), ("pl", tr("Polish")),
             ("tr", tr("Turkish")), ("ru", tr("Russian")), ("uk", tr("Ukrainian")), ("ja", tr("Japanese")), ("ko", tr("Korean")),
             ("zh", tr("Chinese"))]


def tool() -> Path:
    return paths.bin_dir() / "whisper" / "whisper-cli.exe"


def model() -> Path:
    return paths.cache_dir() / "models" / MODEL_NAME


def ready() -> bool:
    return tool().exists() and model().exists() and model().stat().st_size > 100_000_000


def parse_srt(text: str) -> list[list]:
    """[[start, end, words]] from SRT."""
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        lines = [x for x in block.splitlines() if x.strip()]
        for i, line in enumerate(lines):
            m = re.match(r"\s*(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", line)
            if m:
                g = [int(x) for x in m.groups()]
                a = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                b = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                words = " ".join(x.strip() for x in lines[i + 1:]).strip()
                if words and not re.fullmatch(r"[\[(].*[\])]", words):      # [Music], (applause): not speech
                    out.append([round(a, 3), round(b, 3), words])
                break
    return out


def to_text(lines: list) -> str:
    """The lines as the editor shows them to change: one a line, "0:12.3  words"."""
    def stamp(t: float) -> str:
        m, s = divmod(max(0.0, t), 60)
        return f"{int(m)}:{s:04.1f}"
    return "\n".join(f"{stamp(a)} - {stamp(b)}  {w}" for a, b, w in lines)


def from_text(text: str, old: list) -> list:
    """Lines changed by hand back to [[start, end, words]]; a line without times keeps the times it had."""
    out = []
    for n, line in enumerate(x for x in text.splitlines() if x.strip()):
        m = re.match(r"\s*(\d+):(\d+(?:\.\d+)?)\s*-\s*(\d+):(\d+(?:\.\d+)?)\s+(.*)", line)
        if m:
            a = int(m.group(1)) * 60 + float(m.group(2))
            b = int(m.group(3)) * 60 + float(m.group(4))
            if b > a and m.group(5).strip():
                out.append([round(a, 3), round(b, 3), m.group(5).strip()])
        elif n < len(old):
            out.append([old[n][0], old[n][1], line.strip()])
    return out


class Maker(QObject):
    """Writes down one track of a part of a clip. progress(0…1, what's happening); done(lines, language, error)."""
    progress = Signal(float, str)
    done = Signal(object, str, str)

    def __init__(self):
        super().__init__()
        self.busy = False
        self._proc: subprocess.Popen | None = None
        self._cancel = False

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def download(self):
        """The speech model, once."""
        if self.busy:
            return
        self.busy, self._cancel = True, False
        threading.Thread(target=self._download, daemon=True).start()

    def _download(self):
        out = model()
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".part")
        try:
            req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "Hindsight"})
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or MODEL_MB * 1_000_000)
                got = 0
                while not self._cancel:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    self.progress.emit(min(1.0, got / total), tr("Downloading the speech model… {value} MB", value=got // 1_000_000))
            if self._cancel:
                raise OSError("cancelled")
            if tmp.stat().st_size < 100_000_000:
                raise OSError("the download was cut short")
            os.replace(tmp, out)
            self.busy = False
            self.done.emit([], "", "")
        except OSError as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            self.busy = False
            self.done.emit(None, "", "" if self._cancel else tr("The speech model couldn't be downloaded ({e}).", e=e))

    def start(self, path: str, track: int, start: float, end: float, language: str = "auto"):
        if self.busy:
            return
        self.busy, self._cancel = True, False
        threading.Thread(target=self._run, args=(path, track, start, end, language), daemon=True).start()

    def _run(self, path: str, track: int, start: float, end: float, language: str):
        work = paths.cache_dir() / "captions"
        work.mkdir(parents=True, exist_ok=True)
        wav, base = work / "speech.wav", work / "speech"
        srt = base.with_suffix(".srt")
        lines, lang, err = None, "", ""
        try:
            for p in (wav, srt):
                if p.exists():
                    p.unlink()
            self.progress.emit(0.0, tr("Getting the speech…"))
            r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                                "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", path, "-map", f"0:a:{track}",
                                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                               capture_output=True, creationflags=paths.no_window())
            if self._cancel:
                raise InterruptedError
            if r.returncode or not wav.exists():
                raise RuntimeError("The sound couldn't be read: " + r.stderr.decode("utf-8", "replace")[-200:])
            threads = max(2, min(8, (os.cpu_count() or 4) - 2))
            self._proc = subprocess.Popen(
                [str(tool()), "-m", str(model()), "-f", str(wav), "-l", language, "-osrt", "-of", str(base),
                 "-t", str(threads), "-ml", "42", "-sow", "-pp"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=paths.no_window(),
                cwd=str(tool().parent))
            for raw in self._proc.stdout:
                line = raw.decode("utf-8", "replace")
                m = re.search(r"progress\s*=\s*(\d+)%", line)
                if m:
                    self.progress.emit(int(m.group(1)) / 100, tr("Writing down what's said…"))
                m = re.search(r"auto-detected language:\s*(\w+)", line)
                if m:
                    lang = m.group(1)
            code = self._proc.wait()
            self._proc = None
            if self._cancel:
                raise InterruptedError
            if code or not srt.exists():
                raise RuntimeError("The words couldn't be written down (whisper stopped with an error).")
            lines = [[round(a + start, 3), round(b + start, 3), w]
                     for a, b, w in parse_srt(srt.read_text(encoding="utf-8", errors="replace"))]
            if language != "auto":
                lang = language
        except InterruptedError:
            lines, err = None, ""
        except (OSError, RuntimeError) as e:
            lines, err = None, str(e)
        finally:
            self._proc = None
            for p in (wav, srt):
                try:
                    p.unlink()
                except OSError:
                    pass
        self.busy = False
        self.done.emit(lines, lang, err)
