"""Settings › Camera › Background › Anything behind you: a person model finds you in the camera's picture, and
everything else is taken out.

The model is Robust Video Matting (MobileNetV3, half precision; bin\\rvm_mobilenetv3_fp16.onnx, GPL-3.0), run by ONNX
Runtime on the graphics card through DirectML (on the processor if that can't be had: slower). It runs in a helper
process of its own (Hindsight started with --person-key), so the app never waits for it:

    camera -> FFmpeg (DirectShow, the picture made 16:9 and the size asked for, RGB) -> the model -> RGBA on stdout

Hindsight passes the frames on into a pipe the recording's FFmpeg reads as raw video, stamped with the time each one
comes (PersonKey). Only the newest picture is worked on: if the model is ever slower than the camera, frames are
dropped rather than the picture falling behind. Measured on an RTX card: 6.7 ms a frame at 640 x 360, 8.2 at
1280 x 720 (the processor: 41 ms at 640 x 360)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from .i18n import tr

FPS = 30
MODEL = "rvm_mobilenetv3_fp16.onnx"


def _say(text: str):
    """A line for Hindsight (the helper's stderr), if there's anywhere to write it."""
    if sys.stderr is not None:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()


def helper_command(cam: str, w: int, h: int) -> list[str]:
    """How Hindsight starts the helper: the packaged program, or this Python with run.pyw."""
    from . import paths
    args = ["--person-key", cam, str(w), str(h), paths.ffmpeg(), str(paths.bin_dir() / MODEL)]
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, str(paths.root() / "run.pyw"), *args]


def model_present() -> bool:
    from . import paths
    return (paths.bin_dir() / MODEL).is_file()


# ---------------------------------------------------------------- the helper process

def main(argv: list[str]) -> int:
    i = argv.index("--person-key")
    cam, w, h, ffmpeg, model = argv[i + 1], int(argv[i + 2]), int(argv[i + 3]), argv[i + 4], argv[i + 5]
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError as e:
        _say(tr("The person model's runtime is missing ({name}).", name=e.name))
        return 3
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        sess = ort.InferenceSession(model, so, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    except Exception as e:                      # noqa: BLE001 (any failure to load is said the same way)
        _say(tr("The person model couldn't be loaded: {e}", e=e))
        return 3
    gpu = "DmlExecutionProvider" in sess.get_providers()
    _say("person model on the graphics card" if gpu else "person model on the processor")
    no_window = 0x08000000 if os.name == "nt" else 0
    cam_proc = subprocess.Popen(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "dshow", "-rtbufsize", "64M", "-i", f"video={cam}",
         "-vf", f"crop='min(iw,ih*16/9)':'min(ih,iw*9/16)',scale={w}:{h},format=rgb24", "-r", str(FPS),
         "-f", "rawvideo", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=no_window)
    n = w * h * 3
    latest: list = [None]
    got = threading.Event()
    done = threading.Event()

    def read():
        """The camera's frames as they come; only the newest is kept."""
        while True:
            buf = bytearray(n)
            view, have = memoryview(buf), 0
            while have < n:
                k = cam_proc.stdout.readinto(view[have:])
                if not k:
                    done.set()
                    got.set()
                    return
                have += k
            latest[0] = buf
            got.set()
    threading.Thread(target=read, daemon=True).start()

    out = open(1, "wb", buffering=0, closefd=False)
    rec = [np.zeros([1, 1, 1, 1], dtype=np.float16)] * 4
    ratio = np.array([max(0.25, min(1.0, 288 / h))], dtype=np.float32)   # the model looks at about 288 lines
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    names = ["pha", "r1o", "r2o", "r3o", "r4o"]
    # numbers turned over by table, not by arithmetic on half floats (slow in numpy): 0..255 into the model, and the
    # model's transparency (any half float, by its bits) back into 0..255
    to_model = (np.arange(256) / 255).astype(np.float16)
    alpha = np.arange(65536, dtype=np.uint16).view(np.float16).astype(np.float32)
    alpha = (np.clip(np.nan_to_num(alpha, nan=0.0, posinf=1.0, neginf=0.0), 0, 1) * 255 + 0.5).astype(np.uint8)
    try:
        while True:
            got.wait()
            got.clear()
            buf, latest[0] = latest[0], None
            if buf is None:
                if done.is_set():
                    break
                continue
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)
            src = to_model[frame.transpose(2, 0, 1)][None]
            pha, *rec = sess.run(names, {"src": src, "r1i": rec[0], "r2i": rec[1], "r3i": rec[2], "r4i": rec[3],
                                         "downsample_ratio": ratio})
            rgba[..., :3] = frame
            rgba[..., 3] = alpha[pha[0, 0].view(np.uint16)]
            out.write(memoryview(rgba).cast("B"))
    except (BrokenPipeError, OSError):
        pass                                    # Hindsight stopped reading: capture ended
    finally:
        cam_proc.kill()
    if done.is_set():
        err = cam_proc.stderr.read().decode("utf-8", "replace").strip().splitlines()
        _say(tr("The camera stopped. {value}", value=err[-1] if err else ''))
        return 2
    return 0


# ---------------------------------------------------------------- in Hindsight

class PersonKey:
    """The helper for one capture: started with it, its frames passed into the pipe FFmpeg reads (Engine's Pipe),
    stopped with it. failed: what went wrong, when it did."""

    def __init__(self, cam: str, w: int, h: int, pipe):
        self.w, self.h, self.pipe = w, h, pipe
        self.failed = ""
        self.frames = 0
        from . import children, paths
        # in Hindsight's job: it and its camera's FFmpeg end with Hindsight, however it ends
        self.proc = children.adopt(subprocess.Popen(helper_command(cam, w, h), stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                    creationflags=paths.no_window(), bufsize=0))
        self.notes: list[str] = []
        threading.Thread(target=self._errors, daemon=True, name="person-key-errors").start()
        self.thread = threading.Thread(target=self._pass_on, daemon=True, name="person-key")
        self.thread.start()

    @property
    def input_args(self) -> list[str]:
        """FFmpeg's input for the camera: raw RGBA frames, each stamped with the time it comes."""
        return ["-thread_queue_size", "64", "-f", "rawvideo", "-pixel_format", "rgba", "-video_size",
                f"{self.w}x{self.h}", "-framerate", str(FPS), "-use_wallclock_as_timestamps", "1", "-i", self.pipe.name]

    def _errors(self):
        for line in iter(self.proc.stderr.readline, b""):
            t = line.decode("utf-8", "replace").strip()
            if t:
                self.notes.append(t)

    def _pass_on(self):
        if not self.pipe.connect():
            return
        n = self.w * self.h * 4
        buf = bytearray(n)
        view = memoryview(buf)
        while True:
            have = 0
            while have < n:
                k = self.proc.stdout.readinto(view[have:])
                if not k:
                    break
                have += k
            if have < n:
                break
            if not self.pipe.write(buf):
                return                          # FFmpeg ended
            self.frames += 1
        self.pipe.close()                       # FFmpeg sees the camera end: the picture goes on without it
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        bad = [t for t in self.notes if not t.startswith("person model on")]
        self.failed = bad[-1] if bad else tr("the helper ended (code {returncode})", returncode=self.proc.returncode)

    def stop(self):
        try:
            self.proc.kill()
        except OSError:
            pass
        self.pipe.unblock()
        self.pipe.close()

    @property
    def on_gpu(self) -> bool:
        return any(t == "person model on the graphics card" for t in self.notes)
