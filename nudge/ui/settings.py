"""Settings window."""

from __future__ import annotations

from PySide6.QtCore import QTime
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
)

from nudge.core.hotkeys import parse_hotkey
from nudge.core.scheduler import DAY_NAMES, parse_clock


class SettingsDialog(QDialog):
    def __init__(self, ctx, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Nudge Settings")
        s = ctx.settings()
        st = ctx.status
        root = QVBoxLayout(self)

        active = QGroupBox("Stay active")
        form = QFormLayout(active)
        self.interval = QSpinBox(suffix=" s", minimum=5, maximum=3600, value=s.nudge_interval)
        form.addRow("Nudge every", self.interval)
        self.only_idle = QCheckBox("Only nudge when I'm idle", checked=s.only_when_idle)
        self.threshold = QSpinBox(suffix=" s", minimum=5, maximum=3600, value=s.idle_threshold)
        form.addRow(self.only_idle)
        form.addRow("Idle for at least", self.threshold)
        if not st.idle_supported:
            self.only_idle.setEnabled(False)
            self.threshold.setEnabled(False)
            why = QLabel("This desktop doesn't report idle time to apps, so Nudge nudges on every "
                         "interval. See Diagnostics for details.")
            why.setWordWrap(True)
            form.addRow(why)
        else:
            self.only_idle.toggled.connect(self.threshold.setEnabled)
            self.threshold.setEnabled(s.only_when_idle)
        if not st.can_stay_active:
            active.setEnabled(False)
            active.setTitle("Stay active (not available here; see Diagnostics)")
        root.addWidget(active)

        sched = QGroupBox("Only between these hours")
        sched.setCheckable(True)
        sched.setChecked(s.schedule.enabled)
        sl = QVBoxLayout(sched)
        days = QHBoxLayout()
        self.days = []
        for i, name in enumerate(DAY_NAMES):
            cb = QCheckBox(name, checked=i in s.schedule.days)
            self.days.append(cb)
            days.addWidget(cb)
        sl.addLayout(days)
        hours = QHBoxLayout()
        self.start = QTimeEdit(_qtime(s.schedule.start), displayFormat="HH:mm")
        self.end = QTimeEdit(_qtime(s.schedule.end), displayFormat="HH:mm")
        hours.addWidget(QLabel("From"))
        hours.addWidget(self.start)
        hours.addWidget(QLabel("to"))
        hours.addWidget(self.end)
        hours.addStretch(1)
        sl.addLayout(hours)
        self.sched = sched
        root.addWidget(sched)

        root.addWidget(self._build_auto_off(s, st))
        root.addWidget(self._build_hotkey(s, st))

        general = QGroupBox("Startup")
        gl = QVBoxLayout(general)
        self.login = QCheckBox("Start Nudge when I log in", checked=s.start_on_login)
        self.enabled = QCheckBox("Turn on when Nudge starts", checked=s.start_enabled)
        gl.addWidget(self.login)
        gl.addWidget(self.enabled)
        root.addWidget(general)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._settings = s

    def _build_auto_off(self, s, st) -> QGroupBox:
        box = QGroupBox("Turn off automatically")
        form = QFormLayout(box)
        self.after_sleep = QCheckBox("After the computer has been asleep (e.g. lid closed)",
                                     checked=s.off_after_sleep)
        form.addRow(self.after_sleep)
        row = QHBoxLayout()
        self.low_battery = QCheckBox("When the battery drops to", checked=s.off_on_low_battery)
        self.battery_percent = QSpinBox(suffix=" %", minimum=5, maximum=95, value=s.low_battery_percent)
        row.addWidget(self.low_battery)
        row.addWidget(self.battery_percent)
        row.addStretch(1)
        form.addRow(row)
        if st.power_supported:
            self.low_battery.toggled.connect(self.battery_percent.setEnabled)
            self.battery_percent.setEnabled(s.off_on_low_battery)
        else:
            self.low_battery.setEnabled(False)
            self.battery_percent.setEnabled(False)
            self.low_battery.setText("When the battery drops to (no battery found)")
        return box

    def _build_hotkey(self, s, st) -> QGroupBox:
        box = QGroupBox("Keyboard shortcut")
        form = QFormLayout(box)
        self.hotkey_on = QCheckBox("Turn Nudge on or off with a keyboard shortcut", checked=s.hotkey_enabled)
        form.addRow(self.hotkey_on)
        self.hotkey_edit: QKeySequenceEdit | None = None
        if st.hotkey_desktop_owned:
            # The desktop decides the keys; we only suggest Ctrl+Alt+N the first time.
            current = st.hotkey or (f"{s.hotkey} (suggested)" if not st.hotkey_error else "not set")
            row = QHBoxLayout()
            row.addWidget(QLabel(f"Shortcut: <b>{current}</b>"))
            row.addStretch(1)
            if st.hotkey_configurable:
                change = QPushButton("Change…")
                change.setEnabled(st.hotkey is not None)
                change.setToolTip("Opens the desktop's shortcut settings for Nudge")
                change.clicked.connect(self.ctx.configure_hotkey)
                row.addWidget(change)
            form.addRow(row)
            note = QLabel("The desktop asks you to confirm the shortcut the first time.")
            note.setWordWrap(True)
            note.setStyleSheet("color: palette(placeholder-text);")
            form.addRow(note)
        else:
            self.hotkey_edit = QKeySequenceEdit(QKeySequence(s.hotkey))
            try:
                self.hotkey_edit.setMaximumSequenceLength(1)  # Qt >= 6.5
            except AttributeError:
                pass
            self.hotkey_edit.setEnabled(s.hotkey_enabled)
            self.hotkey_on.toggled.connect(self.hotkey_edit.setEnabled)
            form.addRow("Shortcut", self.hotkey_edit)
        if st.hotkey_error:
            err = QLabel(st.hotkey_error)
            err.setWordWrap(True)
            form.addRow(err)
        if not st.hotkey_supported:
            box.setEnabled(False)
            box.setTitle("Keyboard shortcut (not available here; see Diagnostics)")
        return box

    def accept(self) -> None:
        if self.sched.isChecked() and not any(cb.isChecked() for cb in self.days):
            QMessageBox.warning(self, "Nudge Settings",
                                "Tick at least one day, or untick \"Only between these hours\".")
            return
        s = self._settings
        if self.hotkey_edit is not None and self.hotkey_on.isChecked():
            text = self.hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            try:
                s.hotkey = parse_hotkey(text).text
            except ValueError as e:
                QMessageBox.warning(self, "Nudge Settings", f"That shortcut can't be used: {e}.")
                return
        s.hotkey_enabled = self.hotkey_on.isChecked()
        s.off_after_sleep = self.after_sleep.isChecked()
        s.off_on_low_battery = self.low_battery.isChecked()
        s.low_battery_percent = self.battery_percent.value()
        s.nudge_interval = self.interval.value()
        s.only_when_idle = self.only_idle.isChecked()
        s.idle_threshold = self.threshold.value()
        s.schedule.enabled = self.sched.isChecked()
        s.schedule.days = [i for i, cb in enumerate(self.days) if cb.isChecked()]
        s.schedule.start = self.start.time().toString("HH:mm")
        s.schedule.end = self.end.time().toString("HH:mm")
        s.start_on_login = self.login.isChecked()
        s.start_enabled = self.enabled.isChecked()
        self.ctx.apply_settings(s)
        super().accept()


def _qtime(value: str) -> QTime:
    t = parse_clock(value)
    return QTime(t.hour, t.minute)
