"""Pick the best backend for each role at runtime and record why."""

from __future__ import annotations

import logging
import os
import sys
from typing import Callable, Sequence

from nudge.backends.base import Backend, Backends, Candidate, Probe, RoleReport

log = logging.getLogger(__name__)

ROLE_AWAKE = "Keep awake"
ROLE_ACTIVE = "Stay active"
ROLE_IDLE = "Idle detection"
ROLE_POWER = "Battery"
ROLE_HOTKEY = "Keyboard shortcut"


async def choose(role: str, candidates: Sequence[Backend | tuple[str, str]]) -> tuple[Backend | None, RoleReport]:
    """Probe candidates in order and keep the first that works.

    A (name, reason) tuple is a candidate that was ruled out before probing.
    """
    report = RoleReport(role, None, [])
    chosen: Backend | None = None
    for cand in candidates:
        if isinstance(cand, tuple):
            report.candidates.append(Candidate(cand[0], False, cand[1]))
            continue
        if chosen is not None:
            report.candidates.append(Candidate(cand.name, False, "not checked (a better option was found)"))
            continue
        try:
            probe = await cand.probe()
        except Exception as e:  # noqa: BLE001 - a broken probe just rules it out
            probe = Probe(False, f"probe failed: {e}")
        report.candidates.append(Candidate(cand.name, probe.available, probe.detail))
        if probe.available:
            chosen = cand
            report.chosen = cand.name
    log.info("%s: %s", role, report.chosen or "none")
    return chosen, report


async def detect(
    restore_token: str | None = None,
    on_restore_token: Callable[[str | None], None] | None = None,
) -> Backends:
    if sys.platform == "win32":
        return await _detect_windows()
    if sys.platform.startswith("linux"):
        return await _detect_linux(restore_token, on_restore_token)
    return Backends(report=[], notes=[f"Unsupported platform: {sys.platform}"])


async def _detect_windows() -> Backends:
    from nudge.backends import windows as w  # noqa: PLC0415

    inh, r1 = await choose(ROLE_AWAKE, [w.WindowsInhibitor()])
    ptr, r2 = await choose(ROLE_ACTIVE, [w.WindowsPointer()])
    idle, r3 = await choose(ROLE_IDLE, [w.WindowsIdleMonitor()])
    power, r4 = await choose(ROLE_POWER, [w.WindowsPower()])
    hotkey, r5 = await choose(ROLE_HOTKEY, [w.WindowsHotkey()])
    return Backends(inh, ptr, idle, [r1, r2, r3, r4, r5], [f"Windows {sys.getwindowsversion().build}"],
                    power=power, hotkey=hotkey)


def session_info(env=os.environ) -> tuple[str, bool, bool, str]:
    """(session type, has X11 display, is Wayland, desktop name)."""
    session = env.get("XDG_SESSION_TYPE", "").lower()
    wayland = session == "wayland" or bool(env.get("WAYLAND_DISPLAY"))
    has_x = bool(env.get("DISPLAY"))
    desktop = env.get("XDG_CURRENT_DESKTOP", "")
    return session or ("wayland" if wayland else "x11" if has_x else "unknown"), has_x, wayland, desktop


async def _detect_linux(restore_token, on_restore_token) -> Backends:
    from nudge.backends import linux_portal as lp  # noqa: PLC0415
    from nudge.backends import linux_power  # noqa: PLC0415
    from nudge.backends import linux_shortcuts  # noqa: PLC0415
    from nudge.backends import linux_x11 as lx  # noqa: PLC0415

    session, has_x, wayland, desktop = session_info()
    notes = [f"Session: {session}", f"Desktop: {desktop or 'unknown'}"]
    notes.append("Running inside Flatpak" if lp.in_flatpak() else "Not sandboxed")

    from nudge.backends.base import BackendError  # noqa: PLC0415
    from nudge.backends.dbus_util import connect  # noqa: PLC0415

    try:
        bus = await connect()
    except BackendError as e:
        log.error("No session D-Bus: %s", e)
        bus = None
        notes.append(f"Session D-Bus unavailable: {e}")
    if bus is not None and not lp.in_flatpak():
        notes.append(await lp.register_app_id(bus))

    x11_session = has_x and not wayland
    inhibitors: list = []
    pointers: list = []
    idles: list = []
    if bus is not None:
        inhibitors += [lp.PortalInhibitor(bus), lp.GnomeSessionInhibitor(bus), lp.ScreenSaverInhibitor(bus)]
        idles += [lp.MutterIdleMonitor(bus), lp.ScreenSaverIdleMonitor(bus, desktop, wayland)]

    if x11_session:
        # X11 needs no permission for XTest, so prefer it over the portal's dialog.
        pointers.append(lx.XTestPointer())
        inhibitors.append(lx.X11Inhibitor(lp.LogindInhibitor()))
        idles.append(lx.XScreenSaverIdleMonitor())
    if bus is not None:
        pointers.append(lp.PortalPointer(bus, restore_token, on_restore_token))
    if wayland:
        pointers.append((lx.XTestPointer.name, "skipped: Wayland session (XTest would only reach XWayland apps)"))
        idles.append((lx.XScreenSaverIdleMonitor.name, "skipped: Wayland session"))
    elif not has_x:
        pointers.append(("X11", "no X11 display ($DISPLAY not set)"))
    inhibitors.append(lp.LogindInhibitor())  # blocks suspend at least (sway, ...)

    inh, r1 = await choose(ROLE_AWAKE, inhibitors)
    ptr, r2 = await choose(ROLE_ACTIVE, pointers)
    idle, r3 = await choose(ROLE_IDLE, idles)
    power, r4 = await choose(ROLE_POWER, [linux_power.UPowerMonitor()])
    hotkeys = [linux_shortcuts.PortalHotkey(bus)] if bus is not None else [("GlobalShortcuts", "no session D-Bus")]
    hotkey, r5 = await choose(ROLE_HOTKEY, hotkeys)
    return Backends(inh, ptr, idle, [r1, r2, r3, r4, r5], notes, power=power, hotkey=hotkey)
