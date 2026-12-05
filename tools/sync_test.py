"""Are sound and picture together in a saved clip? A square flashes white exactly when a beep plays (timed by the sound
card's own clock); the running Hindsight saves a clip; the flashes and beeps in it are found and compared.

    python tools/sync_test.py            (Hindsight must be running with instant replay on)

Keep the PC quiet while it runs (other sound hides the beeps). The beep is this program's own sound, so if Windows'
volume mixer has python.exe turned down, run it with pythonw.exe and send the output to a file.
"""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from egrec import audio  # noqa: E402

FF, FP = str(ROOT / "bin" / "ffmpeg.exe"), str(ROOT / "bin" / "ffprobe.exe")
RATE, SECS, FIRST, BEEP = 48000, 12.0, 1.0, 0.08


def tone() -> "ctypes.Array":
    import math
    n = int(RATE * SECS)
    buf = (ctypes.c_float * (n * 2))()
    t = FIRST
    while t < SECS - 0.5:
        a = int(t * RATE)
        for i in range(int(BEEP * RATE)):
            v = 0.22 * math.sin(2 * math.pi * 1000 * i / RATE)
            buf[(a + i) * 2] = buf[(a + i) * 2 + 1] = v
        t += 1.0
    return buf, n


class Flash(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.white = False
        scr = QApplication.primaryScreen().geometry()
        self.setGeometry(scr.center().x() - 150, scr.center().y() - 150, 300, 300)
        self.t0 = None
        self.timer = QTimer(self, interval=1, timeout=self.tick)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.flashes = []                     # when the square turned white (perf_counter), to check the window itself
        self.last_tick, self.longest = None, 0.0

    def start(self):
        buf, n = tone()
        audio.dll().egc_play(buf, n, 2, RATE, 0.0)
        self.started = time.perf_counter()
        self.timer.start()

    def tick(self):
        now = time.perf_counter()
        if self.last_tick is not None:
            self.longest = max(self.longest, now - self.last_tick)
        self.last_tick = now
        pos = audio.play_position()
        if pos > 0:
            est = now - pos                       # the reported position lags; the smallest estimate is the truest
            self.t0 = est if self.t0 is None else min(self.t0, est)
        if pos < 0 and now - self.started > 2:
            self.timer.stop()
            QApplication.instance().quit()
            return
        if self.t0 is None:
            return
        t = now - self.t0 - FIRST
        on = t >= 0 and (t % 1.0) < BEEP and t < SECS - FIRST - 0.5
        if on != self.white:
            self.white = on
            self.repaint()
            if on:
                self.flashes.append(round(t, 3))

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("white") if self.white else QColor("black"))


def send(cmd: str):
    from PySide6.QtNetwork import QLocalSocket
    s = QLocalSocket()
    s.connectToServer("Hindsight-" + os.environ.get("USERNAME", "user"))
    if not s.waitForConnected(1000):
        sys.exit("Hindsight isn't running")
    s.write(cmd.encode())
    s.flush()
    s.waitForBytesWritten(1000)
    s.disconnectFromServer()


def onsets(values: list[float], times: list[float], level: float, gap: float) -> list[float]:
    out, last = [], -9.0
    for v, t in zip(values, times):
        if v > level and t - last > gap:
            out.append(t)
        if v > level:
            last = t
    return out


