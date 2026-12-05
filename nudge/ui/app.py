"""Qt application: wires the asyncio service to the tray / window."""

from __future__ import annotations

import copy
import logging
import signal
import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from nudge import APP_ID, APP_NAME, ipc
from nudge.core.autostart import set_autostart
from nudge.core.config import Settings
from nudge.core.controller import Controller, Mode, Status
from nudge.core.runner import AsyncRunner
from nudge.core.service import Service
from nudge.ui import icons

log = logging.getLogger(__name__)


class AppContext(QObject):
    """What the tray, window and dialogs share. Lives on the GUI thread.

    Commands are forwarded to the controller on the asyncio thread; status and
    events come back as signals, which Qt queues onto the GUI thread.
    """

    status_changed = Signal(object)  # Status
    event = Signal(str, str)  # kind, text
    show_requested = Signal()
    settings_changed = Signal(object)  # Settings

    def __init__(self, app: QApplication, runner: AsyncRunner, service: Service, controller: Controller):
        super().__init__()
        self.app, self.runner, self.service, self.controller = app, runner, service, controller
        self.status: Status = controller.status
        self.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.window = None
        self.tray = None
        self._quitting = False
        self.status_changed.connect(self._remember)

        async def hook() -> None:
            controller.subscribe(self.status_changed.emit)
            controller.on_event(self.event.emit)

        runner.call(hook())

    def _remember(self, st: Status) -> None:
        self.status = st

    # ---------------------------------------------------------------- commands

    def set_mode(self, mode: Mode, seconds: float | None = None) -> None:
        self.runner.submit(self.controller.set_mode(mode, seconds))

    def turn_on_for(self, seconds: float | None) -> None:
        mode = self.status.mode if self.status.mode != Mode.OFF else Mode(self.controller.settings.last_mode)
        self.set_mode(mode, seconds)

    def toggle(self) -> None:
        self.runner.submit(self.controller.toggle())

    def settings(self) -> Settings:
        return copy.deepcopy(self.controller.settings)

    def apply_settings(self, new: Settings) -> None:
        old = self.controller.settings
        self.runner.submit(self.controller.apply_settings(new))
        self.settings_changed.emit(new)
        if new.start_on_login != old.start_on_login:
            fut = self.runner.submit(set_autostart(new.start_on_login))
            fut.add_done_callback(self._autostart_done)

    def _autostart_done(self, fut) -> None:
        if not fut.cancelled() and fut.exception() is not None:  # asyncio thread: hop via signal
            self.event.emit("error", f"Could not change start on login: {fut.exception()}")

    def show_window(self) -> None:
        if self.window is not None:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()

    def open_settings(self) -> None:
        from nudge.ui.settings import SettingsDialog  # noqa: PLC0415

        SettingsDialog(self, self.window).exec()

    def open_diagnostics(self) -> None:
        from nudge.ui.diagnostics import DiagnosticsDialog  # noqa: PLC0415

        DiagnosticsDialog(self, self.window).exec()

    def quit(self) -> None:
        self.shutdown()
        self.app.quit()

    def shutdown(self) -> None:
        """Release the inhibitor and pointer session. Idempotent."""
        if self._quitting:
            return
        self._quitting = True
        try:
            self.runner.call(self.service.stop(), timeout=10)
        except Exception:  # noqa: BLE001
            log.exception("clean shutdown failed (the session bus releases inhibitors anyway)")
        self.runner.stop()


def run_gui(minimized: bool = False) -> int:
    QGuiApplication.setDesktopFileName(APP_ID)  # Wayland app id, matches the .desktop file
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(icons.app_icon())

    runner = AsyncRunner().start()
    service = Service()
    ctx_holder: list[AppContext] = []

    def show_from_ipc() -> None:  # called on the asyncio thread
        if ctx_holder:
            ctx_holder[0].show_requested.emit()

    try:
        controller = runner.call(service.start(show=show_from_ipc), timeout=30)
    except ipc.AlreadyRunning:
        log.info("Already running; asking it to show its window")
        try:
            runner.call(ipc.send({"cmd": "show"}, timeout=5), timeout=10)
        except Exception:  # noqa: BLE001
            pass
        runner.stop()
        return 0
    except Exception as e:  # noqa: BLE001
        runner.stop()
        QMessageBox.critical(None, APP_NAME, f"Nudge could not start:\n\n{e}")
        return 1

    ctx = AppContext(app, runner, service, controller)
    ctx_holder.append(ctx)

    from nudge.ui.window import MainWindow  # noqa: PLC0415

    ctx.window = MainWindow(ctx)
    ctx.show_requested.connect(ctx.show_window)

    if ctx.tray_available:
        from nudge.ui.tray import Tray  # noqa: PLC0415

        ctx.tray = Tray(ctx)
        app.setQuitOnLastWindowClosed(False)
        if not minimized:
            ctx.window.show()
    else:
        ctx.window.show()  # no tray: the window is the only way to control Nudge

    ctx.event.connect(lambda kind, text: _show_event(ctx, kind, text))
    app.aboutToQuit.connect(ctx.shutdown)  # logout, window manager close, etc.

    # Let Python see SIGINT/SIGTERM while Qt's loop runs.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: QTimer.singleShot(0, ctx.quit))
    wake = QTimer()
    wake.start(500)
    wake.timeout.connect(lambda: None)

    return app.exec()


def _show_event(ctx: AppContext, kind: str, text: str) -> None:
    if ctx.tray is not None and ctx.tray.isVisible():
        icon = QSystemTrayIcon.MessageIcon.Warning if kind in ("error", "fallback") else \
            QSystemTrayIcon.MessageIcon.Information
        ctx.tray.showMessage(APP_NAME, text, icon, 8000)
    elif kind == "error":
        QMessageBox.warning(ctx.window, APP_NAME, text)
    else:
        QApplication.alert(ctx.window)  # the window shows the message itself
