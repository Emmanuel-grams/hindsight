"""The webcam's picture in recordings (Settings › Camera): mirrored, zoomed in, a rounded, square or round frame with a
thin border, put anywhere on the picture, and its background taken out (a green screen, or a plain wall from a picture
of it taken beforehand).

All of it is FFmpeg filters on the camera's small picture, on the processor. The frame's shape and border are pictures
made once when capture starts (geq on a single frame) and laid over every camera frame: blend multiplies the camera's
transparency by the shape's, so a background taken out and the shape go together."""
from __future__ import annotations

from pathlib import Path

from . import paths
from .i18n import tr

SHAPES = ("as_is", "rounded", "square", "round")
WHITE = "lum=235:cb=128:cr=128"         # white in YUV (limited range)
GREEN = "0x00b140"                      # the usual green of green screens


def wall_path() -> Path:
    """The picture of the wall behind you (Settings › Camera › Background › Plain wall)."""
    return paths.data_dir() / "camera-wall.png"


def take_wall(cam: str, busy: bool = False) -> str:
    """The camera's whole picture, as the wall behind you (a second in, once the camera has set its light). "" when
    taken, else what went wrong."""
    import subprocess
    out = wall_path()
    tmp = out.with_name("camera-wall.new.png")
    try:
        r = subprocess.run([paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "dshow", "-rtbufsize", "64M",
                            "-i", f"video={cam}", "-vf", "trim=start_frame=30", "-frames:v", "1", "-update", "1", str(tmp)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                           creationflags=paths.no_window())
    except (OSError, subprocess.TimeoutExpired):
        r = None
    if r is None or r.returncode != 0 or not tmp.is_file():
        if busy:
            return tr("The camera is in use by instant replay or a recording, so the picture couldn't be taken. Turn "
                      "instant replay off for a moment and try again, or let more than one program use the camera "
                      "(Windows Settings › Bluetooth & devices › Cameras › your camera).")
        return tr("The camera didn't give a picture. Check that it's connected and not in use by another program.")
    try:
        tmp.replace(out)
    except OSError as e:
        return tr("The picture couldn't be kept: {err}.", err=e.strerror or e)
    return ""


def _even(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def _sdf(cx: float, cy: float, hx: float, hy: float, r: float) -> str:
    """Distance from a pixel's middle to a rounded rectangle (half sizes hx, hy, corner radius r; negative inside), as
    an FFmpeg expression of X and Y."""
    qx = f"(abs(X+0.5-{cx:g})-{hx - r:g})"
    qy = f"(abs(Y+0.5-{cy:g})-{hy - r:g})"
    return f"(hypot(max({qx},0),max({qy},0))+min(max({qx},{qy}),0)-{r:g})"


def _inside(d: str, soft: float = 0.5) -> str:
    """Opacity 0..255 from a distance: 255 inside, smoothed over a pixel at the edge."""
    return f"255*clip({soft:g}-{d},0,1)"


def size_of(s, H: int) -> tuple[int, int, int]:
    """(camera width or 0 when it keeps its own shape, its height, the border) for a picture H high."""
    ch = _even(H * max(10, min(50, int(s["webcam_size"] or 25))) / 100)
    shape = s["webcam_shape"] if s["webcam_shape"] in SHAPES else "as_is"
    cw = ch if shape in ("square", "round") else _even(ch * 16 / 9) if shape == "rounded" else 0
    b = int(s["webcam_border"] or 0)
    border = max(2, _even(H * b / 1080)) if b > 0 else 0
    return cw, ch, border


def position(s, margin: int) -> tuple[str, str]:
    """The overlay's x and y: a corner, or where it was put (fractions of the room there is), margin kept from the
    edges."""
    c = s["webcam_corner"] or "br"
    if c == "free":
        try:
            fx = max(0.0, min(1.0, float(s["webcam_x"])))
            fy = max(0.0, min(1.0, float(s["webcam_y"])))
        except (TypeError, ValueError):
            fx = fy = 1.0
    else:
        fx = 0.0 if c.endswith("l") else 1.0
        fy = 0.0 if c.startswith("t") else 1.0
    return f"{margin}+(W-w-{2 * margin})*{fx:.4f}", f"{margin}+(H-h-{2 * margin})*{fy:.4f}"


def chain(s, index: int, H: int, setpts: str, wall_index: int | None) -> tuple[list[str], bool]:
    """The camera's lines of the filter graph, from input index to [cam] (BGRA, transparent around its shape), and
    whether the wall's picture (input wall_index) is used."""
    cw, ch, b = size_of(s, H)
    shape = s["webcam_shape"] if s["webcam_shape"] in SHAPES else "as_is"
    try:
        z = max(1.0, min(3.0, int(s["webcam_zoom"] or 100) / 100))
    except (TypeError, ValueError):
        z = 1.0
    geo = []                                    # the camera's framing (the wall's picture gets the same)
    if shape in ("square", "round"):
        geo.append(f"crop='min(iw,ih)/{z:g}':'min(iw,ih)/{z:g}'")
    elif shape == "rounded":
        geo.append(f"crop='min(iw,ih*16/9)/{z:g}':'min(ih,iw*9/16)/{z:g}'")
    elif z > 1:
        geo.append(f"crop=iw/{z:g}:ih/{z:g}")
    if s["webcam_mirror"]:
        geo.append("hflip")
    geo.append(f"scale={cw or -2}:{ch}")
    f = [setpts, *geo]
    key = s["webcam_key"] or "off"
    use_wall = key == "wall" and wall_index is not None
    lines = []
    if key == "green":
        f += ["format=yuva444p", f"chromakey=color={GREEN}:similarity=0.13:blend=0.07", "format=gbrap",
              "despill=type=green", "format=yuva444p"]
        lines.append(f"[{index}:v]{','.join(f)}[cam0]")
    elif use_wall:
        # how far each pixel is from the wall's picture, made into transparency: alike is see-through, a few levels
        # in between soften the edge, and a little blur keeps the camera's noise from flickering through
        # (the wall's picture is the camera's whole picture, framed here the same way as the camera)
        f += ["format=gbrp", "split[cama][camb]"]
        lines += [f"[{index}:v]{','.join(f)}",
                  f"[{wall_index}:v]{','.join(geo)},format=gbrp[wall]",
                  "[cama][wall]blend=all_mode=difference,format=gray,"
                  "lut=c0='clip((val-14)*9,0,255)',gblur=sigma=1.5[keymask]",
                  "[camb]format=yuva444p[camd]",
                  "[camd][keymask]alphamerge[cam0]"]
    else:
        f.append("format=yuva444p")
        lines.append(f"[{index}:v]{','.join(f)}[cam0]")
    last = "cam0"
    if shape in ("rounded", "round"):
        r = ch / 2 if shape == "round" else round(ch * 0.12)
        cx, cy = cw / 2, ch / 2
        soft = 1.5 if b else 0.5               # under the border: a pixel further, so no seam shows between them
        inner = _inside(_sdf(cx, cy, cx, cy, r), soft)
        lines += [f"color=c=black:s={cw}x{ch}:r=1:d=1,format=yuva444p,geq=lum=16:cb=128:cr=128:a='{inner}'[shape]",
                  f"[{last}][shape]blend=c0_mode=normal:c1_mode=normal:c2_mode=normal:c3_mode=multiply[cam1]"]
        last = "cam1"
    if b:
        if shape in ("rounded", "round"):
            pw, ph = cw + 2 * b, ch + 2 * b
            r = ch / 2 if shape == "round" else round(ch * 0.12)
            outer = f"clip(0.5-{_sdf(pw / 2, ph / 2, pw / 2, ph / 2, r + b)},0,1)"
            hole = f"clip(0.5-{_sdf(pw / 2, ph / 2, cw / 2, ch / 2, r)},0,1)"
            lines += [f"[{last}]pad={pw}:{ph}:{b}:{b}:color=black@0[cam2]",
                      f"color=c=white:s={pw}x{ph}:r=1:d=1,format=yuva444p,geq={WHITE}:a='255*max({outer}-{hole},0)'[ring]",
                      "[cam2][ring]overlay=0:0:format=yuv444[cam3]"]
            last = "cam3"
        else:
            lines.append(f"[{last}]pad=iw+{2 * b}:ih+{2 * b}:{b}:{b}:color=white[cam2]")
            last = "cam2"
    lines.append(f"[{last}]format=bgra[cam]")
    return lines, use_wall
