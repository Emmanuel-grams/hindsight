"""bin\\egcore.dll, Hindsight's native layer in Rust (native/egcore): loaded once, its functions typed here. None when
it isn't there or isn't the version this code expects; whatever uses it then does without."""
from __future__ import annotations

import ctypes
import threading

from . import paths

VERSION = 3                     # 3: the sound (audio.py's egc_*, and the feeds' egs_*) is in it
_lib = None
_tried = False
_lock = threading.Lock()


class PadEvent(ctypes.Structure):
    _fields_ = [("t", ctypes.c_double), ("dev", ctypes.c_uint32), ("dirs", ctypes.c_uint32),
                ("buttons", ctypes.c_uint32), ("pad", ctypes.c_uint32)]


class CoverArea(ctypes.Structure):
    """One FFmpeg graph's picture for the window covers: the part of the desktop it shows (left, top, right, bottom),
    where that lands in its frames (x, y, width, height) and the frames' size."""
    _fields_ = [("port", ctypes.c_int32), ("slots", ctypes.c_int32), ("dl", ctypes.c_int32), ("dt", ctypes.c_int32),
                ("dr", ctypes.c_int32), ("db", ctypes.c_int32), ("fx", ctypes.c_double), ("fy", ctypes.c_double),
                ("fw", ctypes.c_double), ("fh", ctypes.c_double), ("w", ctypes.c_int32), ("h", ctypes.c_int32)]


def lib():
    global _lib, _tried
    with _lock:
        if _tried:
            return _lib
        _tried = True
        try:
            d = ctypes.CDLL(str(paths.root() / "bin" / "egcore.dll"))
            d.egx_version.restype = ctypes.c_int
            if d.egx_version() != VERSION:
                return None
            d.egx_now.restype = ctypes.c_double
            d.egp_start.restype = ctypes.c_int
            d.egp_stop.restype = None
            d.egp_running.restype = ctypes.c_int
            d.egp_read.argtypes = [ctypes.POINTER(PadEvent), ctypes.c_int]
            d.egp_read.restype = ctypes.c_int
            d.egp_state.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
            d.egp_state.restype = ctypes.c_int
            d.egp_devices.argtypes = [ctypes.c_char_p, ctypes.c_int]
            d.egp_devices.restype = ctypes.c_int
            d.egp_stats.argtypes = [ctypes.POINTER(ctypes.c_double)]
            d.egp_stats.restype = None
            d.egv_visible.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int32), ctypes.c_int]
            d.egv_visible.restype = ctypes.c_int
            d.egv_plan.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(CoverArea), ctypes.c_int, ctypes.POINTER(ctypes.c_int32)]
            d.egv_plan.restype = ctypes.c_int
            d.egv_start.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(CoverArea), ctypes.c_int, ctypes.POINTER(ctypes.c_int32)]
            d.egv_start.restype = ctypes.c_int
            d.egv_stop.restype = None
            d.egv_names.argtypes = [ctypes.c_wchar_p]
            d.egv_names.restype = None
            d.egv_stats.argtypes = [ctypes.POINTER(ctypes.c_double)]
            d.egv_stats.restype = None
            # the sound pump (sound/pump.rs) and the programs' mix (sound/mix.rs)
            u, i64, f64 = ctypes.c_size_t, ctypes.c_int64, ctypes.c_double
            d.egs_feed_new.argtypes = [u, f64, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            d.egs_feed_new.restype = u
            d.egs_feed_set.argtypes = [u, ctypes.POINTER(i64), ctypes.POINTER(f64)]
            d.egs_feed_set.restype = ctypes.c_int
            d.egs_feed_gate.argtypes = [u, ctypes.c_int, f64]
            d.egs_feed_gate.restype = ctypes.c_int
            d.egs_feed_stats.argtypes = [u, ctypes.POINTER(i64), ctypes.POINTER(f64)]
            d.egs_feed_stats.restype = ctypes.c_int
            d.egs_feed_tap.argtypes = [u, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(f64), ctypes.POINTER(u)]
            d.egs_feed_tap.restype = ctypes.c_int
            d.egs_feed_stop.argtypes = [u]
            d.egs_feed_stop.restype = ctypes.c_int
            d.egs_feed_free.argtypes = [u]
            d.egs_feed_free.restype = ctypes.c_int
            d.egs_mix_new.argtypes = [ctypes.c_int, ctypes.c_int, f64]
            d.egs_mix_new.restype = u
            d.egs_mix_source.argtypes = [u, u, f64, u, i64]
            d.egs_mix_source.restype = ctypes.c_int
            d.egs_mix_drop.argtypes = [u, u]
            d.egs_mix_drop.restype = ctypes.c_int
            d.egs_mix_read.argtypes = [u, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(i64)]
            d.egs_mix_read.restype = ctypes.c_int
            d.egs_mix_levels.argtypes = [u, ctypes.POINTER(f64), ctypes.c_int]
            d.egs_mix_levels.restype = ctypes.c_int
            d.egs_mix_close.argtypes = [u]
            d.egs_mix_close.restype = ctypes.c_int
            _lib = d
        except (OSError, AttributeError):
            _lib = None
        return _lib
