"""System tray icon and menu."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from nudge import APP_NAME
from nudge.core.controller import Mode, Status
from nudge.ui import icons

DURATIONS = [("For 30 min", 30 * 60), ("For 1 h", 3600), ("For 2 h", 7200), ("Until I stop", None)]


class Tray(QSystemTrayIcon):
    def __init__(self, ctx) -> None:
        super().__init__(icons.mode_icon(Mode.OFF))
        self.ctx = ctx
        menu = QMenu()
        self._menu = menu

        self._headline = menu.addAction("")
        self._headline.setEnabled(False)
        self._detail = menu.addAction("")
        self._detail.setEnabled(False)
        menu.addSeparator()

        group = QActionGroup(menu)
        self._mode_actions: dict[Mode, QAction] = {}
        for mode in Mode:
            act = menu.addAction(mode.label)
            act.setCheckable(True)
            act.setIcon(icons.mode_icon(mode))
            act.triggered.connect(lambda _=False, m=mode: ctx.set_mode(m))
            group.addAction(act)
            self._mode_actions[mode] = act

        timer_menu = menu.addMenu("Turn on")
        for label, seconds in DURATIONS:
            timer_menu.addAction(label).triggered.connect(lambda _=False, s=seconds: ctx.turn_on_for(s))
        menu.addSeparator()

        menu.addAction("Show window").triggered.connect(ctx.show_window)
        menu.addAction("Settings…").triggered.connect(ctx.open_settings)
        menu.addAction("Diagnostics…").triggered.connect(ctx.open_diagnostics)
        menu.addAction("Support Nudge…").triggered.connect(ctx.open_donate)
        menu.addSeparator()
        menu.addAction("Quit").triggered.connect(ctx.quit)

        # Windows reports a double-click as a click followed by a double-click:
        # wait out the double-click interval before toggling, so a double-click
        # only opens the window.
        self._click = QTimer(self)
        self._click.setSingleShot(True)
        self._click.setInterval(QApplication.doubleClickInterval())
        self._click.timeout.connect(ctx.toggle)

        menu.aboutToShow.connect(lambda: self.update_status(ctx.status))
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)
        ctx.status_changed.connect(self.update_status)
        # Tick the tooltip and menu while a timer runs.
        self._tick = QTimer(self)
        self._tick.timeout.connect(lambda: icons.remaining(ctx.status) is not None
                                   and self.update_status(ctx.status))
        self._tick.start(1000)
        self.update_status(ctx.status)
        self.show()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:  # left click
            self._click.start()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._click.stop()
            self.ctx.show_window()

    def update_status(self, st: Status) -> None:
        self.setIcon(icons.mode_icon(st.effective))
        head = icons.headline(st)
        detail = st.paused or st.message or icons.timer_text(st)
        self._headline.setText(head)
        self._detail.setText(detail)
        self._detail.setVisible(st.mode != Mode.OFF or bool(st.message))
        self.setToolTip(f"{APP_NAME}: {head}\n{detail}")
        for mode, act in self._mode_actions.items():
            act.setChecked(mode == st.mode)
        self._mode_actions[Mode.ACTIVE].setEnabled(st.can_stay_active)
