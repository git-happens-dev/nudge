"""Load and save settings as JSON in the per-user config directory."""

from __future__ import annotations

import json
import logging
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
    #: RemoteDesktop portal restore token, so permission is asked only once.
    portal_restore_token: str | None = None

    def validate(self) -> None:
        self.nudge_interval = max(5, int(self.nudge_interval))
        self.idle_threshold = max(5, int(self.idle_threshold))
        if self.last_mode not in ("awake", "active"):
            self.last_mode = "active"


def config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Nudge"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "nudge"


def config_path() -> Path:
    return config_dir() / "config.json"


def from_dict(data: dict) -> Settings:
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
    except (OSError, ValueError, TypeError) as e:
        log.warning("Ignoring unreadable config %s: %s", path, e)
        return Settings()


def save(settings: Settings, path: Path | None = None) -> None:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    os.replace(tmp, path)
