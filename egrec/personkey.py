"""Settings › Camera › Background › Anything behind you: a person model finds you in the camera's picture, and
everything else is taken out.

The model is Robust Video Matting (MobileNetV3, half precision; bin\\rvm_mobilenetv3_fp16.onnx, GPL-3.0), run by ONNX
Runtime on the graphics card through DirectML (on the processor if that can't be had: slower). It runs in a helper
process of its own (Hindsight started with --person-key), so the app never waits for it:

    camera -> FFmpeg (DirectShow, the picture made 16:9 and the size asked for, RGB) -> the model -> the recording

The model is changed as it's loaded (modelwrap) to take the camera's bytes as they come and give the finished RGBA
picture, so turning the picture into the model's numbers and back runs on the graphics card with it; what the model
carries from one frame to the next stays on the card too. The helper writes each picture straight into the pipe the
recording's FFmpeg reads as raw video (stamped with the time each one comes): Hindsight hands it the pipe once FFmpeg
has opened it (PersonKey), and never touches the frames. Only the newest picture is worked on: if the model is ever
slower than the camera, frames are dropped rather than the picture falling behind.

Measured on an RTX card at 30 frames a second, 1280 x 720: the helper took 70 % of a core with the conversions in numpy
and the frames passed through Hindsight, and takes about a third of that now."""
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

def camera_input(cam: str) -> list[str]:
    """FFmpeg's input for the camera."""
    return ["-f", "dshow", "-rtbufsize", "64M", "-i", f"video={cam}"]


def _output():
    """Where the pictures go, said by Hindsight on standard input once the recording has opened its pipe: the pipe's
    handle, given to this process, or "-" for standard output. None: Hindsight stopped first."""
    try:
        with open(0, "rb", buffering=0, closefd=False) as f:   # file 0 itself: a windowed program may have no sys.stdin
            line = bytearray()
            while len(line) < 32 and not line.endswith(b"\n"):
                c = f.read(1)
                if not c:
                    break
                line += c
    except OSError:
        return None
    word = bytes(line).strip()
    if word != b"-" and not word.isdigit():
        return None
    if not word:
        return None
    if word == b"-":
        return open(1, "wb", buffering=0, closefd=False)
    import msvcrt
    return open(msvcrt.open_osfhandle(int(word), os.O_WRONLY), "wb", buffering=0)


