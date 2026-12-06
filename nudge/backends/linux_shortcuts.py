"""A global keyboard shortcut through org.freedesktop.portal.GlobalShortcuts.

The desktop owns the shortcut: Nudge only suggests a key combination, and the
user confirms or changes it in the desktop's dialog (GNOME 48+, KDE Plasma 6).
The binding is remembered per app, so the dialog appears once.
"""

from __future__ import annotations

import logging
from typing import Callable

from dbus_next import Variant
from dbus_next.aio import MessageBus

from nudge.backends.base import BackendError, HotkeyBackend, PermissionDenied, Probe
from nudge.backends.dbus_util import (
    PORTAL_BUS,
    PORTAL_PATH,
    RESPONSE_CANCELLED,
    RESPONSE_SUCCESS,
    SignalWatch,
    call,
    new_token,
    portal_request,
    unwrap,
)
from nudge.core.hotkeys import parse_hotkey, to_portal_trigger

log = logging.getLogger(__name__)

SHORTCUT_ID = "toggle"
SHORTCUT_DESCRIPTION = "Turn Nudge on or off"


class PortalHotkey(HotkeyBackend):
    name = "XDG GlobalShortcuts portal"
    desktop_owned = True
    IFACE = "org.freedesktop.portal.GlobalShortcuts"
    SESSION_IFACE = "org.freedesktop.portal.Session"

    def __init__(self, bus: MessageBus) -> None:
        self.bus = bus
        self._version: int | None = None
        self._session: str | None = None
        self._watch: SignalWatch | None = None
        self._changed_watch: SignalWatch | None = None
        self._on_activate: Callable[[], None] | None = None

    async def probe(self) -> Probe:
        from nudge.backends.linux_portal import portal_version  # noqa: PLC0415

        self._version = await portal_version(self.bus, self.IFACE)
        if self._version is None:
            return Probe(False, "xdg-desktop-portal has no GlobalShortcuts interface (needs GNOME 48+ or Plasma 6)")
        return Probe(True, f"{self.IFACE} version {self._version}")

    @property
    def can_configure(self) -> bool:
        return (self._version or 0) >= 2

    async def bind(self, trigger: str, on_activate: Callable[[], None]) -> str:
        await self.unbind()
        preferred = to_portal_trigger(parse_hotkey(trigger))
        self._on_activate = on_activate

        code, res = await portal_request(
            self.bus, self.IFACE, "CreateSession", "", [],
            {"session_handle_token": Variant("s", new_token())},
        )
        if code != RESPONSE_SUCCESS:
            raise BackendError(f"GlobalShortcuts CreateSession failed (response {code})")
        session = str(res["session_handle"])
        # Listen before binding, so the first press can't be missed.
        self._watch = await SignalWatch(self.bus, PORTAL_PATH, self.IFACE, "Activated", self._on_signal).open()
        self._changed_watch = await SignalWatch(self.bus, PORTAL_PATH, self.IFACE, "ShortcutsChanged",
                                                self._on_changed).open()
        self._session = session
        try:
            shortcuts = [[SHORTCUT_ID, {"description": Variant("s", SHORTCUT_DESCRIPTION),
                                        "preferred_trigger": Variant("s", preferred)}]]
            # The desktop may show a dialog: wait as long as the user takes.
            code, res = await portal_request(self.bus, self.IFACE, "BindShortcuts", "oa(sa{sv})s",
                                             [session, shortcuts, ""], timeout=None)
            if code == RESPONSE_CANCELLED:
                raise PermissionDenied("the shortcut was declined")
            if code != RESPONSE_SUCCESS:
                raise BackendError(f"GlobalShortcuts BindShortcuts failed (response {code})")
        except BaseException:
            await self.unbind()
            raise
        return _describe(res.get("shortcuts", []))

    def _on_signal(self, body: list) -> None:
        # Activated(o session_handle, s shortcut_id, t timestamp, a{sv} options)
        if len(body) >= 2 and body[0] == self._session and body[1] == SHORTCUT_ID and self._on_activate:
            log.info("shortcut pressed")
            self._on_activate()

    def _on_changed(self, body: list) -> None:
        # ShortcutsChanged(o session_handle, a(sa{sv}) shortcuts)
        if len(body) >= 2 and body[0] == self._session and self.on_description:
            self.on_description(_describe(unwrap(body[1])))

    async def configure(self) -> None:
        if self._session is None:
            raise BackendError("the shortcut is not set up")
        if not self.can_configure:
            raise BackendError("this desktop can't open its shortcut settings from Nudge; "
                               "change it in the system keyboard settings")
        await call(self.bus, PORTAL_BUS, PORTAL_PATH, self.IFACE, "ConfigureShortcuts", "osa{sv}",
                   [self._session, "", {}])

    async def unbind(self) -> None:
        session, self._session = self._session, None
        watches, self._watch, self._changed_watch = (self._watch, self._changed_watch), None, None
        for watch in watches:
            if watch is not None:
                await watch.close()
        if session and self.bus.connected:
            try:
                await call(self.bus, PORTAL_BUS, session, self.SESSION_IFACE, "Close")
            except BackendError as e:
                log.debug("closing the shortcuts session failed: %s", e)


def _describe(shortcuts: list) -> str:
    """The trigger the desktop actually assigned, e.g. "Ctrl+Alt+N", or ""."""
    for item in shortcuts:
        try:
            sid, props = item[0], item[1]
        except (IndexError, TypeError, KeyError):
            continue
        if sid == SHORTCUT_ID:
            return str(props.get("trigger_description", ""))
    return ""