def analyse(clip: str, geo):
    x, y, w, h = geo
    # the picture: the square's average brightness, frame by frame
    r = subprocess.run([FF, "-v", "error", "-i", clip, "-map", "0:v", "-vf",
                        f"crop={w - 40}:{h - 40}:{x + 20}:{y + 20},signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                        "-f", "null", "-"], capture_output=True, text=True)
    vt, vv, t = [], [], None
    for line in r.stdout.splitlines():
        if line.startswith("frame:"):
            t = float(line.split("pts_time:")[1])
        elif "YAVG" in line and t is not None:
            vt.append(t)
            vv.append(float(line.split("=")[1]))
    flashes = onsets(vv, vt, (min(vv or [0]) + max(vv or [255])) / 2, 0.5)
    # the sound: the PC sound track (2nd) as raw samples, 1 ms steps
    raw = subprocess.run([FF, "-v", "error", "-i", clip, "-map", "0:a:1", "-af", "bandpass=f=1000:width_type=q:w=8,bandpass=f=1000:width_type=q:w=8", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                         capture_output=True).stdout
    import array
    a = array.array("f")
    a.frombytes(raw[: len(raw) // 4 * 4])
    start = float(json.loads(subprocess.run([FP, "-v", "error", "-select_streams", "a:1", "-show_entries", "stream=start_time",
                                             "-of", "json", clip], capture_output=True, text=True).stdout)["streams"][0]["start_time"])
    step = 48
    env = [max(abs(v) for v in a[i:i + step]) for i in range(0, len(a) - step, step)]
    et = [start + i * step / 48000 for i in range(len(env))]
    beeps = onsets(env, et, 0.4 * max(env or [1]), 0.5)
    pairs = []
    for f in flashes:
        b = min(beeps, key=lambda b: abs(b - f), default=None)
        if b is not None and abs(b - f) < 0.4:
            pairs.append((f, b - f))
    return flashes, beeps, pairs


def main():
    app = QApplication(sys.argv)
    if len(sys.argv) > 1 and sys.argv[1].endswith(".mp4"):          # analyse a clip again: clip x y w h
        flashes, beeps, pairs = analyse(sys.argv[1], tuple(int(v) for v in sys.argv[2:6]))
        print("flashes", [round(f, 3) for f in flashes]); print("beeps  ", [round(b, 3) for b in beeps])
        for f, d in pairs:
            print(f"  flash at {f:7.3f} s   sound {d * 1000:+6.1f} ms")
        return
    clips = Path(os.environ["USERPROFILE"]) / "Videos" / "Hindsight" / "Clips"
    before = set(clips.glob("*.mp4")) if clips.exists() else set()
    win = Flash()
    win.show()
    ratio = win.devicePixelRatioF()
    g = win.geometry()
    geo = (int(g.x() * ratio), int(g.y() * ratio), int(g.width() * ratio), int(g.height() * ratio))
    QTimer.singleShot(500, win.start)
    app.exec()
    print(f"the window drew {len(win.flashes)} flashes, its timer's longest pause {win.longest * 1000:.0f} ms")
    time.sleep(1.5)
    send("do save")
    for _ in range(60):
        time.sleep(0.5)
        new = set(clips.glob("*.mp4")) - before
        # the sidecar is written once the clip is joined; then wait until the file stops growing
        if new and all(Path(str(p) + ".json").exists() for p in new):
            sizes = None
            while sizes != (sizes := [os.path.getsize(p) for p in new]):
                time.sleep(1.0)
            break
    else:
        sys.exit("no clip was saved")
    clip = str(max(new, key=os.path.getmtime))
    print("geometry", geo)
    flashes, beeps, pairs = analyse(clip, geo)
    print(f"clip: {clip}\nflashes found: {len(flashes)}, beeps found: {len(beeps)}, pairs: {len(pairs)}")
    if not beeps:
        print("No beeps in the PC sound track. Is this program turned down in Windows' volume mixer? (Run it with "
              "pythonw.exe if python.exe is.)")
    for f, d in pairs:
        print(f"  flash at {f:7.3f} s   sound {d * 1000:+6.1f} ms")
    if pairs:
        ds = sorted(d for _, d in pairs)
        print(f"median {ds[len(ds) // 2] * 1000:+.1f} ms, spread {(ds[-1] - ds[0]) * 1000:.1f} ms "
              f"(+ = sound later than picture; one frame at 60 fps = 16.7 ms)")


if __name__ == "__main__":
    main()
