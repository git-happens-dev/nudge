"""Single-instance control channel between `nudge <command>` and the running app.

Linux: the app owns the D-Bus name APP_ID on the session bus and exports a small
interface. Windows: a per-user named pipe carrying JSON messages.

Both sides speak the same commands (dicts):
  {"cmd": "set_mode", "mode": "off|awake|active", "seconds": 0}
  {"cmd": "toggle"}  {"cmd": "status"}  {"cmd": "show"}
and get back {"ok": true, "status": {...}} or {"ok": false, "error": "..."}.
"""

# No `from __future__ import annotations` here: dbus-next reads the D-Bus
# signatures from the method annotations at runtime.

import asyncio
import getpass
import json
import logging
import sys
import threading
from typing import Awaitable, Callable

from nudge import APP_ID

log = logging.getLogger(__name__)

OBJECT_PATH = "/" + APP_ID.replace(".", "/")
INTERFACE = APP_ID
PIPE_NAME = r"\\.\pipe\Nudge-" + "".join(c for c in getpass.getuser() if c.isalnum())

Handler = Callable[[dict], Awaitable[dict]]


class NotRunning(Exception):
    pass


class AlreadyRunning(Exception):
    pass


# ============================================================== Linux D-Bus


def _dbus_interface(handler: Handler):
    from dbus_next.service import ServiceInterface, method

    class NudgeInterface(ServiceInterface):
        def __init__(self):
            super().__init__(INTERFACE)

        @method()
        async def Command(self, request: "s") -> "s":  # noqa: F821, N802
            """Generic entry point: JSON command in, JSON reply out."""
            try:
                cmd = json.loads(request)
            except ValueError as e:
                return json.dumps({"ok": False, "error": f"bad JSON: {e}"})
            return json.dumps(await handler(cmd))

        @method()
        async def SetMode(self, mode: "s", seconds: "d") -> "s":  # noqa: F821, N802
            return json.dumps(await handler({"cmd": "set_mode", "mode": mode, "seconds": seconds}))

        @method()
        async def Toggle(self) -> "s":  # noqa: F821, N802
            return json.dumps(await handler({"cmd": "toggle"}))

        @method()
        async def Status(self) -> "s":  # noqa: F821, N802
            return json.dumps(await handler({"cmd": "status"}))

    return NudgeInterface()


class DBusServer:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.bus = None

    async def start(self) -> None:
        """Claim the name. Raises AlreadyRunning if another instance has it."""
        from dbus_next import NameFlag, RequestNameReply
        from dbus_next.aio import MessageBus

        self.bus = await MessageBus().connect()
        reply = await self.bus.request_name(APP_ID, NameFlag.DO_NOT_QUEUE)
        if reply not in (RequestNameReply.PRIMARY_OWNER, RequestNameReply.ALREADY_OWNER):
            self.bus.disconnect()
            self.bus = None
            raise AlreadyRunning(APP_ID)
        self.bus.export(OBJECT_PATH, _dbus_interface(self.handler))

    async def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
            self.bus = None


async def _dbus_send(cmd: dict, timeout: float) -> dict:
    from dbus_next import Message, MessageType
    from dbus_next.aio import MessageBus

    try:
        bus = await MessageBus().connect()
    except Exception as e:  # noqa: BLE001
        raise NotRunning(f"no session D-Bus: {e}") from e
    try:
        msg = Message(destination=APP_ID, path=OBJECT_PATH, interface=INTERFACE,
                      member="Command", signature="s", body=[json.dumps(cmd)])
        reply = await asyncio.wait_for(bus.call(msg), timeout)
        if reply.message_type == MessageType.ERROR:
            if reply.error_name in ("org.freedesktop.DBus.Error.ServiceUnknown",
                                    "org.freedesktop.DBus.Error.NameHasNoOwner"):
                raise NotRunning("Nudge is not running")
            raise RuntimeError(f"{reply.error_name}: {reply.body}")
        return json.loads(reply.body[0])
    finally:
        bus.disconnect()


# ======================================================== Windows named pipe


class PipeServer:
    """Accepts one connection at a time on a thread; commands run on the loop."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self._listener = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    async def start(self) -> None:
        from multiprocessing.connection import Listener

        try:
            await asyncio.to_thread(_pipe_send_sync, {"cmd": "ping"}, 1.0)
        except NotRunning:
            pass
        else:
            raise AlreadyRunning(PIPE_NAME)
        self._loop = asyncio.get_running_loop()
        self._listener = Listener(PIPE_NAME, family="AF_PIPE")
        self._thread = threading.Thread(target=self._serve, name="nudge-pipe", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while self._listener is not None:
            try:
                conn = self._listener.accept()
            except OSError:
                return
            with conn:
                try:
                    cmd = json.loads(conn.recv_bytes(65536))
                    fut = asyncio.run_coroutine_threadsafe(self.handler(cmd), self._loop)
                    conn.send_bytes(json.dumps(fut.result(30)).encode())
                except Exception as e:  # noqa: BLE001
                    log.warning("pipe command failed: %s", e)

    async def stop(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()


def _pipe_send_sync(cmd: dict, timeout: float) -> dict:
    from multiprocessing.connection import Client

    try:
        conn = Client(PIPE_NAME, family="AF_PIPE")
    except (FileNotFoundError, OSError) as e:
        raise NotRunning("Nudge is not running") from e
    with conn:
        conn.send_bytes(json.dumps(cmd).encode())
        if not conn.poll(timeout):
            raise RuntimeError("Nudge did not answer")
        return json.loads(conn.recv_bytes())


# ================================================================== facade


def make_server(handler: Handler):
    return PipeServer(handler) if sys.platform == "win32" else DBusServer(handler)


async def send(cmd: dict, timeout: float = 120.0) -> dict:
    """Send a command to the running instance. Raises NotRunning.

    The timeout is long because turning on Stay active may wait for the user to
    answer a permission dialog.
    """
    if sys.platform == "win32":
        return await asyncio.to_thread(_pipe_send_sync, cmd, timeout)
    return await _dbus_send(cmd, timeout)


def make_handler(controller, show: Callable[[], None] | None = None) -> Handler:
    """Map IPC commands onto a Controller."""
    from nudge.core.controller import Mode

    async def handle(cmd: dict) -> dict:
        try:
            name = cmd.get("cmd")
            if name == "set_mode":
                seconds = float(cmd.get("seconds") or 0)
                mode = cmd.get("mode") or controller.settings.last_mode
                st = await controller.set_mode(Mode(mode), seconds or None)
            elif name == "toggle":
                st = await controller.toggle()
            elif name in ("status", "ping"):
                st = controller.status
            elif name == "show":
                if show:
                    show()
                st = controller.status
            else:
                return {"ok": False, "error": f"unknown command {name!r}"}
            return {"ok": True, "status": st.to_dict()}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    return handle
