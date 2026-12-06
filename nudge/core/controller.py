"""The state machine: Off / Keep awake / Keep awake + Stay active.

The controller is UI-independent and runs on one asyncio loop. Call tick()
periodically (run() does that); everything time-based (timers, schedule, nudges,
inhibit health checks) is decided in tick() from the injected clock, so tests
can drive it step by step.

Starting the pointer session can wait on a permission dialog for as long as the
user leaves it open, so it runs as a separate task outside the lock: Off, timers,
the schedule and Quit keep working meanwhile and cancel it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Callable

from nudge.backends.base import Backends, BackendError, PermissionDenied
from nudge.core.config import Settings

log = logging.getLogger(__name__)

WAITING_FOR_PERMISSION = "Waiting for permission to move the pointer…"


class Mode(str, Enum):
    OFF = "off"
    AWAKE = "awake"  # keep awake
    ACTIVE = "active"  # keep awake + stay active

    @property
    def label(self) -> str:
        return {"off": "Off", "awake": "Keep awake", "active": "Keep awake + Stay active"}[self.value]


@dataclass(frozen=True)
class Status:
    #: What the user asked for.
    mode: Mode
    #: What is actually applied right now (lower than mode outside the schedule).
    effective: Mode
    #: Epoch seconds when the timer turns Nudge off, or None.
    until: float | None
    #: Length in seconds of the running timer (for progress displays), or None.
    timer_total: float | None
    inhibiting: bool
    pointer_session: bool
    #: Why effective is lower than mode, if it is.
    paused: str | None
    #: Last thing worth telling the user (errors, fallbacks).
    message: str | None
    last_nudge: float | None
    nudges: int
    #: Whether "Stay active" can work at all on this system.
    can_stay_active: bool
    #: Whether "only when idle" can work (an idle monitor exists).
    idle_supported: bool
    #: Power source, if known: None when there is no battery or no way to tell.
    on_battery: bool | None = None
    battery_percent: float | None = None
    #: Whether this system can tell the battery level.
    power_supported: bool = False
    #: The global shortcut as bound (e.g. "Ctrl+Alt+N"); "" if bound but the
    #: desktop didn't say which keys; None if not bound.
    hotkey: str | None = None
    hotkey_error: str | None = None
    hotkey_supported: bool = False
    #: The desktop picks the keys (Linux portal); Nudge only suggests them.
    hotkey_desktop_owned: bool = False
    hotkey_configurable: bool = False

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["mode"] = self.mode.value
        d["effective"] = self.effective.value
        return d


StatusListener = Callable[[Status], None]
EventListener = Callable[[str, str], None]  # (kind, text)


class Controller:
    #: Seconds to wait before retrying a failed inhibit.
    INHIBIT_RETRY = 30.0
    #: Seconds between checks that the inhibit still exists.
    INHIBIT_CHECK = 30.0
    #: Longest accepted timer.
    MAX_DURATION = 7 * 24 * 3600.0
    #: A gap this long between two ticks (which run every second) means the
    #: computer was asleep in between.
    SLEEP_GAP = 90.0
    #: Seconds between battery checks.
    POWER_CHECK = 30.0

    def __init__(
        self,
        backends: Backends,
        settings: Settings,
        clock: Callable[[], float] = time.time,
        save_settings: Callable[[Settings], None] | None = None,
    ) -> None:
        self.backends = backends
        self.settings = settings
        self._clock = clock
        self._save = save_settings or (lambda s: None)
        self._lock = asyncio.Lock()
        self._status_listeners: list[StatusListener] = []
        self._event_listeners: list[EventListener] = []

        self._mode = Mode.OFF
        self._until: float | None = None
        self._timer_total: float | None = None
        self._inhibiting = False
        self._inhibit_retry_at = 0.0
        self._inhibit_checked_at = 0.0
        self._inhibit_error: str | None = None
        self._paused: str | None = None
        self._message: str | None = None
        self._last_nudge: float | None = None
        self._next_nudge = 0.0
        self._nudges = 0
        self._pointer_blocked: str | None = None
        self._pointer_running = False  # we started it and haven't stopped it
        self._start_task: asyncio.Task | None = None
        self._closed = False
        self._last_status: Status | None = None
        self._last_apply: float | None = None
        self._power_checked_at: float | None = None
        self._on_battery: bool | None = None
        self._battery_percent: float | None = None
        self._battery_low = False
        self._hotkey_bound: str | None = None  # the settings trigger that is bound
        self._hotkey_desc: str | None = None
        self._hotkey_error: str | None = None
        self._hotkey_failed: str | None = None  # don't retry this one until settings change
        self._hotkey_task: asyncio.Task | None = None
        self._hotkey_target: str | None = None
        self._background: set[asyncio.Task] = set()
        if backends.hotkey is not None:
            backends.hotkey.on_description = self._on_hotkey_description

    # ----------------------------------------------------------------- listeners

    def subscribe(self, fn: StatusListener) -> None:
        self._status_listeners.append(fn)
        if self._last_status is None:
            self._last_status = self.status
        fn(self._last_status)

    def on_event(self, fn: EventListener) -> None:
        self._event_listeners.append(fn)

    def _emit(self, kind: str, text: str) -> None:
        for fn in self._event_listeners:
            try:
                fn(kind, text)
            except Exception:  # noqa: BLE001
                log.exception("event listener failed")

    def _notify(self) -> None:
        st = self.status
        if st == self._last_status:
            return
        self._last_status = st
        for fn in self._status_listeners:
            try:
                fn(st)
            except Exception:  # noqa: BLE001
                log.exception("status listener failed")

    @property
    def status(self) -> Status:
        b = self.backends
        return Status(
            mode=self._mode,
            effective=self._effective(self._clock()),
            until=self._until,
            timer_total=self._timer_total,
            inhibiting=self._inhibiting,
            pointer_session=bool(b.pointer and b.pointer.started),
            paused=self._paused,
            message=self._message or self._inhibit_error,
            last_nudge=self._last_nudge,
            nudges=self._nudges,
            can_stay_active=b.pointer is not None,
            idle_supported=b.idle is not None,
            on_battery=self._on_battery,
            battery_percent=self._battery_percent,
            power_supported=b.power is not None,
            hotkey=self._hotkey_desc,
            hotkey_error=self._hotkey_error,
            hotkey_supported=b.hotkey is not None,
            hotkey_desktop_owned=bool(b.hotkey and b.hotkey.desktop_owned),
            hotkey_configurable=bool(b.hotkey and b.hotkey.can_configure),
        )

    # ------------------------------------------------------------------ commands

    async def set_mode(self, mode: Mode | str, duration: float | None = None) -> Status:
        """Switch mode. duration (seconds) turns Nudge off again after that long.

        Returns without waiting for a permission dialog; the status then says
        it is waiting.
        """
        mode = Mode(mode)
        if duration is not None:
            duration = float(duration)
            if not math.isfinite(duration) or duration < 0 or duration > self.MAX_DURATION:
                raise ValueError("duration must be between 0 and 7 days")
        async with self._lock:
            if not self._closed:
                self._set_mode(mode, duration)
                await self._apply()
        return self.status

    async def toggle(self) -> Status:
        async with self._lock:
            if not self._closed:
                mode = Mode.OFF if self._mode != Mode.OFF else Mode(self.settings.last_mode)
                self._set_mode(mode, None)
                await self._apply()
        return self.status

    def _set_mode(self, mode: Mode, duration: float | None) -> None:
        self._mode = mode
        self._until = self._clock() + duration if (duration and mode != Mode.OFF) else None
        self._timer_total = duration if self._until is not None else None
        self._message = None
        self._inhibit_retry_at = 0.0  # a fresh request deserves a fresh try
        if mode == Mode.ACTIVE:
            self._pointer_blocked = None  # an explicit choice is worth another try
        if mode != Mode.OFF and self.settings.last_mode != mode.value:
            self.settings.last_mode = mode.value
            self._save(self.settings)

    async def apply_settings(self, settings: Settings) -> None:
        async with self._lock:
            # Keep values that only the controller and backends change.
            settings = replace(
                settings,
                portal_restore_token=self.settings.portal_restore_token,
                last_mode=self.settings.last_mode,
            )
            settings.validate()
            if (settings.hotkey_enabled, settings.hotkey) != (self.settings.hotkey_enabled, self.settings.hotkey):
                self._hotkey_failed = None  # a changed shortcut deserves a fresh try
            self.settings = settings
            if self._last_nudge is not None:
                self._next_nudge = min(self._next_nudge, self._last_nudge + settings.nudge_interval)
            self._save(settings)
            if not self._closed:
                await self._apply()

    async def update_settings(self, **changes) -> None:
        """Change a few settings fields (e.g. undo a start_on_login that failed)."""
        async with self._lock:
            self.settings = replace(self.settings, **changes)
            self.settings.validate()
            self._save(self.settings)

    def store_restore_token(self, token: str | None) -> None:
        """Called by the RemoteDesktop backend when the portal hands out a token."""
        if token != self.settings.portal_restore_token:
            self.settings.portal_restore_token = token
            self._save(self.settings)

    async def configure_hotkey(self) -> None:
        """Open the desktop's own settings for Nudge's shortcut (Linux portal v2)."""
        hk = self.backends.hotkey
        if hk is None:
            raise BackendError("keyboard shortcuts are not available here")
        await hk.configure()

    async def tick(self) -> None:
        async with self._lock:
            if not self._closed:
                await self._apply()

    async def run(self, period: float = 1.0) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("tick failed")
            await asyncio.sleep(period)

    async def wait_for_pointer(self) -> None:
        """Wait until a pending permission request is answered (for tests and the CLI)."""
        task = self._start_task
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        """Release the inhibitor and the pointer session. Safe to call twice.

        After this, commands are ignored, so a late IPC call can't re-inhibit.
        """
        self._closed = True
        for task in [self._hotkey_task, *self._background]:
            if task is not None:
                task.cancel()
        async with self._lock:
            await self._stop_pointer()
            await self._release_inhibit()
            await self.backends.close()
            self._notify()

    # ------------------------------------------------------------------- engine

    def _effective(self, now: float) -> Mode:
        target = self._mode
        if target == Mode.OFF:
            return target
        try:
            allowed = self.settings.schedule.allows(datetime.fromtimestamp(now))
        except (ValueError, TypeError, OverflowError):
            allowed = True  # a broken schedule must not break keep-awake
        if not allowed:
            return Mode.OFF
        if target == Mode.ACTIVE and (self.backends.pointer is None or self._pointer_blocked):
            return Mode.AWAKE
        return target

    async def _apply(self) -> None:
        now = self._clock()
        await self._check_sleep(now)
        await self._check_power(now)

        if self._until is not None and now >= self._until:
            self._mode, self._until, self._timer_total = Mode.OFF, None, None
            self._message = None
            self._emit("timer_ended", "Timer ended: your computer can sleep again.")

        target = self._effective(now)
        self._paused = None
        if self._mode != Mode.OFF and target == Mode.OFF:
            self._paused = f"Outside scheduled hours ({self.settings.schedule.describe()})"

        if target == Mode.OFF:
            await self._stop_pointer()
            await self._release_inhibit()
        else:
            await self._ensure_inhibit(now)
            if target == Mode.ACTIVE:
                await self._run_pointer(now)
            else:
                await self._stop_pointer()

        self._sync_hotkey()
        self._notify()

    # ------------------------------------------------------------------- hotkey

    def _sync_hotkey(self) -> None:
        hk = self.backends.hotkey
        if hk is None or self._closed:
            return
        want = self.settings.hotkey if self.settings.hotkey_enabled else None
        task = self._hotkey_task
        if task is not None:
            if self._hotkey_target != want:
                task.cancel()  # e.g. turned off while the desktop's dialog is open
            return
        if want == self._hotkey_bound or (want is not None and want == self._hotkey_failed):
            return
        self._hotkey_target = want
        self._hotkey_task = asyncio.create_task(self._bind_hotkey(want), name="hotkey")

    async def _bind_hotkey(self, want: str | None) -> None:
        hk = self.backends.hotkey
        assert hk is not None
        error = None
        desc = None
        try:
            if want is None:
                await hk.unbind()
            else:
                desc = await hk.bind(want, self._on_hotkey)
        except PermissionDenied as e:
            error = f"The keyboard shortcut was not allowed ({e})."
        except (BackendError, ValueError) as e:
            error = f"Could not set up the keyboard shortcut: {e}"
        except asyncio.CancelledError:
            self._hotkey_bound = self._hotkey_desc = None
            raise
        finally:
            self._hotkey_task = None
        if error:
            log.warning(error)
            self._hotkey_bound, self._hotkey_desc = None, None
            self._hotkey_failed, self._hotkey_error = want, error
            self._emit("notice", error)
        else:
            self._hotkey_bound, self._hotkey_desc = want, desc
            self._hotkey_error = None
            if want:
                log.info("keyboard shortcut bound: %s", desc or want)
        self._notify()

    def _on_hotkey_description(self, desc: str) -> None:
        if self._hotkey_bound is not None:
            self._hotkey_desc = desc
            self._notify()

    def _on_hotkey(self) -> None:
        if self._closed:
            return
        task = asyncio.create_task(self.toggle(), name="hotkey-toggle")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # --------------------------------------------------------- automatic off

    def _auto_off(self, text: str) -> None:
        log.info(text)
        self._mode, self._until, self._timer_total = Mode.OFF, None, None
        self._message = text  # stays visible in the window until the next choice
        self._emit("auto_off", text)

    async def _check_sleep(self, now: float) -> None:
        last, self._last_apply = self._last_apply, now
        if last is None or now - last < self.SLEEP_GAP:
            return
        log.info("woke up after about %d s", now - last)
        self._inhibit_checked_at = 0.0  # the service holding the inhibit may have restarted
        if self._mode == Mode.OFF or not self.settings.off_after_sleep:
            return
        if self._until is not None and now >= self._until:
            return  # the timer ended while asleep; the timer message says it all
        self._auto_off("Nudge turned off because the computer was asleep.")

    async def _check_power(self, now: float) -> None:
        power = self.backends.power
        if power is None:
            return
        if self._power_checked_at is not None and now - self._power_checked_at < self.POWER_CHECK:
            return
        self._power_checked_at = now
        try:
            st = await power.state()
        except BackendError as e:
            log.debug("battery check failed: %s", e)
            return
        self._on_battery, self._battery_percent = st.on_battery, st.percent
        threshold = self.settings.low_battery_percent
        low = st.on_battery and st.percent is not None and st.percent <= threshold
        was_low, self._battery_low = self._battery_low, low
        # Only act when the battery *becomes* low, so turning Nudge back on
        # by hand afterwards sticks.
        if low and not was_low and self._mode != Mode.OFF and self.settings.off_on_low_battery:
            self._auto_off(f"Nudge turned off because the battery is at {st.percent:.0f}%.")

    async def _ensure_inhibit(self, now: float) -> None:
        inh = self.backends.inhibitor
        if inh is None:
            self._inhibit_error = "No way to keep this system awake was found (see Diagnostics)."
            return
        if self._inhibiting:
            try:
                await inh.refresh()
            except BackendError as e:
                log.warning("inhibit refresh failed: %s", e)
            if now - self._inhibit_checked_at < self.INHIBIT_CHECK:
                return
            self._inhibit_checked_at = now
            try:
                held = await inh.is_held()
            except BackendError as e:
                log.debug("could not check the inhibit, assuming it holds: %s", e)
                held = True
            if held:
                return
            log.warning("the inhibit was lost; taking it again")
            self._inhibiting = False
            self._inhibit_retry_at = 0.0
        if now < self._inhibit_retry_at:
            return
        try:
            await inh.inhibit("Nudge is keeping the computer awake")
        except BackendError as e:
            log.warning("inhibit failed: %s", e)
            self._inhibit_error = f"Could not keep the computer awake: {e}"
            self._inhibit_retry_at = now + self.INHIBIT_RETRY
            return
        self._inhibiting = True
        self._inhibit_error = None
        self._inhibit_checked_at = now

    async def _release_inhibit(self) -> None:
        self._inhibit_error = None
        if not self._inhibiting or self.backends.inhibitor is None:
            self._inhibiting = False
            return
        try:
            await self.backends.inhibitor.uninhibit()
        except BackendError as e:
            log.warning("uninhibit failed: %s", e)
        self._inhibiting = False

    async def _run_pointer(self, now: float) -> None:
        ptr = self.backends.pointer
        assert ptr is not None  # _effective() only returns ACTIVE with a pointer

        if self._pointer_running and not ptr.started:
            # The desktop ended the session (e.g. "Stop" in its indicator).
            # Respect that instead of starting a new one.
            reason = ptr.closed_reason or "the session ended"
            await self._stop_pointer()
            self._fall_back(f"Stay active was stopped outside Nudge ({reason}). Keeping awake only.")
            return

        if not ptr.started:
            if self._start_task is None:
                self._message = WAITING_FOR_PERMISSION
                self._start_task = asyncio.create_task(self._start_pointer(), name="pointer-start")
            return

        if now < self._next_nudge:
            return

        s = self.settings
        if s.only_when_idle and self.backends.idle is not None:
            try:
                idle = await self.backends.idle.idle_seconds()
            except BackendError as e:
                log.warning("idle query failed, nudging anyway: %s", e)
                idle = None
            if idle is not None and idle < s.idle_threshold:
                # The user is active; check again when they could first count as idle.
                self._next_nudge = now + (s.idle_threshold - idle)
                return

        try:
            await ptr.nudge()
        except BackendError as e:
            await self._stop_pointer()
            self._fall_back(f"Stay active stopped: {e}. Keeping awake only.")
            return
        self._last_nudge = now
        self._nudges += 1
        self._next_nudge = now + s.nudge_interval

    async def _start_pointer(self) -> None:
        """Runs as a task, outside the lock: start() may wait on the user."""
        ptr = self.backends.pointer
        assert ptr is not None
        error: str | None = None
        try:
            try:
                await ptr.start()
            except PermissionDenied as e:
                error = f"Stay active was not allowed ({e}). Keeping awake only."
            except BackendError as e:
                error = f"Stay active is unavailable: {e}. Keeping awake only."
            async with self._lock:
                self._start_task = None
                if self._message == WAITING_FOR_PERMISSION:
                    self._message = None
                if error:
                    self._fall_back(error)
                elif self._closed or self._effective(self._clock()) != Mode.ACTIVE:
                    await ptr.stop()  # the user moved on while the dialog was open
                else:
                    self._pointer_running = True
                    self._next_nudge = self._clock() + self.settings.nudge_interval
                self._notify()
        except asyncio.CancelledError:
            if ptr.started:
                await ptr.stop()
            raise

    def _fall_back(self, message: str) -> None:
        """Drop from Stay active to Keep awake and tell the user why."""
        log.info(message)
        self._pointer_blocked = message
        self._pointer_running = False
        self._mode = Mode.AWAKE
        self._message = message
        if self.settings.last_mode != Mode.AWAKE.value:
            self.settings.last_mode = Mode.AWAKE.value
            self._save(self.settings)
        self._emit("fallback", message)

    async def _stop_pointer(self) -> None:
        task, self._start_task = self._start_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._message == WAITING_FOR_PERMISSION:
                self._message = None
        self._pointer_running = False
        ptr = self.backends.pointer
        if ptr is not None and ptr.started:
            try:
                await ptr.stop()
            except BackendError as e:
                log.warning("stopping pointer session failed: %s", e)
