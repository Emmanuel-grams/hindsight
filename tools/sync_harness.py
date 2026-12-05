"""Sound and picture together? The real engine records while, in the same process, a square flashes white exactly when
a beep plays; a clip is saved and every flash is matched with its beep.

    python tools/sync_harness.py          (Hindsight itself must be closed)
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import sync_test  # noqa: E402
from egrec.engine import Engine  # noqa: E402
from egrec.settings import Settings  # noqa: E402


def main():
    app = QApplication(sys.argv)
    settings = Settings()
    settings.values["replay_on_start"] = True
    engine = Engine(settings)
    win = sync_test.Flash()
    result = {}

    def saved(path, kind):
        result["clip"] = path
        QTimer.singleShot(200, app.quit)

    def flash_done():
        QTimer.singleShot(1500, engine.save_clip)

    engine.saved.connect(saved)
    engine.notice.connect(lambda t, k, p: print("notice:", t))

    def begin():
        if not engine.replay_active or engine.replay_starting:
            QTimer.singleShot(300, begin)
            return
        win.show()
        QTimer.singleShot(1500, win.start)

    win.timer.timeout.disconnect()

    def tick():
        now = time.perf_counter()
        pos = sync_test.audio.play_position()
        if pos > 0:
            est = now - pos
            win.t0 = est if win.t0 is None else min(win.t0, est)
        if pos < 0 and now - win.started > 2:
            win.timer.stop()
            win.hide()
            flash_done()
            return
        if win.t0 is None:
            return
        t = now - win.t0 - sync_test.FIRST
        on = t >= 0 and (t % 1.0) < sync_test.BEEP and t < sync_test.SECS - sync_test.FIRST - 0.5
        if on != win.white:
            win.white = on
            win.repaint()

    win.timer.timeout.connect(tick)
    QTimer.singleShot(500, begin)
    QTimer.singleShot(90000, app.quit)
    app.exec()
    engine.shutdown()
    clip = result.get("clip")
    if not clip:
        sys.exit("no clip was saved")
    r = win.devicePixelRatioF()
    g = win.geometry()
    geo = (int(g.x() * r), int(g.y() * r), int(g.width() * r), int(g.height() * r))
    flashes, beeps, pairs = sync_test.analyse(clip, geo)
    print("clip:", clip)
    print("flashes", [round(f, 3) for f in flashes])
    print("beeps  ", [round(b, 3) for b in beeps])
    for f, d in pairs:
        print(f"  flash at {f:7.3f} s   sound {d * 1000:+6.1f} ms")
    if pairs:
        ds = sorted(d for _, d in pairs)
        print(f"median {ds[len(ds) // 2] * 1000:+.1f} ms, spread {(ds[-1] - ds[0]) * 1000:.1f} ms "
              "(+ = sound later than picture; one frame at 60 fps = 16.7 ms)")


if __name__ == "__main__":
    main()
