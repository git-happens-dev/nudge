"""Everything that lives on the asyncio loop: IPC server, backends and controller.

Used by both the GUI (on the AsyncRunner thread) and `nudge run --headless`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

from nudge import ipc
from nudge.backends.detect import detect
from nudge.core import config
from nudge.core.config import Settings
from nudge.core.controller import Controller, Mode

log = logging.getLogger(__name__)


class Service:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or config.load()
        self.controller: Controller | None = None
        self.server = None
        self._task: asyncio.Task | None = None
        self._show: Callable[[], None] | None = None

    async def _handle(self, cmd: dict) -> dict:
        if self.controller is None:
            return {"ok": False, "error": "Nudge is still starting"}
        return await ipc.make_handler(self.controller, self._show)(cmd)

    async def start(self, show: Callable[[], None] | None = None) -> Controller:
        """Claim single-instance ownership, detect backends, start the controller.

        Raises ipc.AlreadyRunning if another instance owns the control channel.
        """
        self._show = show
        self.server = ipc.make_server(self._handle)
        await self.server.start()

        backends = await detect(self.settings.portal_restore_token, self._store_token)
        self.controller = Controller(backends, self.settings, save_settings=_save)
        self._task = asyncio.create_task(self.controller.run(), name="controller")
        if self.settings.start_enabled:
            # Not awaited: Stay active may sit on a permission dialog.
            asyncio.create_task(self.controller.set_mode(Mode(self.settings.last_mode)))
        return self.controller

    def _store_token(self, token: str | None) -> None:
        if self.controller is not None:
            self.controller.store_restore_token(token)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.controller is not None:
            await self.controller.shutdown()
        if self.server is not None:
            await self.server.stop()


def _save(settings: Settings) -> None:
    try:
        config.save(settings)
    except OSError as e:
        log.warning("could not save settings: %s", e)
