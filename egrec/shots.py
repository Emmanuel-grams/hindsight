"""Screenshots: a picture of a screen or a window, taken by FFmpeg through Windows Graphics Capture (Desktop Duplication
if that can't), as Windows composes it: games in a window or borderless included, Hindsight's own windows left out
when chosen.

A screen in HDR is taken in 16 bits (scRGB: light itself, 1.0 being 80 nits) and tone-mapped here: what Windows shows
as ordinary white stays white, the highlights above it are rolled off smoothly instead of clipping, and the result is
put in sRGB. Without that, an HDR screen's picture comes out washed out.

Everything here runs on a worker thread except to_clipboard."""
from __future__ import annotations

import re
import subprocess

import numpy as np
from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication, QImage

from . import children, paths, sources

_SIZE = re.compile(r"Stream #\d+:\d+.*?Video: rawvideo.*?, (\d{2,5})x(\d{2,5})")
KNEE = 0.8                    # tone mapping: light up to this much of SDR white is kept as it is
TOP = 99.9                    # the frame's brightest light, as a percentile (a few hot pixels don't count)


def _frame(src: str, hdr: bool, timeout: float = 12.0) -> tuple[bytes, int, int] | None:
    """One frame from an FFmpeg source filter: (pixels, width, height): BGRA, or RGBA in half floats for HDR."""
    fmt = "rgbaf16le" if hdr else "bgra"
    args = [paths.ffmpeg(), "-hide_banner", "-nostdin", "-nostats", "-filter_complex", f"{src},hwdownload,format={fmt}",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", fmt, "-"]
    try:
        p = children.adopt(subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            creationflags=paths.no_window()))
    except OSError:
        return None
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        return None
    sizes = _SIZE.findall(err.decode("utf-8", "replace"))
    if p.returncode != 0 or not sizes:
        return None
    w, h = int(sizes[-1][0]), int(sizes[-1][1])
    if len(out) != w * h * (8 if hdr else 4):
        return None
    return out, w, h


def _image(pixels: bytes, w: int, h: int, hdr: bool, white: float) -> QImage:
    if hdr:
        return tone_map(np.frombuffer(pixels, dtype=np.float16).reshape(h, w, 4), white)
    a = np.frombuffer(pixels, dtype=np.uint8).reshape(h, w, 4).copy()
    a[..., 3] = 255                                     # opaque, whatever the capture put there
    return QImage(a.data, w, h, w * 4, QImage.Format.Format_RGB32).copy()


# light (0..1, where 1 is SDR white) to sRGB's 8 bits, through a table on 4096 steps: no powers per pixel
_STEPS = 4096
_SRGB = np.linspace(0.0, 1.0, _STEPS, dtype=np.float64)
_SRGB = np.where(_SRGB <= 0.0031308, _SRGB * 12.92, 1.055 * np.power(_SRGB, 1 / 2.4) - 0.055)
_SRGB = np.clip(np.round(_SRGB * 255), 0, 255).astype(np.uint8)


def tone_map(f16: np.ndarray, white_nits: float) -> QImage:
    """An HDR frame (scRGB half floats, h × w × 4) as an sRGB picture. Light is measured against SDR white
    (white_nits), so what Windows shows as white is 1. A frame with nothing brighter than that is only converted:
    white stays white. One with highlights keeps everything below KNEE as it is and rolls the rest, up to the frame's
    brightest light (its TOP percentile), into what's left below 1, along a curve with no corner, by brightness so
    colours keep their hue; what's still over 1 in one channel is clipped."""
    h, w = f16.shape[:2]
    rgb = f16[..., :3].astype(np.float32)
    rgb *= np.float32(80.0 / max(1.0, white_nits))
    np.nan_to_num(rgb, copy=False, nan=0.0, posinf=64.0, neginf=0.0)
    np.maximum(rgb, 0.0, out=rgb)                       # colours wider than sRGB's: their negative parts go
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    sample = lum[::4, ::4].ravel() if lum.size > 4096 else lum.ravel()
    peak = float(np.percentile(sample, TOP)) if sample.size else 0.0
    over = lum > KNEE
    if peak > 1.0 and over.any():
        # y = K + (L - K) / (1 + (L - K) c): slope 1 at the knee, the peak landing on 1 exactly
        c = (peak - 1.0) / ((1.0 - KNEE) * (peak - KNEE))
        lo = lum[over]
        rolled = np.minimum(KNEE + (lo - KNEE) / (1.0 + (lo - KNEE) * c), 1.0)
        rgb[over] *= (rolled / lo)[:, None]
    idx = np.minimum(rgb * (_STEPS - 1) + 0.5, _STEPS - 1).astype(np.uint16)
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[..., 0] = _SRGB[idx[..., 2]]                    # Format_RGB32 is B, G, R, 255 in memory
    out[..., 1] = _SRGB[idx[..., 1]]
    out[..., 2] = _SRGB[idx[..., 0]]
    out[..., 3] = 255
    return QImage(out.data, w, h, w * 4, QImage.Format.Format_RGB32).copy()


def grab_monitor(m: sources.Monitor, hdr: bool | None = None) -> QImage | None:
    """A picture of the whole screen, at its own size, without the pointer."""
    if hdr is None:
        hdr = sources.hdr_on(m)
    srcs = [f"gfxcapture=hmonitor={m.hmonitor}:capture_cursor=0:capture_border=0:max_framerate=30"
            + (":output_fmt=16bit" if hdr else "")]
    if m.adapter == 0:                                  # Desktop Duplication: only the first graphics card's screens
        srcs.append(f"ddagrab=output_idx={m.output}:framerate=10:draw_mouse=0" + (":output_fmt=16bit" if hdr else ""))
    white = sources.sdr_white(m) if hdr else 0.0
    for src in srcs:
        got = _frame(src, hdr)
        if got is not None:
            return _image(*got, hdr, white)
    if hdr:                                             # 16 bits refused: a picture in 8 bits is still a picture
        return grab_monitor(m, False)
    return None


def grab_window(hwnd: int, hdr: bool = False, white: float = 203.0) -> QImage | None:
    got = _frame(f"gfxcapture=hwnd={hwnd}:capture_cursor=0:capture_border=0:max_framerate=30"
                 + (":output_fmt=16bit" if hdr else ""), hdr)
    if got is None:
        return grab_window(hwnd) if hdr else None
    return _image(*got, hdr, white)


def crop(img: QImage, part: QRect) -> QImage:
    return img.copy(part.intersected(img.rect()))


def save(img: QImage, path) -> bool:
    """As a PNG. On a worker thread: QImage needs no GUI thread for this."""
    try:
        return bool(img.save(str(path), "PNG")) and path.stat().st_size > 0
    except OSError:
        return False


def to_clipboard(img: QImage):
    """On the GUI thread only."""
    QGuiApplication.clipboard().setImage(img)
