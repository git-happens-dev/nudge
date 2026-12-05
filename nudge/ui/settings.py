"""Settings window."""

from __future__ import annotations

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
)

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

    def accept(self) -> None:
        if self.sched.isChecked() and not any(cb.isChecked() for cb in self.days):
            QMessageBox.warning(self, "Nudge Settings",
                                "Tick at least one day, or untick \"Only between these hours\".")
            return
        s = self._settings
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
