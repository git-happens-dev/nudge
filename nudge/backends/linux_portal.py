"""Linux backends that use XDG desktop portals and other session D-Bus services.

All of these work on Wayland, need no root, and work inside Flatpak (the
GNOME-specific services need a talk-name permission, see the manifest).

Everything held here (inhibit requests, remote desktop sessions, cookies) is tied
to our D-Bus connection, so the session bus releases it if the process dies.
"""

from __future__ import annotations

import logging
import os
from typing import Callable

from dbus_next import Variant
from dbus_next.aio import MessageBus

from nudge import APP_ID, APP_NAME
from nudge.backends.base import (
    BackendError,
    IdleInhibitor,
    IdleMonitor,
    PermissionDenied,
    PointerMover,
    Probe,
)
from nudge.backends.dbus_util import (
    PORTAL_BUS,
    PORTAL_PATH,
    RESPONSE_CANCELLED,
    RESPONSE_SUCCESS,
    REQUEST_IFACE,
    SignalWatch,
    call,
    get_property,
    name_has_owner,
    new_token,
    portal_request,
)

log = logging.getLogger(__name__)

INHIBIT_SUSPEND = 4
INHIBIT_IDLE = 8


async def portal_version(bus: MessageBus, interface: str) -> int | None:
    """The portal interface's version, or None if the portal doesn't offer it."""
    try:
        return int(await get_property(bus, PORTAL_BUS, PORTAL_PATH, interface, "version"))
    except BackendError:
        return None


# --------------------------------------------------------------------- inhibit


class PortalInhibitor(IdleInhibitor):
    name = "XDG Inhibit portal"
    IFACE = "org.freedesktop.portal.Inhibit"

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self._handle: str | None = None

    async def probe(self) -> Probe:
        v = await portal_version(self.bus, self.IFACE)
        if v is None:
            return Probe(False, "xdg-desktop-portal has no Inhibit interface")
        return Probe(True, f"{self.IFACE} version {v}")

    async def inhibit(self, reason: str) -> None:
        if self._handle:
            return
        # Inhibit returns a Request handle and never sends Response on success;
        # the inhibition lasts until Close is called on that handle.
        opts = {"handle_token": Variant("s", new_token()), "reason": Variant("s", reason)}
        body = await call(self.bus, PORTAL_BUS, PORTAL_PATH, self.IFACE, "Inhibit", "sua{sv}",
                          ["", INHIBIT_IDLE | INHIBIT_SUSPEND, opts])
        self._handle = body[0]

    async def uninhibit(self) -> None:
        handle, self._handle = self._handle, None
        if handle and self.bus.connected:
            await call(self.bus, PORTAL_BUS, handle, REQUEST_IFACE, "Close")


class GnomeSessionInhibitor(IdleInhibitor):
    name = "GNOME SessionManager"
    BUS = "org.gnome.SessionManager"

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self._cookie: int | None = None

    async def probe(self) -> Probe:
        if await name_has_owner(self.bus, self.BUS):
            return Probe(True, "org.gnome.SessionManager is running")
        return Probe(False, "org.gnome.SessionManager not on the session bus")

    async def inhibit(self, reason: str) -> None:
        if self._cookie is not None:
            return
        body = await call(self.bus, self.BUS, "/org/gnome/SessionManager", self.BUS, "Inhibit", "susu",
                          [APP_ID, 0, reason, INHIBIT_IDLE | INHIBIT_SUSPEND])
        self._cookie = int(body[0])

    async def uninhibit(self) -> None:
        cookie, self._cookie = self._cookie, None
        if cookie is not None and self.bus.connected:
            await call(self.bus, self.BUS, "/org/gnome/SessionManager", self.BUS, "Uninhibit", "u", [cookie])


class ScreenSaverInhibitor(IdleInhibitor):
    """freedesktop ScreenSaver spec. Blocks blanking/locking; on KDE also suspend."""

    name = "freedesktop ScreenSaver"
    BUS = "org.freedesktop.ScreenSaver"
    PATH = "/org/freedesktop/ScreenSaver"

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self._cookie: int | None = None

    async def probe(self) -> Probe:
        if await name_has_owner(self.bus, self.BUS):
            return Probe(True, "org.freedesktop.ScreenSaver is running (may not block suspend)")
        return Probe(False, "org.freedesktop.ScreenSaver not on the session bus")

    async def inhibit(self, reason: str) -> None:
        if self._cookie is not None:
            return
        body = await call(self.bus, self.BUS, self.PATH, self.BUS, "Inhibit", "ss", [APP_NAME, reason])
        self._cookie = int(body[0])

    async def uninhibit(self) -> None:
        cookie, self._cookie = self._cookie, None
        if cookie is not None and self.bus.connected:
            await call(self.bus, self.BUS, self.PATH, self.BUS, "UnInhibit", "u", [cookie])


# ------------------------------------------------------------- remote desktop

DEVICE_POINTER = 2
PERSIST_UNTIL_REVOKED = 2


