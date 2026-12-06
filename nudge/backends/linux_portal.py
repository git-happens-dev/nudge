"""Linux backends that use XDG desktop portals and other D-Bus services.

All of these work on Wayland, need no root, and (except logind, which is on the
system bus) work inside Flatpak; the GNOME-specific services need a talk-name
permission, see the manifest.

Everything held here (inhibit requests, remote desktop sessions, cookies, the
logind fd) is tied to our connection or process, so it is released if Nudge dies.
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
    REQUEST_IFACE,
    RESPONSE_CANCELLED,
    RESPONSE_SUCCESS,
    SignalWatch,
    call,
    connect,
    get_property,
    name_has_owner,
    name_owner,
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


async def register_app_id(bus: MessageBus) -> str:
    """Tell xdg-desktop-portal our app ID (host apps only; Flatpak does it for us).

    Must come before any other portal call on this connection. Lets the desktop
    name Nudge in its dialogs and remember per-app permissions and shortcuts.
    Returns a line for Diagnostics.
    """
    try:
        await call(bus, PORTAL_BUS, PORTAL_PATH, "org.freedesktop.host.portal.Registry", "Register",
                   "sa{sv}", [APP_ID, {}])
    except BackendError as e:
        log.debug("portal app ID registration failed: %s", e)
        return "Portal app ID: not registered (older xdg-desktop-portal)"
    return f"Portal app ID: {APP_ID}"


# --------------------------------------------------------------------- inhibit


class _ServiceInhibitor(IdleInhibitor):
    """An inhibit held by a D-Bus service; lost if that service restarts."""

    #: Well-known name of the service holding the inhibit.
    service: str = ""

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self._owner: str | None = None  # unique name of the service when we inhibited

    async def _remember_owner(self) -> None:
        try:
            self._owner = await name_owner(self.bus, self.service)
        except BackendError:
            self._owner = None

    def _forget(self) -> None:
        """Drop the inhibit without releasing it (it is already gone)."""
        self._owner = None

    @property
    def _active(self) -> bool:
        raise NotImplementedError

    async def is_held(self) -> bool:
        if not self._active:
            return False
        if not self.bus.connected:
            self._forget()
            return False
        owner = await name_owner(self.bus, self.service)  # BackendError -> "unknown", caller keeps it
        if self._owner is not None and owner != self._owner:
            log.warning("%s restarted; the inhibit it held is gone", self.service)
            self._forget()
            return False
        return True


class PortalInhibitor(_ServiceInhibitor):
    name = "XDG Inhibit portal"
    IFACE = "org.freedesktop.portal.Inhibit"
    service = PORTAL_BUS

    def __init__(self, bus: MessageBus) -> None:
        super().__init__(bus)
        self._handle: str | None = None

    @property
    def _active(self) -> bool:
        return self._handle is not None

    def _forget(self) -> None:
        super()._forget()
        self._handle = None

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
        await self._remember_owner()

    async def uninhibit(self) -> None:
        handle = self._handle
        self._forget()
        if handle and self.bus.connected:
            await call(self.bus, PORTAL_BUS, handle, REQUEST_IFACE, "Close")


class _CookieInhibitor(_ServiceInhibitor):
    def __init__(self, bus: MessageBus) -> None:
        super().__init__(bus)
        self._cookie: int | None = None

    @property
    def _active(self) -> bool:
        return self._cookie is not None

    def _forget(self) -> None:
        super()._forget()
        self._cookie = None


class GnomeSessionInhibitor(_CookieInhibitor):
    name = "GNOME SessionManager"
    service = "org.gnome.SessionManager"

    async def probe(self) -> Probe:
        if await name_has_owner(self.bus, self.service):
            return Probe(True, "org.gnome.SessionManager is running")
        return Probe(False, "org.gnome.SessionManager not on the session bus")

    async def inhibit(self, reason: str) -> None:
        if self._cookie is not None:
            return
        body = await call(self.bus, self.service, "/org/gnome/SessionManager", self.service, "Inhibit", "susu",
                          [APP_ID, 0, reason, INHIBIT_IDLE | INHIBIT_SUSPEND])
        self._cookie = int(body[0])
        await self._remember_owner()

    async def uninhibit(self) -> None:
        cookie = self._cookie
        self._forget()
        if cookie is not None and self.bus.connected:
            await call(self.bus, self.service, "/org/gnome/SessionManager", self.service, "Uninhibit", "u", [cookie])


class ScreenSaverInhibitor(_CookieInhibitor):
    """freedesktop ScreenSaver spec. Blocks blanking/locking; on KDE also suspend."""

    name = "freedesktop ScreenSaver"
    service = "org.freedesktop.ScreenSaver"
    PATH = "/org/freedesktop/ScreenSaver"

    async def probe(self) -> Probe:
        if await name_has_owner(self.bus, self.service):
            return Probe(True, "org.freedesktop.ScreenSaver is running (may not block suspend)")
        return Probe(False, "org.freedesktop.ScreenSaver not on the session bus")

    async def inhibit(self, reason: str) -> None:
        if self._cookie is not None:
            return
        body = await call(self.bus, self.service, self.PATH, self.service, "Inhibit", "ss", [APP_NAME, reason])
        self._cookie = int(body[0])
        await self._remember_owner()

    async def uninhibit(self) -> None:
        cookie = self._cookie
        self._forget()
        if cookie is not None and self.bus.connected:
            await call(self.bus, self.service, self.PATH, self.service, "UnInhibit", "u", [cookie])


class LogindInhibitor(IdleInhibitor):
    """systemd-logind "idle:sleep" block inhibitor (system bus, no root needed).

    Stops logind's idle action and automatic suspend, for desktops without the
    services above (sway, i3, ...). It does not stop the screen from blanking;
    LinuxX11Inhibitor adds that on X11. The inhibit lives as long as the file
    descriptor logind hands back stays open.
    """

    name = "systemd-logind"

    def __init__(self) -> None:
        self._fd: int | None = None

    async def probe(self) -> Probe:
        from dbus_next import BusType  # noqa: PLC0415

        try:
            bus = await connect(BusType.SYSTEM, timeout=3)
        except BackendError as e:
            hint = " (not reachable from inside Flatpak)" if in_flatpak() else ""
            return Probe(False, f"{e}{hint}")
        try:
            if not await name_has_owner(bus, "org.freedesktop.login1"):
                return Probe(False, "systemd-logind is not running")
        finally:
            bus.disconnect()
        return Probe(True, "logind idle:sleep inhibitor (does not stop screen blanking)")

    async def inhibit(self, reason: str) -> None:
        if self._fd is not None:
            return
        from dbus_next import BusType, Message, MessageType  # noqa: PLC0415

        bus = await connect(BusType.SYSTEM, negotiate_unix_fd=True)
        try:
            msg = Message(destination="org.freedesktop.login1", path="/org/freedesktop/login1",
                          interface="org.freedesktop.login1.Manager", member="Inhibit", signature="ssss",
                          body=["idle:sleep", APP_NAME, reason, "block"])
            try:
                reply = await bus.call(msg)
            except Exception as e:  # noqa: BLE001
                raise BackendError(f"logind Inhibit failed: {e}") from e
            if reply.message_type == MessageType.ERROR:
                raise BackendError(f"logind refused: {reply.body[0] if reply.body else reply.error_name}")
            # The 'h' return value is an index into the message's file descriptors.
            self._fd = reply.unix_fds[reply.body[0]]
        finally:
            bus.disconnect()

    async def uninhibit(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)


# ------------------------------------------------------------- remote desktop

DEVICE_POINTER = 2
PERSIST_UNTIL_REVOKED = 2


class PortalPointer(PointerMover):
    """Pointer motion through org.freedesktop.portal.RemoteDesktop.

    The first start() shows the desktop's "allow remote interaction" dialog. With
    portal version >= 2 we ask for a restore token so later sessions start
    without asking again. start() may wait on the user for a long time; the
    controller runs it as a task and cancels it if the user turns Nudge off.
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
        self.closed_reason = None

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
        await self._drop_watch()  # left over from a session the desktop closed
        if self._version is None:
            self._version = await portal_version(self.bus, self.IFACE) or 1

        code, res = await portal_request(
            self.bus, self.IFACE, "CreateSession", "", [],
            {"session_handle_token": Variant("s", new_token())},
        )
        self._check(code, "CreateSession")
        session = str(res["session_handle"])

        used_token = None
        try:
            opts = {"types": Variant("u", DEVICE_POINTER)}
            if self._version >= 2:
                opts["persist_mode"] = Variant("u", PERSIST_UNTIL_REVOKED)
                if self.restore_token:
                    used_token = self.restore_token
                    opts["restore_token"] = Variant("s", used_token)
            code, _ = await portal_request(self.bus, self.IFACE, "SelectDevices", "o", [session], opts)
            self._check(code, "SelectDevices")

            # Start shows the permission dialog: wait as long as the user takes.
            code, res = await portal_request(self.bus, self.IFACE, "Start", "os", [session, ""], timeout=None)
            self._check(code, "Start")
            if not int(res.get("devices", 0)) & DEVICE_POINTER:
                raise PermissionDenied("pointer control was not granted")
        except PermissionDenied:
            if used_token:  # the remembered permission was revoked or rejected
                self.restore_token = None
                self._on_restore_token(None)
            await self._close_session(session)
            raise
        except BaseException:
            await self._close_session(session)
            raise

        token = res.get("restore_token")
        if token and token != self.restore_token:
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
            raise PermissionDenied("the request was declined")
        raise BackendError(f"RemoteDesktop {step} failed (response {code})")

    def _on_closed(self, _body: list) -> None:
        log.info("RemoteDesktop session closed by the desktop")
        self.closed_reason = "the desktop ended the remote control session"
        self._session = None  # the controller notices, falls back and calls stop()

    async def move(self, dx: float, dy: float) -> None:
        if not self._session:
            raise BackendError(self.closed_reason or "no RemoteDesktop session")
        await call(self.bus, PORTAL_BUS, PORTAL_PATH, self.IFACE, "NotifyPointerMotion", "oa{sv}dd",
                   [self._session, {}, float(dx), float(dy)])

    async def stop(self) -> None:
        session, self._session = self._session, None
        await self._drop_watch()
        if session:
            await self._close_session(session)

    async def _drop_watch(self) -> None:
        watch, self._closed_watch = self._closed_watch, None
        if watch:
            await watch.close()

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
    which is milliseconds; we scale accordingly. On KDE Wayland that value is
    reported to stay at 0 (KIdleTime can't read it there), which would stop
    "only when idle" from ever nudging, so we don't use it there. Neither
    behaviour has been checked on a current Plasma yet.
    """

    name = "freedesktop ScreenSaver idle time"
    BUS = "org.freedesktop.ScreenSaver"
    PATH = "/org/freedesktop/ScreenSaver"

    def __init__(self, bus: MessageBus, desktop: str = "", wayland: bool = False) -> None:
        self.bus = bus
        self.kde = "KDE" in desktop.upper()
        self.wayland = wayland
        self.scale = 1000.0 if self.kde else 1.0

    async def probe(self) -> Probe:
        if self.kde and self.wayland:
            return Probe(False, "KDE on Wayland doesn't report idle time to apps")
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
