from __future__ import annotations

import time
from functools import cache
from importlib import resources

from PySide6.QtGui import QIcon

from nudge.core.controller import Mode, Status
from nudge.core.scheduler import format_duration


def _path(name: str) -> str:
    return str(resources.files("nudge") / "resources" / "icons" / name)


@cache
def mode_icon(mode: Mode) -> QIcon:
    return QIcon(_path(f"nudge-{mode.value}.svg"))


@cache
def app_icon() -> QIcon:
    return QIcon(_path("nudge.svg"))


def headline(st: Status) -> str:
    text = st.mode.label
    if st.paused:
        text += " (paused)"
    elif st.effective != st.mode:
        text += f" (running as {st.effective.label})"
    return text


def timer_text(st: Status) -> str:
    if st.mode == Mode.OFF:
        return "Your computer behaves normally."
    if st.until is None:
        return "Until you turn it off"
    return f"Turns off in {format_duration(st.until - time.time())}"
