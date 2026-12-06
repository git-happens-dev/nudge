"""Load and save settings as JSON in the per-user config directory."""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from nudge.core.scheduler import Schedule

log = logging.getLogger(__name__)


@dataclass
class Settings:
    #: Seconds between nudges in "Stay active" mode.
    nudge_interval: int = 60
    #: Only nudge when the user has been idle for at least idle_threshold seconds.
    only_when_idle: bool = True
    idle_threshold: int = 50
    start_on_login: bool = False
    #: Turn on (in last_mode) as soon as the app starts.
    start_enabled: bool = False
    #: The mode "on" and left-click use: "awake" or "active".
    last_mode: str = "active"
    schedule: Schedule = field(default_factory=Schedule)
    #: Turn off after the computer was asleep (lid closed, Suspend).
    off_after_sleep: bool = True
    #: Turn off when, on battery, the charge drops below low_battery_percent.
    off_on_low_battery: bool = True
    low_battery_percent: int = 20
    #: System-wide shortcut that turns Nudge on or off.
    hotkey_enabled: bool = False
    hotkey: str = "Ctrl+Alt+N"
    #: RemoteDesktop portal restore token, so permission is asked only once.
    portal_restore_token: str | None = None

    def validate(self) -> None:
        """Repair wrong types and out-of-range values (the file is hand-editable)."""
        d = Settings()
        self.nudge_interval = _clamp_int(self.nudge_interval, d.nudge_interval, 5, 86400)
        self.idle_threshold = _clamp_int(self.idle_threshold, d.idle_threshold, 5, 86400)
        self.low_battery_percent = _clamp_int(self.low_battery_percent, d.low_battery_percent, 5, 95)
        try:
            from nudge.core.hotkeys import parse_hotkey  # noqa: PLC0415

            self.hotkey = parse_hotkey(self.hotkey).text
        except (ValueError, TypeError, AttributeError):
            self.hotkey = d.hotkey
        for name in ("only_when_idle", "start_on_login", "start_enabled", "off_after_sleep",
                     "off_on_low_battery", "hotkey_enabled"):
            if not isinstance(getattr(self, name), bool):
                setattr(self, name, getattr(d, name))
        if self.last_mode not in ("awake", "active"):
            self.last_mode = d.last_mode
        if not (self.portal_restore_token is None or isinstance(self.portal_restore_token, str)):
            self.portal_restore_token = None
        if not isinstance(self.schedule, Schedule):
            self.schedule = Schedule()
        self.schedule.validate()


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return int(min(hi, max(lo, value)))


def config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Nudge"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "nudge"


def config_path() -> Path:
    return config_dir() / "config.json"


def from_dict(data: dict) -> Settings:
    if not isinstance(data, dict):
        raise ValueError("the settings file does not contain a JSON object")
    known = {f.name for f in fields(Settings)}
    values = {k: v for k, v in data.items() if k in known}
    sched = values.pop("schedule", None)
    s = Settings(**values)
    if isinstance(sched, dict):
        sk = {f.name for f in fields(Schedule)}
        s.schedule = Schedule(**{k: v for k, v in sched.items() if k in sk})
    s.validate()
    return s


def load(path: Path | None = None) -> Settings:
    path = path or config_path()
    try:
        return from_dict(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return Settings()
    except Exception as e:  # noqa: BLE001 - a broken file must never stop Nudge from starting
        log.warning("Ignoring unreadable config %s: %s", path, e)
        return Settings()


def save(settings: Settings, path: Path | None = None) -> None:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = json.dumps(asdict(settings), indent=2).encode("utf-8")
    # 0600: the file holds the RemoteDesktop restore token.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    if sys.platform != "win32":
        os.chmod(path, 0o600)