def main(argv: list[str]) -> int:
    i = argv.index("--person-key")
    cam, w, h, ffmpeg, model = argv[i + 1], int(argv[i + 2]), int(argv[i + 3]), argv[i + 4], argv[i + 5]
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError as e:
        _say(tr("The person model's runtime is missing ({name}).", name=e.name))
        return 3
    from . import modelwrap
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        with open(model, "rb") as f:
            wrapped = modelwrap.wrap(f.read())
        sess = ort.InferenceSession(wrapped, so, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    except Exception as e:                      # noqa: BLE001 (any failure to load is said the same way)
        _say(tr("The person model couldn't be loaded: {e}", e=e))
        return 3
    gpu = "DmlExecutionProvider" in sess.get_providers()
    dev = "dml" if gpu else "cpu"
    _say("person model on the graphics card" if gpu else "person model on the processor")
    no_window = 0x08000000 if os.name == "nt" else 0
    cam_proc = subprocess.Popen(
        [ffmpeg, "-hide_banner", "-loglevel", "error", *camera_input(cam),
         "-vf", f"crop='min(iw,ih*16/9)':'min(ih,iw*9/16)',scale={w}:{h},format=rgb24", "-r", str(FPS),
         "-f", "rawvideo", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=no_window)

    # three pictures taking turns: the camera fills one that's neither the newest nor the one being worked on
    bufs = [np.empty((1, h, w, 3), dtype=np.uint8) for _ in range(3)]
    lock = threading.Lock()
    newest: list = [None]                       # the newest whole picture, not yet taken
    busy: list = [None]                         # the one being worked on
    got = threading.Event()
    done = threading.Event()

    def read():
        """The camera's frames as they come."""
        while True:
            with lock:
                k = next(j for j in range(3) if j != newest[0] and j != busy[0])
            view, have, n = memoryview(bufs[k]).cast("B"), 0, w * h * 3
            while have < n:
                got_now = cam_proc.stdout.readinto(view[have:])
                if not got_now:
                    done.set()
                    got.set()
                    return
                have += got_now
            with lock:
                newest[0] = k
            got.set()
    threading.Thread(target=read, daemon=True).start()

    out = _output()
    if out is None:
        cam_proc.kill()
        return 0
    ratio = np.array([max(0.25, min(1.0, 288 / h))], dtype=np.float32)   # the model looks at about 288 lines
    rgba = np.empty((1, h, w, 4), dtype=np.uint8)
    pic = memoryview(rgba).cast("B")
    bind = sess.io_binding()
    bind.bind_cpu_input("downsample_ratio", ratio)
    rgba_out = ort.OrtValue.ortvalue_from_numpy(rgba)       # the model writes the picture straight into rgba
    bind.bind_ortvalue_output("rgba", rgba_out)
    states_in = states_out = None               # what the model carries to the next frame: two sets taking turns
    first = None
    try:
        while True:
            # what has come is looked at after the signal is cleared, never before: a frame and the camera's end can
            # both come between a wait and its clear, and neither may be missed
            with lock:
                k, newest[0] = newest[0], None
                busy[0] = k
            if k is None:
                if done.is_set():
                    break
                got.wait()
                got.clear()
                continue
            frame = bufs[k]
            if states_in is None:
                # the first frame starts from nothing; its states, as big as they'll stay, start the two sets
                zero = np.zeros([1, 1, 1, 1], dtype=np.float16)
                res = sess.run(["rgba", "r1o", "r2o", "r3o", "r4o"], {"rgb": frame, "r1i": zero, "r2i": zero,
                                                                      "r3i": zero, "r4i": zero, "downsample_ratio": ratio})
                rgba[...] = res[0]
                first = res[1:]                 # kept: on the processor the states below are these very arrays
                states_in = [ort.OrtValue.ortvalue_from_numpy(r, dev, 0) for r in first]
                states_out = [ort.OrtValue.ortvalue_from_shape_and_type(r.shape, np.float16, dev, 0) for r in first]
            else:
                bind.bind_cpu_input("rgb", frame)
                for j in range(4):
                    bind.bind_ortvalue_input(f"r{j + 1}i", states_in[j])
                    bind.bind_ortvalue_output(f"r{j + 1}o", states_out[j])
                sess.run_with_iobinding(bind)
                states_in, states_out = states_out, states_in
            have = 0
            while have < len(pic):
                have += out.write(pic[have:])
    except (BrokenPipeError, OSError):
        pass                                    # the recording stopped reading: capture ended
    finally:
        cam_proc.kill()
    if done.is_set():
        err = cam_proc.stderr.read().decode("utf-8", "replace").strip().splitlines()
        _say(tr("The camera stopped. {value}", value=err[-1] if err else ''))
        return 2
    return 0


# ---------------------------------------------------------------- in Hindsight

class PersonKey:
    """The helper for one capture: started with it, handed the pipe FFmpeg reads (Engine's Pipe) once FFmpeg has opened
    it, stopped with it. failed: what went wrong, when it did."""

    def __init__(self, cam: str, w: int, h: int, pipe):
        self.w, self.h, self.pipe = w, h, pipe
        self.failed = ""
        self._lock = threading.Lock()           # the pipe's handle: handed over or closed, not both at once
        from . import children, paths
        # The helper is given the pipe's end as it starts (that handle and its standard ones, nothing else), and is
        # told to use it once FFmpeg has opened the pipe. Given at the start rather than later, it reaches the helper
        # however it's started (from source, Python's own launcher starts it as a process of its own). In Hindsight's
        # job: it and its camera's FFmpeg end with Hindsight, however it ends.
        si = subprocess.STARTUPINFO()
        si.lpAttributeList = {"handle_list": [pipe.h]}
        os.set_handle_inheritable(pipe.h, True)
        try:
            self.proc = children.adopt(subprocess.Popen(helper_command(cam, w, h), stdin=subprocess.PIPE,
                                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                                        creationflags=paths.no_window(), bufsize=0, startupinfo=si,
                                                        close_fds=True))
        finally:
            os.set_handle_inheritable(pipe.h, False)
        self.notes: list[str] = []
        threading.Thread(target=self._errors, daemon=True, name="person-key-errors").start()
        self.thread = threading.Thread(target=self._hand_over, daemon=True, name="person-key")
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

    def _hand_over(self):
        """Once FFmpeg has opened the pipe, the helper is told to write the pictures into its end of it, and Hindsight
        lets go of its own: when the helper ends, FFmpeg sees the camera end and the picture goes on without it."""
        if not self.pipe.connect():
            return
        with self._lock:
            if self.pipe.h is None:
                return                          # stopped meanwhile
            handed = False
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.write(f"{self.pipe.h}\n".encode())
                    handed = True
                except OSError:
                    pass                        # the helper ended: its end went with it
            self.pipe.close()
        if not handed:
            try:
                self.proc.kill()
            except OSError:
                pass
        self.proc.wait()
        bad = [t for t in self.notes if not t.startswith("person model on")]
        self.failed = bad[-1] if bad else tr("the helper ended (code {returncode})", returncode=self.proc.returncode)

    def stop(self):
        with self._lock:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.pipe.unblock()
            self.pipe.close()

    @property
    def on_gpu(self) -> bool:
        return any(t == "person model on the graphics card" for t in self.notes)
