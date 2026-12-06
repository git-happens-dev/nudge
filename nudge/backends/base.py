"""Abstract backend interfaces.

The core controller only talks to these three interfaces, so it can be tested with
fakes and so every platform can plug in its own implementation.

All methods are coroutines and are called from the single asyncio loop that owns
the controller (see nudge.core.runner). Implementations that wrap blocking system
calls must keep them short.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable


class BackendError(Exception):
    """A backend failed; the message is shown to the user."""


class PermissionDenied(BackendError):
    """The user (or the system) refused the permission the backend needs."""


@dataclass(frozen=True)
class Probe:
    """Result of checking whether a backend can work in this session."""

    available: bool
    detail: str


class Backend(ABC):
    #: Short human-readable name shown in Diagnostics, e.g. "XDG Inhibit portal".
    name: str = "backend"

    @abstractmethod
    async def probe(self) -> Probe:
        """Cheap check that the backend can work here. Must not prompt the user."""

    async def close(self) -> None:
        """Release everything. Called on shutdown; must be safe to call twice."""


class IdleInhibitor(Backend):
    """Prevents screen blanking, locking and automatic suspend."""

    @abstractmethod
    async def inhibit(self, reason: str) -> None:
        """Start inhibiting. Calling it while already inhibiting is a no-op."""

    @abstractmethod
    async def uninhibit(self) -> None:
        """Stop inhibiting. Calling it while not inhibiting is a no-op."""

    async def is_held(self) -> bool:
        """Whether the inhibit taken by inhibit() still exists.

        Return False only when it is definitely gone (e.g. the service that
        held it restarted), and forget it then, so inhibit() takes a new one.
        """
        return True

    async def refresh(self) -> None:
        """Called about once a second while inhibiting, for backends that must keep poking."""

    async def close(self) -> None:
        await self.uninhibit()


class PointerMover(Backend):
    """Injects relative pointer motion."""

    #: Pause between the +1 and the -1 move, so both are seen as separate events.
    nudge_gap: float = 0.02
    #: Why the system ended a started session on its own (e.g. the user pressed
    #: "Stop" in the desktop's remote control indicator), else None.
    closed_reason: str | None = None

    @abstractmethod
    async def start(self) -> None:
        """Prepare to move the pointer. May ask the user for permission.

        Raises PermissionDenied if the user refuses, BackendError on other failures.
        Calling it while already started is a no-op.
        """

    @abstractmethod
    async def move(self, dx: float, dy: float) -> None:
        """Move the pointer by (dx, dy) pixels. Raises BackendError if it can't."""

    @abstractmethod
    async def stop(self) -> None:
        """Undo start(). Calling it while stopped is a no-op."""

    @property
    @abstractmethod
    def started(self) -> bool: ...

    async def nudge(self) -> None:
        """Move one pixel right and back, so the cursor ends where it started."""
        await self.move(1, 0)
        await asyncio.sleep(self.nudge_gap)
        await self.move(-1, 0)

    async def close(self) -> None:
        await self.stop()


class IdleMonitor(Backend):
    """Reports how long the user has been idle."""

    @abstractmethod
    async def idle_seconds(self) -> float:
        """Seconds since the last user input. Raises BackendError if unknown."""


@dataclass(frozen=True)
class PowerState:
    on_battery: bool
    #: Charge of the main battery, or None if there is no battery.
    percent: float | None


class PowerMonitor(Backend):
    """Reports whether the computer runs on battery, and the charge."""

    @abstractmethod
    async def state(self) -> PowerState:
        """Current power state. Raises BackendError if unknown."""


class HotkeyBackend(Backend):
    """A system-wide keyboard shortcut."""

    @abstractmethod
    async def bind(self, trigger: str, on_activate: Callable[[], None]) -> str:
        """Register `trigger` (e.g. "Ctrl+Alt+N") and call on_activate when it is pressed.

        on_activate is called on the asyncio loop. Returns a description of the
        shortcut actually bound (the desktop may let the user choose another).
        Raises PermissionDenied if the user refuses, BackendError otherwise.
        Binding again replaces the previous shortcut.
        """

    @abstractmethod
    async def unbind(self) -> None:
        """Remove the shortcut. Safe to call when nothing is bound."""

    #: True when the desktop decides the final key combination (Nudge only
    #: suggests one), so the settings shouldn't pretend to set it.
    desktop_owned = False
    #: Called with the new description when the user changes the shortcut
    #: outside Nudge (in the desktop's settings).
    on_description: Callable[[str], None] | None = None

    @property
    def can_configure(self) -> bool:
        """Whether configure() can open the desktop's shortcut settings."""
        return False

    async def configure(self) -> None:
        """Open the desktop's own shortcut settings, where it has them."""
        raise BackendError("this system has no shortcut settings to open")

    async def close(self) -> None:
        await self.unbind()


@dataclass
class Candidate:
    """One backend that detect.py considered for a role."""

    name: str
    available: bool
    detail: str


@dataclass
class RoleReport:
    """Diagnostics for one role: which backend was chosen and why."""

    role: str  # "Keep awake", "Stay active", "Idle detection"
    chosen: str | None
    candidates: list[Candidate]


@dataclass
class Backends:
    inhibitor: IdleInhibitor | None = None
    pointer: PointerMover | None = None
    idle: IdleMonitor | None = None
    report: list[RoleReport] | None = None
    #: Extra lines for the Diagnostics panel (session type, sandbox, ...).
    notes: list[str] | None = None
    power: PowerMonitor | None = None
    hotkey: HotkeyBackend | None = None

    async def close(self) -> None:
        for b in (self.pointer, self.inhibitor, self.idle, self.power, self.hotkey):
            if b is not None:
                try:
                    await b.close()
                except Exception:  # noqa: BLE001 - best effort on shutdown
                    pass
