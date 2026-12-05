"""FFmpeg ends with Hindsight, also when Hindsight is ended by force or crashes.

Each long-running FFmpeg goes in a Windows job that is closed when this process ends, however it ends; Windows then
stops everything in it. FFmpeg left running by an earlier run without that (it would go on capturing the screen
for nobody) is stopped when Hindsight starts.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_k.CreateJobObjectW.restype = wintypes.HANDLE
_k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_k.SetInformationJobObject.restype = wintypes.BOOL
_k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_k.AssignProcessToJobObject.restype = wintypes.BOOL
_k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_k.OpenProcess.restype = wintypes.HANDLE
_k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k.TerminateProcess.restype = wintypes.BOOL
_k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k.WaitForSingleObject.restype = wintypes.DWORD
_k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k.CloseHandle.argtypes = [wintypes.HANDLE]

_EXTENDED_LIMITS = 9                     # JobObjectExtendedLimitInformation
_KILL_ON_JOB_CLOSE = 0x2000
_TERMINATE, _SYNCHRONIZE = 0x0001, 0x00100000


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


_job: int | None = None


def _the_job() -> int:
    """The job, made once; its only handle is this process's, so it closes when the process ends."""
    global _job
    if _job is None:
        h = _k.CreateJobObjectW(None, None) or 0
        if h:
            info = _Extended()
            info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            if not _k.SetInformationJobObject(h, _EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)):
                _k.CloseHandle(h)
                h = 0
        _job = h
    return _job


def adopt(proc: subprocess.Popen) -> subprocess.Popen:
    """The program ends when Hindsight ends, however that happens."""
    job = _the_job()
    if job:
        _k.AssignProcessToJobObject(job, int(proc._handle))
    return proc


def stop_orphans() -> int:
    """Stops this app's FFmpeg whose Hindsight is gone. Returns how many were stopped."""
    from . import audio, paths
    own = os.path.normcase(os.path.abspath(paths.ffmpeg()))
    procs = audio.processes()
    stopped = 0
    for pid, (parent, exe) in procs.items():
        if exe.lower() != "ffmpeg.exe" or parent in procs:
            continue
        path = audio.exe_path(pid)
        if not path or os.path.normcase(os.path.abspath(path)) != own:
            continue
        h = _k.OpenProcess(_TERMINATE | _SYNCHRONIZE, False, pid)
        if h:
            if _k.TerminateProcess(h, 1):
                _k.WaitForSingleObject(h, 2000)      # its files are free once it has ended
                stopped += 1
            _k.CloseHandle(h)
    return stopped
