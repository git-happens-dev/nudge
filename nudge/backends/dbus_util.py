"""Small helpers on top of dbus-next's low-level Message API.

We deliberately avoid dbus-next's introspection-based proxies: its XML parser
rejects property names used by current xdg-desktop-portal (e.g.
"power-saver-enabled"), which breaks proxy creation for the portal object.
"""

from __future__ import annotations

import asyncio
import secrets
from typing import Any, Callable

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from nudge.backends.base import BackendError

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REQUEST_IFACE = "org.freedesktop.portal.Request"

# Portal Response codes
RESPONSE_SUCCESS, RESPONSE_CANCELLED, RESPONSE_OTHER = 0, 1, 2

#: Seconds to wait for an ordinary (non-interactive) D-Bus reply.
CALL_TIMEOUT = 10.0


class DBusCallError(BackendError):
    def __init__(self, name: str, text: str) -> None:
        super().__init__(f"{text} ({name})" if text else name)
        self.name = name


async def call(
    bus: MessageBus,
    destination: str,
    path: str,
    interface: str,
    member: str,
    signature: str = "",
    body: list | None = None,
    timeout: float = CALL_TIMEOUT,
) -> list:
    """Call a method; raise BackendError on a D-Bus error, timeout or broken bus."""
    msg = Message(destination=destination, path=path, interface=interface, member=member,
                  signature=signature, body=body or [])
    try:
        reply = await asyncio.wait_for(bus.call(msg), timeout)
    except TimeoutError:
        raise BackendError(f"{destination} did not answer {member} within {timeout:g} s") from None
    except BackendError:
        raise
    except Exception as e:  # noqa: BLE001 - dbus-next raises plain exceptions on a dead bus
        raise BackendError(f"D-Bus call {member} failed: {e}") from e
    if reply is None:
        raise BackendError(f"no reply to {member}")
    if reply.message_type == MessageType.ERROR:
        text = reply.body[0] if reply.body and isinstance(reply.body[0], str) else ""
        raise DBusCallError(reply.error_name or "unknown error", text)
    return reply.body


async def connect(bus_type=None, timeout: float = CALL_TIMEOUT, **kwargs) -> MessageBus:
    """Connect to the session bus (or bus_type), raising BackendError on failure."""
    from dbus_next import BusType

    try:
        bus = MessageBus(bus_type=bus_type or BusType.SESSION, **kwargs)
        return await asyncio.wait_for(bus.connect(), timeout)
    except TimeoutError:
        raise BackendError("timed out connecting to D-Bus") from None
    except Exception as e:  # noqa: BLE001
        raise BackendError(f"cannot connect to D-Bus: {e}") from e


async def name_owner(bus: MessageBus, name: str) -> str | None:
    """Unique name owning `name`, or None if nobody does."""
    try:
        body = await call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "GetNameOwner", "s", [name])
    except DBusCallError as e:
        if e.name == "org.freedesktop.DBus.Error.NameHasNoOwner":
            return None
        raise
    return str(body[0])


async def get_property(bus: MessageBus, destination: str, path: str, interface: str, name: str) -> Any:
    body = await call(bus, destination, path, "org.freedesktop.DBus.Properties", "Get", "ss", [interface, name])
    return unwrap(body[0])


async def name_has_owner(bus: MessageBus, name: str) -> bool:
    body = await call(
        bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "s", [name]
    )
    return bool(body[0])


def unwrap(value: Any) -> Any:
    if isinstance(value, Variant):
        return unwrap(value.value)
    if isinstance(value, dict):
        return {k: unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [unwrap(v) for v in value]
    return value


def new_token() -> str:
    return "nudge_" + secrets.token_hex(6)


class SignalWatch:
    """Subscribe to one signal on one object path until close() is called."""

    def __init__(self, bus: MessageBus, path: str, interface: str, member: str, callback: Callable[[list], None]):
        self.bus, self.path, self.interface, self.member = bus, path, interface, member
        self._callback = callback
        self._rule = f"type='signal',interface='{interface}',member='{member}',path='{path}'"
        self._installed = False

    def _handler(self, msg: Message) -> None:
        if (
            msg.message_type == MessageType.SIGNAL
            and msg.path == self.path
            and msg.interface == self.interface
            and msg.member == self.member
        ):
            self._callback(msg.body)

    async def open(self) -> "SignalWatch":
        self.bus.add_message_handler(self._handler)
        await call(bus=self.bus, destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                   interface="org.freedesktop.DBus", member="AddMatch", signature="s", body=[self._rule])
        self._installed = True
        return self

    async def close(self) -> None:
        if not self._installed:
            return
        self._installed = False
        self.bus.remove_message_handler(self._handler)
        if self.bus.connected:
            try:
                await call(self.bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                           "RemoveMatch", "s", [self._rule])
            except BackendError:
                pass


async def portal_request(
    bus: MessageBus,
    interface: str,
    member: str,
    signature: str,
    args: list,
    options: dict[str, Variant] | None = None,
    timeout: float | None = 60.0,
) -> tuple[int, dict]:
    """Call a portal method that answers through a Request object.

    signature/args describe the arguments *before* the trailing a{sv} options,
    which this function appends (with a handle_token). Returns (response, results).
    timeout bounds the wait for the Response; pass None for steps that wait on
    the user (cancel the calling task to give up on those).
    """
    token = new_token()
    sender = bus.unique_name.lstrip(":").replace(".", "_")
    request_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    loop = asyncio.get_running_loop()
    future: asyncio.Future[tuple[int, dict]] = loop.create_future()

    def on_response(body: list) -> None:
        if not future.done():
            future.set_result((int(body[0]), unwrap(body[1])))

    # Subscribe before calling, so a fast Response can't be missed.
    watch = await SignalWatch(bus, request_path, REQUEST_IFACE, "Response", on_response).open()
    try:
        opts = dict(options or {})
        opts["handle_token"] = Variant("s", token)
        handle = (await call(bus, PORTAL_BUS, PORTAL_PATH, interface, member,
                             signature + "a{sv}", [*args, opts]))[0]
        if handle != request_path:  # very old portals ignore handle_token
            await watch.close()
            watch = await SignalWatch(bus, handle, REQUEST_IFACE, "Response", on_response).open()
        return await asyncio.wait_for(future, timeout)
    except TimeoutError:
        raise BackendError(f"{member}: the portal did not answer in time") from None
    finally:
        await watch.close()
