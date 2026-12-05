"""Main window: the same controls as the tray. It is the whole UI when the
desktop has no tray (stock GNOME without the AppIndicator extension)."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from nudge import APP_NAME
from nudge.core.config import Settings
from nudge.core.controller import Mode, Status
from nudge.ui import icons
from nudge.ui.tray import DURATIONS

MODE_HELP = {
    Mode.OFF: "Normal behaviour: the screen can lock and the computer can sleep.",
    Mode.AWAKE: "No screen lock, no dimming, no automatic suspend.",
    Mode.ACTIVE: "",  # filled in from the settings, see update_settings()
}

NO_TRAY_NOTE = (
    "<b>No system tray found.</b> Nudge keeps working while this window is open "
    "(closing it quits Nudge). To get a tray icon on GNOME, install the AppIndicator "
    "extension: on Fedora run <code>sudo dnf install gnome-shell-extension-appindicator</code>, "
    "enable it in the Extensions app, then log out and back in. Ubuntu ships it already."
)


class MainWindow(QWidget):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(460)
        root = QVBoxLayout(self)

        header = QHBoxLayout()
        self.icon = QLabel()
        header.addWidget(self.icon)
        text = QVBoxLayout()
        self.headline = QLabel()
        f = self.headline.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        f.setBold(True)
        self.headline.setFont(f)
        self.timer = QLabel()
        text.addWidget(self.headline)
        text.addWidget(self.timer)
        header.addLayout(text, 1)
        root.addLayout(header)
        root.addSpacing(6)

        self.group = QButtonGroup(self)
        self.radios: dict[Mode, QRadioButton] = {}
        self.hints: dict[Mode, QLabel] = {}
        for mode in Mode:
            rb = QRadioButton(mode.label)
            rb.setIcon(icons.mode_icon(mode))
            rb.setToolTip(MODE_HELP[mode])
            self.group.addButton(rb)
            self.radios[mode] = rb
            rb.clicked.connect(lambda _=False, m=mode: ctx.set_mode(m))
            hint = QLabel(MODE_HELP[mode])
            self.hints[mode] = hint
            hint.setWordWrap(True)
            hint.setContentsMargins(26, 0, 0, 0)
            hint.setStyleSheet("color: palette(placeholder-text);")
            item = QVBoxLayout()
            item.setSpacing(0)
            item.addWidget(rb)
            item.addWidget(hint)
            root.addLayout(item)

        row = QHBoxLayout()
        row.addWidget(QLabel("Turn on:"))
        for label, seconds in DURATIONS:
            b = QPushButton(label.replace("For ", ""))
            b.clicked.connect(lambda _=False, s=seconds: ctx.turn_on_for(s))
            row.addWidget(b)
        row.addStretch(1)
        root.addLayout(row)

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setFrameShape(QFrame.Shape.StyledPanel)
        self.message.setContentsMargins(8, 6, 8, 6)
        root.addWidget(self.message)

        self.no_tray_note = QLabel(NO_TRAY_NOTE)
        self.no_tray_note.setWordWrap(True)
        self.no_tray_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.no_tray_note.setFrameShape(QFrame.Shape.StyledPanel)
        self.no_tray_note.setContentsMargins(8, 6, 8, 6)
        self.no_tray_note.setVisible(not ctx.tray_available)
        root.addWidget(self.no_tray_note)

        buttons = QHBoxLayout()
        for label, slot in (("Settings…", ctx.open_settings), ("Diagnostics…", ctx.open_diagnostics)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            buttons.addWidget(b)
        support = QPushButton("Support Nudge")
        support.setToolTip("Buy me a coffee")
        support.clicked.connect(ctx.open_donate)
        buttons.addWidget(support)
        buttons.addStretch(1)
        quit_btn = QPushButton("Quit")
        quit_btn.clicked.connect(ctx.quit)
        buttons.addWidget(quit_btn)
        root.addStretch(1)
        root.addLayout(buttons)

        ctx.status_changed.connect(self.update_status)
        ctx.settings_changed.connect(self.update_settings)
        self.update_settings(ctx.settings())
        self._tick = QTimer(self)  # keeps the countdown fresh
        self._tick.timeout.connect(lambda: self.timer.setText(icons.timer_text(ctx.status)))
        self._tick.start(1000)
        self.update_status(ctx.status)

    def set_tray_available(self, available: bool) -> None:
        self.no_tray_note.setVisible(not available)
        self.adjustSize()

    def update_settings(self, settings: Settings) -> None:
        text = icons.stay_active_help(settings, self.ctx.status.idle_supported)
        self.hints[Mode.ACTIVE].setText(text)
        if self.ctx.status.can_stay_active:
            self.radios[Mode.ACTIVE].setToolTip(text)

    def update_status(self, st: Status) -> None:
        self.icon.setPixmap(icons.mode_icon(st.effective).pixmap(48, 48))
        self.headline.setText(icons.headline(st))
        self.timer.setText(icons.timer_text(st))
        self.radios[st.mode].setChecked(True)
        active = self.radios[Mode.ACTIVE]
        active.setEnabled(st.can_stay_active)
        if not st.can_stay_active:
            active.setToolTip("Not available on this system; see Diagnostics.")
        msg = st.paused or st.message
        self.message.setText(msg or "")
        self.message.setVisible(bool(msg))
        self.setWindowIcon(icons.mode_icon(st.effective))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.ctx.tray is not None and self.ctx.tray.isVisible():
            event.ignore()
            self.hide()
        else:
            event.accept()
            self.ctx.quit()
