"""Windows backends through the Win32 API (ctypes, no extra dependencies).

SetThreadExecutionState is per thread and is reset when the thread ends, so the
controller's asyncio thread holds it and the OS drops it if Nudge is killed.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from typing import Callable

from nudge.backends.base import (
    BackendError,
    HotkeyBackend,
    IdleInhibitor,
    IdleMonitor,
    PointerMover,
    PowerMonitor,
    PowerState,
    Probe,
)
from nudge.core.hotkeys import parse_hotkey, to_win32

log = logging.getLogger(__name__)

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


class SYSTEM_POWER_STATUS(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("ACLineStatus", ctypes.c_uint8),
        ("BatteryFlag", ctypes.c_uint8),
        ("BatteryLifePercent", ctypes.c_uint8),
        ("SystemStatusFlag", ctypes.c_uint8),
        ("BatteryLifeTime", _DWORD),
        ("BatteryFullLifeTime", _DWORD),
    ]


BATTERY_FLAG_NO_BATTERY, BATTERY_FLAG_UNKNOWN = 128, 255
AC_OFFLINE = 0
PERCENT_UNKNOWN = 255

WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
PM_NOREMOVE = 0
ERROR_HOTKEY_ALREADY_REGISTERED = 1409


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


class WindowsPower(PowerMonitor):
    name = "GetSystemPowerStatus"

    def _read(self) -> SYSTEM_POWER_STATUS:
        st = SYSTEM_POWER_STATUS()
        if not _kernel32().GetSystemPowerStatus(ctypes.byref(st)):
            raise BackendError(f"GetSystemPowerStatus failed (error {ctypes.get_last_error()})")
        return st

    async def probe(self) -> Probe:
        try:
            st = self._read()
        except BackendError as e:
            return Probe(False, str(e))
        if st.BatteryFlag in (BATTERY_FLAG_NO_BATTERY, BATTERY_FLAG_UNKNOWN):
            return Probe(False, "no battery")
        return Probe(True, "kernel32 GetSystemPowerStatus")

    async def state(self) -> PowerState:
        st = self._read()
        percent = None if st.BatteryLifePercent == PERCENT_UNKNOWN else float(st.BatteryLifePercent)
        return PowerState(st.ACLineStatus == AC_OFFLINE, percent)


class WindowsHotkey(HotkeyBackend):
    """RegisterHotKey on a thread of its own, which runs the message loop the
    WM_HOTKEY messages arrive on. Windows drops the hotkey when the thread ends."""

    name = "RegisterHotKey"
    HOTKEY_ID = 1

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None

    async def probe(self) -> Probe:
        try:
            _user32()
        except BackendError as e:
            return Probe(False, str(e))
        return Probe(True, "user32 RegisterHotKey")

    async def bind(self, trigger: str, on_activate: Callable[[], None]) -> str:
        await self.unbind()
        hotkey = parse_hotkey(trigger)
        mods, vk = to_win32(hotkey)
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[str | None] = loop.create_future()

        def report(error: str | None) -> None:
            loop.call_soon_threadsafe(lambda: ready.done() or ready.set_result(error))

        def fire() -> None:
            loop.call_soon_threadsafe(on_activate)

        thread = threading.Thread(target=self._loop, args=(mods, vk, hotkey.text, report, fire),
                                  name="hotkey", daemon=True)
        thread.start()
        error = await ready
        if error:
            await asyncio.to_thread(thread.join, 2)
            raise BackendError(error)
        self._thread = thread
        return hotkey.text

    def _loop(self, mods: int, vk: int, text: str, report, fire) -> None:
        try:
            u, k = _user32(), _kernel32()
            k.GetCurrentThreadId.restype = wintypes.DWORD
            u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = wintypes.BOOL
            u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                       wintypes.UINT, wintypes.UINT]
            msg = wintypes.MSG()
            # Create this thread's message queue, so unbind() can post WM_QUIT to it.
            u.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
            self._thread_id = k.GetCurrentThreadId()
            if not u.RegisterHotKey(None, self.HOTKEY_ID, mods, vk):
                err = ctypes.get_last_error()
                if err == ERROR_HOTKEY_ALREADY_REGISTERED:
                    report(f"{text} is already used by another app; choose another shortcut")
                else:
                    report(f"RegisterHotKey failed (error {err})")
                return
        except Exception as e:  # noqa: BLE001
            report(f"could not set up the shortcut: {e}")
            return
        report(None)
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    fire()
        finally:
            u.UnregisterHotKey(None, self.HOTKEY_ID)

    async def unbind(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        u = _user32()
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        if not u.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0):
            log.warning("could not stop the hotkey thread (error %d)", ctypes.get_last_error())
        await asyncio.to_thread(thread.join, 2)
