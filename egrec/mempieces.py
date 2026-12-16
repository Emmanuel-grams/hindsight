"""Instant replay in memory (Settings › Instant replay › Keep it in memory): FFmpeg writes each piece into a named pipe
of Hindsight's own instead of a file, and the piece is kept in memory. Nothing of the replay is written to the disk
until a clip is saved (its pieces are written then, joined, and deleted again), except a recording's pieces: while
one is made (to_disk), they go on the disk as usual, so a long recording keeps its start and a crash doesn't lose it.

The segment muxer opens seg_000000.ts, seg_000001.ts… one after the other. Each is a pipe here, made before FFmpeg
needs it: while one piece is read, the next one's pipe already waits. Its list (list.csv) names each piece as usual,
so the rest of the engine sees the same pieces, with their bytes in Engine.mem instead of on the disk."""
from __future__ import annotations

import ctypes
import os
import threading

from ctypes import wintypes
from pathlib import Path
from .i18n import tr

BS = chr(92)
PIPE_ACCESS_INBOUND = 1
PIPE_TYPE_BYTE = 0
ERROR_PIPE_CONNECTED = 535
INVALID = ctypes.c_void_p(-1).value
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_k.CreateNamedPipeW.restype = wintypes.HANDLE
_k.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
_k.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
_k.ConnectNamedPipe.restype = wintypes.BOOL
_k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
_k.ReadFile.restype = wintypes.BOOL
_k.CloseHandle.argtypes = [wintypes.HANDLE]
_k.CreateFileW.restype = wintypes.HANDLE
_k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                           wintypes.DWORD, wintypes.HANDLE]


class PieceServer(threading.Thread):
    """Takes the pieces of one capture into store (path the piece would have had -> its bytes)."""

    def __init__(self, folder: Path, tag: str, store: dict, lock: threading.Lock):
        super().__init__(daemon=True, name="pieces-in-memory")
        self.folder, self.store, self.lock = folder, store, lock
        self.base = f"{BS}{BS}.{BS}pipe{BS}hindsight{BS}{os.getpid()}-{tag}"
        self.stop_flag = False
        self.to_disk = False                            # a recording is being made: its pieces go on the disk
        self.n = 0
        self.failed = ""
        self._next = self._make(0)
        if self._next is None:
            self.failed = tr("Windows wouldn't make the pipe for the pieces (error {code}).", code=ctypes.get_last_error())

    @property
    def pattern(self) -> str:
        """FFmpeg's output: where each piece goes."""
        return f"{self.base}{BS}seg_%06d.ts"

    def _pipe_name(self, n: int) -> str:
        return f"{self.base}{BS}seg_{n:06d}.ts"

    def _make(self, n: int):
        # only for this PC (PIPE_REJECT_REMOTE_CLIENTS): Windows would otherwise let another computer open it
        h = _k.CreateNamedPipeW(self._pipe_name(n), PIPE_ACCESS_INBOUND, PIPE_TYPE_BYTE | 0x8, 1, 1 << 20, 1 << 20, 0,
                                None)
        return None if not h or h == INVALID else h

    def run(self):
        buf = ctypes.create_string_buffer(1 << 20)
        got = wintypes.DWORD()
        h = self._next
        while h is not None and not self.stop_flag:
            _k.ConnectNamedPipe(h, None)                # FFmpeg opens it (or already has: ERROR_PIPE_CONNECTED)
            self._next = self._make(self.n + 1)         # ready before FFmpeg finishes this piece
            parts = []
            while _k.ReadFile(h, buf, len(buf), ctypes.byref(got), None) and got.value:
                parts.append(ctypes.string_at(buf, got.value))     # just what came (.raw would copy all 1 MB)
            _k.CloseHandle(h)
            data = b"".join(parts)
            key = str(self.folder / f"seg_{self.n:06d}.ts")
            if data and self.to_disk:
                try:                                    # whole or not at all: the list may name it any moment
                    with open(key + ".part", "wb") as fh:
                        fh.write(data)
                    os.replace(key + ".part", key)
                    data = b""
                except OSError:
                    pass                                # (kept in memory then)
            if data:
                with self.lock:
                    self.store[key] = data
            self.n += 1
            h = self._next
        if h is not None:
            _k.CloseHandle(h)

    def stop(self, wait: float = 3.0):
        """After FFmpeg has ended: the pipe waiting for a piece that won't come is let go, and the last piece kept."""
        self.stop_flag = True
        c = _k.CreateFileW(self._pipe_name(self.n + 1 if self._next is not None else self.n), GENERIC_WRITE, 0, None,
                           OPEN_EXISTING, 0, None)
        if c and c != INVALID:
            _k.CloseHandle(c)
        c = _k.CreateFileW(self._pipe_name(self.n), GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if c and c != INVALID:
            _k.CloseHandle(c)
        if self.is_alive():
            self.join(wait)
