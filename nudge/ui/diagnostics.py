"""Diagnostics panel: which backends were chosen, and why."""

from __future__ import annotations

import html
import platform
import time

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QPushButton, QTextBrowser, QVBoxLayout

from nudge import __version__
from nudge.core import config


def render(ctx) -> tuple[str, str]:
    """Return (html, plain text) for the current state."""
    b = ctx.controller.backends
    st = ctx.status
    esc = html.escape
    h: list[str] = []
    t: list[str] = []

    def line(text: str, markup: str | None = None) -> None:
        t.append(text)
        h.append(markup if markup is not None else f"<p>{esc(text)}</p>")

    line(f"Nudge {__version__}", f"<h3>Nudge {esc(__version__)}</h3>")
    env = [*(b.notes or []), f"Qt platform: {QGuiApplication.platformName()}",
           f"System tray: {'available' if ctx.tray_available else 'not available'}",
           f"Python {platform.python_version()} on {platform.platform()}"]
    for n in env:
        line(n, f"<div>{esc(n)}</div>")

    for r in b.report or []:
        chosen = r.chosen or "not available"
        line(f"\n{r.role}: {chosen}", f"<h4>{esc(r.role)}: "
             f"<span style='color:{'#2a8a4a' if r.chosen else '#c0392b'}'>{esc(chosen)}</span></h4>")
        for c in r.candidates:
            mark = "✓" if c.available else "✗"
            line(f"  {mark} {c.name}: {c.detail}", f"<div>{mark} <b>{esc(c.name)}</b>: {esc(c.detail)}</div>")

    live = [
        f"Mode: {st.mode.label} (effective: {st.effective.label})",
        f"Holding an inhibitor: {'yes' if st.inhibiting else 'no'}",
        f"Pointer session open: {'yes' if st.pointer_session else 'no'}",
        "RemoteDesktop permission remembered: "
        + ("yes" if ctx.controller.settings.portal_restore_token else "no"),
        f"Nudges this session: {st.nudges}"
        + (f", last at {time.strftime('%H:%M:%S', time.localtime(st.last_nudge))}" if st.last_nudge else ""),
    ]
    if st.power_supported:
        if st.on_battery is None:
            live.append("Battery: not read yet")
        else:
            pct = f"{st.battery_percent:.0f}%" if st.battery_percent is not None else "level unknown"
            live.append(f"Battery: {pct}, {'on battery' if st.on_battery else 'plugged in'}")
    if st.hotkey is not None:
        live.append(f"Keyboard shortcut: {st.hotkey or 'bound (the desktop did not say which keys)'}")
    elif st.hotkey_error:
        live.append(f"Keyboard shortcut: {st.hotkey_error}")
    if st.message:
        live.append(f"Last message: {st.message}")
    line("\nNow", "<h4>Now</h4>")
    for n in live:
        line(n, f"<div>{esc(n)}</div>")
    p = f"Settings file: {config.config_path()}"
    line("\n" + p, f"<p><small>{esc(p)}</small></p>")
    return "".join(h), "\n".join(t)


class DiagnosticsDialog(QDialog):
    def __init__(self, ctx, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Nudge Diagnostics")
        self.resize(620, 520)
        layout = QVBoxLayout(self)
        self.view = QTextBrowser()
        layout.addWidget(self.view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = QPushButton("Copy")
        refresh = QPushButton("Refresh")
        buttons.addButton(copy, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(refresh, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self._plain))
        refresh.clicked.connect(self.refresh)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self) -> None:
        markup, self._plain = render(self.ctx)
        self.view.setHtml(markup)
