"""Main window: the same controls as the tray. It is the whole UI when the
desktop has no tray (stock GNOME without the AppIndicator extension)."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QFont, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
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
    "<b>No system tray found</b>, so closing this window quits Nudge. "
    "<a href=\"#tray-help\">How do I get a tray icon?</a>"
)

TRAY_HELP = (
    "<p>GNOME has no system tray unless an extension adds one.</p>"
    "<p><b>Fedora:</b> run <code>sudo dnf install gnome-shell-extension-appindicator</code>, "
    "turn on <i>AppIndicator and KStatusNotifierItem Support</i> in the Extensions app, "
    "then log out and back in.</p>"
    "<p><b>Debian:</b> <code>sudo apt install gnome-shell-extension-appindicator</code>, "
    "then the same steps.</p>"
    "<p><b>Ubuntu</b> already includes it.</p>"
    "<p>Nudge notices the tray as soon as it appears; no restart needed.</p>"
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
        root.addWidget(self._build_countdown())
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
        self.no_tray_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.no_tray_note.linkActivated.connect(
            lambda _link: QMessageBox.information(self, "Get a tray icon", TRAY_HELP))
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
        self._tick.timeout.connect(self._update_countdown)
        self._tick.start(250)  # several times a second, so seconds never visibly skip
        self.update_status(ctx.status)

    def _build_countdown(self) -> QFrame:
        """Big "24:59" with the end time and a draining bar; shown only with a timer."""
        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 8, 12, 10)
        row = QHBoxLayout()

        self.countdown = QLabel()
        f = self.countdown.font()
        f.setPointSizeF(f.pointSizeF() * 2.6)
        f.setWeight(QFont.Weight.Bold)
        try:  # equal-width digits, so the number doesn't jiggle as it ticks (Qt >= 6.7)
            f.setFeature(QFont.Tag("tnum"), 1)
        except (AttributeError, TypeError):
            pass
        self.countdown.setFont(f)
        row.addWidget(self.countdown)

        side = QVBoxLayout()
        side.addStretch(1)
        left = QLabel("left")
        left.setStyleSheet("color: palette(placeholder-text);")
        self.ends_at = QLabel()
        side.addWidget(left)
        side.addWidget(self.ends_at)
        side.addStretch(1)
        row.addLayout(side)
        row.addStretch(1)
        layout.addLayout(row)

        self.countdown_bar = QProgressBar()
        self.countdown_bar.setRange(0, 1000)
        self.countdown_bar.setTextVisible(False)
        self.countdown_bar.setFixedHeight(6)
        layout.addWidget(self.countdown_bar)

        self.countdown_box = box
        box.hide()
        return box

    def _update_countdown(self) -> None:
        st = self.ctx.status
        left = icons.remaining(st)
        if left is None:
            if self.countdown_box.isVisible():
                self.countdown_box.hide()
                self.timer.show()
                self._schedule_fit()
            return
        self.countdown.setText(icons.clock_text(left))
        self.ends_at.setText(icons.ends_at_text(st))
        self.countdown_bar.setValue(round(icons.progress(st) * 1000))
        if not self.countdown_box.isVisible():
            self.timer.hide()  # the panel says it all
            self.countdown_box.show()
            self._schedule_fit()

    def set_tray_available(self, available: bool) -> None:
        self.no_tray_note.setVisible(not available)
        self._schedule_fit()

    # ------------------------------------------------------------- sizing
    # Parts of the window appear and disappear (countdown, no-tray note), and
    # wrapped text gets taller as the window gets narrower. Keep the window
    # exactly tall enough, so nothing is ever cut off.

    def _needed_height(self, width: int) -> int:
        layout = self.layout()
        layout.activate()
        if layout.hasHeightForWidth():
            return layout.totalHeightForWidth(width)
        return layout.totalSizeHint().height()

    def _fit_height(self) -> None:
        needed = self._needed_height(self.width())
        self.setMinimumHeight(needed)
        if self.height() != needed:
            self.resize(self.width(), needed)

    def _schedule_fit(self) -> None:
        QTimer.singleShot(0, self._fit_height)  # after Qt has re-laid out the change

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._schedule_fit()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Narrower window -> taller wrapped text: never allow a height that clips it.
        needed = self._needed_height(self.width())
        if needed != self.minimumHeight():
            self.setMinimumHeight(needed)

    def update_settings(self, settings: Settings) -> None:
        text = icons.stay_active_help(settings, self.ctx.status.idle_supported)
        self.hints[Mode.ACTIVE].setText(text)
        if self.ctx.status.can_stay_active:
            self.radios[Mode.ACTIVE].setToolTip(text)

    def update_status(self, st: Status) -> None:
        self.icon.setPixmap(icons.mode_icon(st.effective).pixmap(48, 48))
        self.headline.setText(icons.headline(st))
        self.timer.setText(icons.timer_text(st))
        self._update_countdown()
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
