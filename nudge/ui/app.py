"""Qt application: wires the asyncio service to the tray / window."""

from __future__ import annotations

import copy
import logging
import signal
import sys

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from nudge import APP_ID, APP_NAME, DONATE_URL, ipc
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
        self.minimized = False
        self._quitting = False
        self.status_changed.connect(self._remember)
        # Connect before subscribing, so no event emitted from the asyncio thread
        # is lost; it is queued and shown once the event loop runs.
        self.event.connect(self._show_event)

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
        # Runs on the asyncio thread.
        if fut.cancelled() or fut.exception() is None:
            return
        enabled = self.controller.settings.start_on_login
        # Undo the setting, so the checkbox shows what is really configured.
        self.runner.submit(self.controller.update_settings(start_on_login=not enabled))
        what = "turn on" if enabled else "turn off"
        self.event.emit("error", f"Could not {what} start on login: {fut.exception()}")

    def ensure_tray(self) -> None:
        """Create the tray icon once a tray host exists (it may appear after login)."""
        if self.tray is not None or self._quitting or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        from nudge.ui.tray import Tray  # noqa: PLC0415

        self.tray_available = True
        self.tray = Tray(self)
        self.app.setQuitOnLastWindowClosed(False)
        if self.window is not None:
            self.window.set_tray_available(True)
            if self.minimized:
                self.window.hide()  # started for login: live in the tray
        log.info("System tray found")

    def _show_event(self, kind: str, text: str) -> None:
        if self.tray is not None and self.tray.isVisible():
            icon = QSystemTrayIcon.MessageIcon.Warning if kind in ("error", "fallback") else \
                QSystemTrayIcon.MessageIcon.Information
            self.tray.showMessage(APP_NAME, text, icon, 8000)
        elif kind == "error":
            QMessageBox.warning(self.window, APP_NAME, text)
        elif kind == "notice":
            QMessageBox.information(self.window, APP_NAME, text)
        elif self.window is not None:
            QApplication.alert(self.window)  # the window shows the message itself

    def show_window(self) -> None:
        if self.window is not None:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()

    def open_settings(self) -> None:
        from nudge.ui.settings import SettingsDialog  # noqa: PLC0415

        SettingsDialog(self, self.window).exec()

    def configure_hotkey(self) -> None:
        fut = self.runner.submit(self.controller.configure_hotkey())
        fut.add_done_callback(
            lambda f: f.cancelled() or f.exception() is None
            or self.event.emit("error", f"Could not open the shortcut settings: {f.exception()}"))

    def open_donate(self) -> None:
        # In Flatpak, Qt routes this through the OpenURI portal.
        QDesktopServices.openUrl(QUrl(DONATE_URL))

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
        if not minimized:  # a login start shouldn't pop up the running copy's window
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
    ctx.minimized = minimized
    ctx_holder.append(ctx)

    from nudge.ui.window import MainWindow  # noqa: PLC0415

    ctx.window = MainWindow(ctx)
    ctx.show_requested.connect(ctx.show_window)

    ctx.ensure_tray()
    if ctx.tray is None or not minimized:
        ctx.window.show()  # without a tray the window is the only way to control Nudge
    if ctx.tray is None:
        # At login Nudge may start before the panel: keep looking for a tray.
        tray_poll = QTimer(ctx)
        tray_poll.timeout.connect(ctx.ensure_tray)
        tray_poll.timeout.connect(lambda: ctx.tray is not None and tray_poll.stop())
        tray_poll.start(3000)

    app.aboutToQuit.connect(ctx.shutdown)  # logout, window manager close, etc.
    runner.submit(service.auto_enable())  # after the UI listens, so its messages show

    # Let Python see SIGINT/SIGTERM while Qt's loop runs.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: QTimer.singleShot(0, ctx.quit))
    wake = QTimer()
    wake.start(500)
    wake.timeout.connect(lambda: None)

    return app.exec()

