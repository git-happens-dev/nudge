from __future__ import annotations

import time
from functools import cache
from importlib import resources

from PySide6.QtGui import QIcon

from nudge.core.config import Settings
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


def _span(seconds: int) -> str:
    """Exact, unrounded: "45 s", "90 s", "1 minute", "2 minutes"."""
    if seconds % 60:
        return f"{seconds} s"
    minutes = seconds // 60
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def _every(seconds: int) -> str:
    return "every minute" if seconds == 60 else f"every {_span(seconds)}"


def stay_active_help(s: Settings, idle_supported: bool) -> str:
    """Describe Stay active with the user's actual interval and idle threshold."""
    text = f"Also moves the pointer 1 px and back {_every(s.nudge_interval)}"
    if s.only_when_idle and idle_supported:
        text += f", once you've been idle for {_span(s.idle_threshold)}"
    return text + ", so chat apps keep showing you as active."
