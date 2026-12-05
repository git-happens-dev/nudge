"""Windows backends through the Win32 API (ctypes, no extra dependencies).

SetThreadExecutionState is per thread and is reset when the thread ends, so the
controller's asyncio thread holds it and the OS drops it if Nudge is killed.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from nudge.backends.base import BackendError, IdleInhibitor, IdleMonitor, PointerMover, Probe

ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001


# Fixed-width aliases: wintypes.LONG/DWORD are 8 bytes on Linux, which would make
# the struct layouts untestable off Windows.
_LONG, _DWORD, _WORD, _UINT = ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint16, ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", _LONG),
        ("dy", _LONG),
        ("mouseData", _DWORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ctypes.c_size_t),  # ULONG_PTR
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", _WORD),
        ("wScan", _WORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", _DWORD), ("wParamL", _WORD), ("wParamH", _WORD)]


class _INPUTUNION(ctypes.Union):
    # Keyboard/hardware members are here so sizeof(INPUT) matches Win32's.
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", _DWORD), ("u", _INPUTUNION)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", _UINT), ("dwTime", _DWORD)]


def _user32():
    if sys.platform != "win32":
        raise BackendError("not running on Windows")
    return ctypes.WinDLL("user32", use_last_error=True)


def _kernel32():
    if sys.platform != "win32":
        raise BackendError("not running on Windows")
    return ctypes.WinDLL("kernel32", use_last_error=True)


class WindowsInhibitor(IdleInhibitor):
    name = "SetThreadExecutionState"

    def __init__(self) -> None:
        self._active = False

    async def probe(self) -> Probe:
        try:
            _kernel32()
        except BackendError as e:
            return Probe(False, str(e))
        return Probe(True, "kernel32 SetThreadExecutionState")

    def _set(self, flags: int) -> None:
        k = _kernel32()
        k.SetThreadExecutionState.restype = wintypes.DWORD
        k.SetThreadExecutionState.argtypes = [wintypes.DWORD]
        if k.SetThreadExecutionState(flags) == 0:
            raise BackendError("SetThreadExecutionState failed")

    async def inhibit(self, reason: str) -> None:
        if not self._active:
            self._set(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
            self._active = True

    async def uninhibit(self) -> None:
        if self._active:
            self._active = False
            self._set(ES_CONTINUOUS)


class WindowsPointer(PointerMover):
    name = "SendInput"

    def __init__(self) -> None:
        self._started = False

    @property
    def started(self) -> bool:
        return self._started

    async def probe(self) -> Probe:
        try:
            _user32()
        except BackendError as e:
            return Probe(False, str(e))
        return Probe(True, "user32 SendInput (no permission needed)")

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False

    async def move(self, dx: float, dy: float) -> None:
        u = _user32()
        inp = INPUT(type=INPUT_MOUSE)
        inp.u.mi = MOUSEINPUT(int(dx), int(dy), 0, MOUSEEVENTF_MOVE, 0, 0)
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        if u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
            # Fails e.g. when a UAC prompt or another elevated window has focus.
            raise BackendError(f"SendInput was blocked (error {ctypes.get_last_error()})")


class WindowsIdleMonitor(IdleMonitor):
    name = "GetLastInputInfo"

    async def probe(self) -> Probe:
        try:
            await self.idle_seconds()
        except BackendError as e:
            return Probe(False, str(e))
        return Probe(True, "user32 GetLastInputInfo")

    async def idle_seconds(self) -> float:
        u, k = _user32(), _kernel32()
        info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
        if not u.GetLastInputInfo(ctypes.byref(info)):
            raise BackendError("GetLastInputInfo failed")
        k.GetTickCount.restype = wintypes.DWORD
        # Both are 32-bit millisecond tick counts; mask handles the 49.7-day wrap.
        return ((k.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
