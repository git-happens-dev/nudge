"""X11 fallbacks: XTest pointer motion and XScreenSaver idle time (python-xlib).

Only used on real X11 sessions. Under Wayland these would only reach XWayland
clients, so detect.py skips them there.
"""

from __future__ import annotations

import os
import time

from nudge.backends.base import BackendError, IdleInhibitor, IdleMonitor, PointerMover, Probe


def _open_display():
    try:
        from Xlib import display  # noqa: PLC0415 - optional dependency
    except ImportError as e:
        raise BackendError("python-xlib is not installed") from e
    try:
        return display.Display()
    except Exception as e:  # noqa: BLE001 - Xlib raises many types
        raise BackendError(f"cannot open X display {os.environ.get('DISPLAY', '')!r}: {e}") from e


class X11Inhibitor(IdleInhibitor):
    """For X11 sessions without a desktop inhibit service (i3, Openbox, ...).

    Resets the X screen saver every 30 s, like `xset s reset`, which keeps the
    screen from blanking, locking (xss-lock and friends) or going to DPMS sleep.
    It changes no X settings, so nothing is left behind if Nudge is killed.
    logind (if present) additionally blocks automatic suspend.
    """

    name = "X11 screen saver reset + logind"
    PERIOD = 30.0

    def __init__(self, logind: IdleInhibitor | None = None) -> None:
        self._display = None
        self._logind = logind
        self._last_reset = 0.0

    async def probe(self) -> Probe:
        try:
            _open_display().close()
        except BackendError as e:
            return Probe(False, str(e))
        extra = ""
        if self._logind is not None and not (await self._logind.probe()).available:
            self._logind = None
            extra = " (logind unavailable, so automatic suspend is not blocked)"
        return Probe(True, f"resets the X screen saver every {self.PERIOD:g} s{extra}")

    async def inhibit(self, reason: str) -> None:
        if self._display is not None:
            return
        self._display = _open_display()
        self._last_reset = 0.0
        await self.refresh()
        if self._logind is not None:
            try:
                await self._logind.inhibit(reason)
            except BackendError:
                pass  # blanking is still prevented

    async def refresh(self) -> None:
        if self._display is None or time.monotonic() - self._last_reset < self.PERIOD:
            return
        from Xlib import X  # noqa: PLC0415

        try:
            self._display.force_screen_saver(X.ScreenSaverReset)
            self._display.sync()
        except Exception as e:  # noqa: BLE001
            raise BackendError(f"X screen saver reset failed: {e}") from e
        self._last_reset = time.monotonic()

    async def uninhibit(self) -> None:
        d, self._display = self._display, None
        if d is not None:
            d.close()
        if self._logind is not None:
            await self._logind.uninhibit()


class XTestPointer(PointerMover):
    name = "X11 XTest"

    def __init__(self) -> None:
        self._display = None

    @property
    def started(self) -> bool:
        return self._display is not None

    async def probe(self) -> Probe:
        try:
            d = _open_display()
        except BackendError as e:
            return Probe(False, str(e))
        try:
            if not d.has_extension("XTEST"):
                return Probe(False, "X server has no XTEST extension")
        finally:
            d.close()
        return Probe(True, f"XTEST available on {os.environ.get('DISPLAY')}")

    async def start(self) -> None:
        if self._display is None:
            self._display = _open_display()

    async def move(self, dx: float, dy: float) -> None:
        if self._display is None:
            raise BackendError("X display not open")
        from Xlib import X  # noqa: PLC0415

        try:
            # detail=True makes the motion relative to the current position.
            self._display.xtest_fake_input(X.MotionNotify, detail=True, x=int(dx), y=int(dy))
            self._display.sync()
        except Exception as e:  # noqa: BLE001
            raise BackendError(f"XTest failed: {e}") from e

    async def stop(self) -> None:
        d, self._display = self._display, None
        if d is not None:
            d.close()


class XScreenSaverIdleMonitor(IdleMonitor):
    name = "X11 XScreenSaver"

    def __init__(self) -> None:
        self._display = None

    async def probe(self) -> Probe:
        try:
            await self.idle_seconds()
        except BackendError as e:
            return Probe(False, str(e))
        return Probe(True, "MIT-SCREEN-SAVER idle time works")

    async def idle_seconds(self) -> float:
        if self._display is None:
            self._display = _open_display()
            if not self._display.has_extension("MIT-SCREEN-SAVER"):
                self.close_sync()
                raise BackendError("X server has no MIT-SCREEN-SAVER extension")
        try:
            return self._display.screen().root.screensaver_query_info().idle / 1000.0
        except Exception as e:  # noqa: BLE001
            self.close_sync()
            raise BackendError(f"XScreenSaver query failed: {e}") from e

    def close_sync(self) -> None:
        d, self._display = self._display, None
        if d is not None:
            d.close()

    async def close(self) -> None:
        self.close_sync()
