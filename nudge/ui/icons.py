from __future__ import annotations

import time
from functools import cache
from importlib import resources

from PySide6.QtGui import QIcon

from nudge.core.config import Settings
from nudge.core.controller import Mode, Status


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


def remaining(st: Status) -> float | None:
    """Seconds left on the timer, or None if no timer is running."""
    if st.mode == Mode.OFF or st.until is None:
        return None
    return max(0.0, st.until - time.time())


def clock_text(seconds: float) -> str:
    """Countdown style: "4:59", "24:59", "1:04:59"."""
    total = int(seconds + 0.999)  # round up: never show 0:00 while still on
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def ends_at_text(st: Status) -> str:
    """e.g. "Turns off at 15:42" (adds the weekday if it's not today)."""
    end = time.localtime(st.until)
    today = time.localtime()
    day = "" if end.tm_yday == today.tm_yday and end.tm_year == today.tm_year else time.strftime("%a ", end)
    return f"Turns off at {day}{time.strftime('%H:%M', end)}"


def progress(st: Status) -> float:
    """Fraction of the timer still left, 1.0 → 0.0."""
    left = remaining(st)
    if left is None or not st.timer_total:
        return 0.0
    return max(0.0, min(1.0, left / st.timer_total))


def timer_text(st: Status) -> str:
    if st.mode == Mode.OFF:
        return "Your computer behaves normally."
    left = remaining(st)
    if left is None:
        return "Until you turn it off"
    return f"{clock_text(left)} left · {ends_at_text(st).lower().replace('turns off', 'off')}"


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
    return text + ", so apps that time out on inactivity don't mark you idle."
