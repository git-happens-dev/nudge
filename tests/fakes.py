"""Fake backends and a controllable clock for testing the core without a desktop."""

from __future__ import annotations

import asyncio

from nudge.backends.base import (
    BackendError,
    HotkeyBackend,
    IdleInhibitor,
    IdleMonitor,
    PermissionDenied,
    PointerMover,
    PowerMonitor,
    PowerState,
    Probe,
)


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeInhibitor(IdleInhibitor):
    name = "fake inhibitor"

    def __init__(self, fail: bool = False) -> None:
        self.active = False
        self.fail = fail
        self.calls: list[str] = []
        self.refreshes = 0

    def lose(self) -> None:
        """Simulate the service holding the inhibit restarting."""
        self.active = False

    async def is_held(self) -> bool:
        return self.active

    async def refresh(self) -> None:
        self.refreshes += 1

    async def probe(self) -> Probe:
        return Probe(True, "fake")

    async def inhibit(self, reason: str) -> None:
        self.calls.append("inhibit")
        if self.fail:
            raise BackendError("inhibit broke")
        self.active = True

    async def uninhibit(self) -> None:
        if self.active:
            self.calls.append("uninhibit")
        self.active = False


class FakePointer(PointerMover):
    name = "fake pointer"
    nudge_gap = 0

    def __init__(self, deny: bool = False, fail_on_move: bool = False, dialog: bool = False) -> None:
        self.deny = deny
        self.fail_on_move = fail_on_move
        #: If set, start() waits like an unanswered permission dialog until answer().
        self.dialog = asyncio.Event() if dialog else None
        self._started = False
        self.moves: list[tuple[float, float]] = []
        self.starts = 0
        self.stops = 0

    async def probe(self) -> Probe:
        return Probe(True, "fake")

    @property
    def started(self) -> bool:
        return self._started

    async def start(self) -> None:
        if self._started:
            return
        self.starts += 1
        if self.dialog is not None:
            await self.dialog.wait()
        if self.deny:
            raise PermissionDenied("denied in test")
        self._started = True

    async def move(self, dx: float, dy: float) -> None:
        if not self._started:
            raise BackendError("not started")
        if self.fail_on_move:
            raise BackendError("session closed")
        self.moves.append((dx, dy))

    async def stop(self) -> None:
        if self._started:
            self.stops += 1
        self._started = False

    def answer(self, allow: bool = True) -> None:
        self.deny = not allow
        assert self.dialog is not None
        self.dialog.set()

    def close_externally(self) -> None:
        """Simulate the user pressing "Stop" in the desktop's indicator."""
        self._started = False
        self.closed_reason = "stopped from the indicator"

    @property
    def nudge_count(self) -> int:
        return len(self.moves) // 2

    @property
    def net_offset(self) -> tuple[float, float]:
        return (sum(m[0] for m in self.moves), sum(m[1] for m in self.moves))


class FakeIdle(IdleMonitor):
    name = "fake idle"

    def __init__(self, idle: float = 0.0, fail: bool = False) -> None:
        self.idle = idle
        self.fail = fail

    async def probe(self) -> Probe:
        return Probe(True, "fake")

    async def idle_seconds(self) -> float:
        if self.fail:
            raise BackendError("idle broke")
        return self.idle


class FakePower(PowerMonitor):
    name = "fake power"

    def __init__(self, on_battery: bool = False, percent: float | None = 80.0) -> None:
        self.on_battery = on_battery
        self.percent = percent
        self.fail = False
        self.calls = 0

    async def probe(self) -> Probe:
        return Probe(True, "fake")

    async def state(self) -> PowerState:
        self.calls += 1
        if self.fail:
            raise BackendError("no power info")
        return PowerState(self.on_battery, self.percent)


class FakeHotkey(HotkeyBackend):
    name = "fake hotkey"

    def __init__(self) -> None:
        self.bound: str | None = None
        self.callback = None
        self.binds: list[str] = []
        self.fail: str | None = None  # "deny" or an error text
        self.dialog: asyncio.Event | None = None  # set to make bind() wait

    async def probe(self) -> Probe:
        return Probe(True, "fake")

    async def bind(self, trigger, on_activate):
        self.binds.append(trigger)
        if self.dialog is not None:
            await self.dialog.wait()
        if self.fail == "deny":
            raise PermissionDenied("declined")
        if self.fail:
            raise BackendError(self.fail)
        self.bound, self.callback = trigger, on_activate
        return trigger

    async def unbind(self):
        self.bound, self.callback = None, None

    def press(self):
        assert self.callback is not None
        self.callback()
