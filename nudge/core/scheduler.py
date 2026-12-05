"""Working-hours schedule and "for N minutes" duration parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass
class Schedule:
    """Days and hours during which Nudge is allowed to be on.

    days uses datetime.weekday() numbering (Monday = 0). If end <= start the range
    runs past midnight: 22:00-06:00 on Monday covers Monday 22:00 to Tuesday 06:00.
    """

    enabled: bool = False
    days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    start: str = "09:00"
    end: str = "17:30"

    def validate(self) -> None:
        """Repair hand-edited values so allows() can never raise."""
        defaults = Schedule()
        self.enabled = self.enabled if isinstance(self.enabled, bool) else False
        days = self.days if isinstance(self.days, list) else defaults.days
        self.days = sorted({d for d in days if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6})
        for attr in ("start", "end"):
            try:
                setattr(self, attr, parse_clock(getattr(self, attr)).strftime("%H:%M"))
            except (ValueError, TypeError, AttributeError):
                setattr(self, attr, getattr(defaults, attr))

    def allows(self, when: datetime) -> bool:
        if not self.enabled:
            return True
        start, end = parse_clock(self.start), parse_clock(self.end)
        t = when.time()
        if start < end:
            return when.weekday() in self.days and start <= t < end
        # Overnight range: the evening part belongs to today's entry, the
        # early-morning part to yesterday's.
        if t >= start:
            return when.weekday() in self.days
        if t < end:
            return (when - timedelta(days=1)).weekday() in self.days
        return False

    def describe(self) -> str:
        if not self.enabled:
            return "Always"
        days = ", ".join(DAY_NAMES[d] for d in sorted(self.days)) or "no days"
        return f"{days} {self.start}–{self.end}"


def parse_clock(value: str) -> time:
    """Parse "9:00" or "17:30" into a time."""
    if not isinstance(value, str):
        raise ValueError(f"not a time of day: {value!r}")
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value)
    if not m:
        raise ValueError(f"not a time of day: {value!r} (expected HH:MM)")
    hours, minutes = int(m.group(1)), int(m.group(2))
    if hours > 23 or minutes > 59:
        raise ValueError(f"not a time of day: {value!r}")
    return time(hours, minutes)


_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}


def parse_duration(text: str) -> float:
    """Parse "45m", "2h", "1h30m", "90s" or a bare number of minutes into seconds."""
    s = text.strip().lower().replace(" ", "")
    if not s:
        raise ValueError("empty duration")
    if re.fullmatch(r"\d+(\.\d+)?", s):
        seconds = float(s) * 60
    else:
        parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", s)
        if not parts or "".join(n + u for n, u in parts) != s:
            raise ValueError(f"not a duration: {text!r} (try 45m, 2h or 1h30m)")
        seconds = sum(float(n) * _UNIT_SECONDS[u] for n, u in parts)
    if seconds <= 0:
        raise ValueError("duration must be positive")
    return seconds


def format_duration(seconds: float) -> str:
    """Format seconds as "1 h 05 min", "12 min" or "40 s"."""
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(-(-seconds // 60), 60)  # round minutes up
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min"