class PortalPointer(PointerMover):
    """Pointer motion through org.freedesktop.portal.RemoteDesktop.

    The first start() shows the desktop's "allow remote interaction" dialog. With
    portal version >= 2 we ask for a restore token so later sessions start
    without asking again.
    """

    name = "XDG RemoteDesktop portal"
    IFACE = "org.freedesktop.portal.RemoteDesktop"
    SESSION_IFACE = "org.freedesktop.portal.Session"

    def __init__(
        self,
        bus: MessageBus,
        restore_token: str | None = None,
        on_restore_token: Callable[[str | None], None] | None = None,
    ) -> None:
        self.bus = bus
        self.restore_token = restore_token
        self._on_restore_token = on_restore_token or (lambda t: None)
        self._session: str | None = None
        self._closed_watch: SignalWatch | None = None
        self._version: int | None = None
        #: Set when the desktop closed the session (e.g. user clicked "Stop").
        self.closed_reason: str | None = None

    @property
    def started(self) -> bool:
        return self._session is not None

    async def probe(self) -> Probe:
        self._version = await portal_version(self.bus, self.IFACE)
        if self._version is None:
            return Probe(False, "xdg-desktop-portal has no RemoteDesktop interface")
        try:
            types = int(await get_property(self.bus, PORTAL_BUS, PORTAL_PATH, self.IFACE, "AvailableDeviceTypes"))
        except BackendError as e:
            return Probe(False, f"could not read AvailableDeviceTypes: {e}")
        if not types & DEVICE_POINTER:
            return Probe(False, "the portal backend offers no pointer device")
        persist = "remembers permission" if self._version >= 2 else "asks every session (portal < v2)"
        token = "; permission previously granted" if self.restore_token else ""
        return Probe(True, f"{self.IFACE} version {self._version}, {persist}{token}")

    async def start(self) -> None:
        if self._session:
            return
        if self._version is None:
            self._version = await portal_version(self.bus, self.IFACE) or 1

        code, res = await portal_request(
            self.bus, self.IFACE, "CreateSession", "", [],
            {"session_handle_token": Variant("s", new_token())},
        )
        self._check(code, "CreateSession")
        session = str(res["session_handle"])

        try:
            opts = {"types": Variant("u", DEVICE_POINTER)}
            if self._version >= 2:
                opts["persist_mode"] = Variant("u", PERSIST_UNTIL_REVOKED)
                if self.restore_token:
                    opts["restore_token"] = Variant("s", self.restore_token)
            code, _ = await portal_request(self.bus, self.IFACE, "SelectDevices", "o", [session], opts)
            self._check(code, "SelectDevices")

            code, res = await portal_request(self.bus, self.IFACE, "Start", "os", [session, ""])
            self._check(code, "Start")
            if not int(res.get("devices", 0)) & DEVICE_POINTER:
                raise PermissionDenied("pointer control was not granted")
        except BaseException:
            await self._close_session(session)
            raise

        token = res.get("restore_token")
        if token != self.restore_token and token:
            self.restore_token = token
            self._on_restore_token(token)

        self._session = session
        self.closed_reason = None
        self._closed_watch = await SignalWatch(
            self.bus, session, self.SESSION_IFACE, "Closed", self._on_closed
        ).open()

    def _check(self, code: int, step: str) -> None:
        if code == RESPONSE_SUCCESS:
            return
        if code == RESPONSE_CANCELLED:
            # A remembered permission that was revoked shows up here too.
            raise PermissionDenied("the request was declined")
        raise BackendError(f"RemoteDesktop {step} failed (response {code})")

    def _on_closed(self, _body: list) -> None:
        log.info("RemoteDesktop session closed by the desktop")
        self.closed_reason = "the desktop ended the remote control session"
        self._session = None

    async def move(self, dx: float, dy: float) -> None:
        if not self._session:
            raise BackendError(self.closed_reason or "no RemoteDesktop session")
        await call(self.bus, PORTAL_BUS, PORTAL_PATH, self.IFACE, "NotifyPointerMotion", "oa{sv}dd",
                   [self._session, {}, float(dx), float(dy)])

    async def stop(self) -> None:
        session, self._session = self._session, None
        if self._closed_watch:
            await self._closed_watch.close()
            self._closed_watch = None
        if session:
            await self._close_session(session)

    async def _close_session(self, session: str) -> None:
        if self.bus.connected:
            try:
                await call(self.bus, PORTAL_BUS, session, self.SESSION_IFACE, "Close")
            except BackendError as e:
                log.debug("closing session %s: %s", session, e)


# ------------------------------------------------------------- idle monitors


class MutterIdleMonitor(IdleMonitor):
    name = "GNOME Mutter IdleMonitor"
    BUS = "org.gnome.Mutter.IdleMonitor"
    PATH = "/org/gnome/Mutter/IdleMonitor/Core"

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus

    async def probe(self) -> Probe:
        try:
            await self.idle_seconds()
        except BackendError as e:
            hint = " (Flatpak needs --talk-name=org.gnome.Mutter.IdleMonitor)" if in_flatpak() else ""
            return Probe(False, f"not reachable: {e}{hint}")
        return Probe(True, "org.gnome.Mutter.IdleMonitor.GetIdletime works")

    async def idle_seconds(self) -> float:
        body = await call(self.bus, self.BUS, self.PATH, self.BUS, "GetIdletime")
        return int(body[0]) / 1000.0


class ScreenSaverIdleMonitor(IdleMonitor):
    """org.freedesktop.ScreenSaver.GetSessionIdleTime (KDE and some others).

    The spec says seconds, but KDE's implementation returns KIdleTime's value,
    which is milliseconds; we scale accordingly.
    """

    name = "freedesktop ScreenSaver idle time"
    BUS = "org.freedesktop.ScreenSaver"
    PATH = "/org/freedesktop/ScreenSaver"

    def __init__(self, bus: MessageBus, desktop: str = "") -> None:
        self.bus = bus
        self.scale = 1000.0 if "KDE" in desktop.upper() else 1.0

    async def probe(self) -> Probe:
        try:
            await self.idle_seconds()
        except BackendError as e:
            return Probe(False, f"GetSessionIdleTime unavailable: {e}")
        return Probe(True, "GetSessionIdleTime works")

    async def idle_seconds(self) -> float:
        body = await call(self.bus, self.BUS, self.PATH, self.BUS, "GetSessionIdleTime")
        return int(body[0]) / self.scale


def in_flatpak() -> bool:
    return os.path.exists("/.flatpak-info")
