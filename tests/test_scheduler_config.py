import sys
from datetime import datetime

import pytest

from nudge.core import config
from nudge.core.config import Settings
from nudge.core.scheduler import Schedule, format_duration, parse_clock, parse_duration


@pytest.mark.parametrize(
    "text, seconds",
    [("45m", 2700), ("2h", 7200), ("1h30m", 5400), ("90s", 90), ("30", 1800),
     (" 1h 5m ", 3900), ("1.5h", 5400)],
)
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "abc", "10x", "0m", "m", "1h30"])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        parse_duration(text)


@pytest.mark.parametrize("secs, text", [(40, "40 s"), (60, "1 min"), (61, "2 min"),
                                        (3600, "1 h 00 min"), (3900, "1 h 05 min")])
def test_format_duration(secs, text):
    assert format_duration(secs) == text


def test_parse_clock_rejects_bad_times():
    for bad in ("24:00", "9", "9:60", "nine"):
        with pytest.raises(ValueError):
            parse_clock(bad)


def test_disabled_schedule_always_allows():
    assert Schedule(enabled=False, days=[]).allows(datetime(2026, 12, 6, 3, 0))


def test_weekday_hours():
    s = Schedule(enabled=True, days=[0, 1, 2, 3, 4], start="09:00", end="17:30")
    assert s.allows(datetime(2026, 12, 7, 9, 0))  # Monday
    assert s.allows(datetime(2026, 12, 7, 17, 29))
    assert not s.allows(datetime(2026, 12, 7, 17, 30))
    assert not s.allows(datetime(2026, 12, 7, 8, 59))
    assert not s.allows(datetime(2026, 12, 6, 12, 0))  # Sunday


def test_overnight_range_belongs_to_start_day():
    s = Schedule(enabled=True, days=[4], start="22:00", end="06:00")  # Friday night
    assert s.allows(datetime(2026, 12, 11, 23, 0))  # Fri 23:00
    assert s.allows(datetime(2026, 12, 12, 5, 0))  # Sat 05:00
    assert not s.allows(datetime(2026, 12, 12, 23, 0))  # Sat 23:00
    assert not s.allows(datetime(2026, 12, 11, 5, 0))  # Fri 05:00 (Thursday's night)


def test_config_roundtrip(tmp_path):
    p = tmp_path / "c.json"
    s = Settings(nudge_interval=90, schedule=Schedule(enabled=True, days=[1], start="08:00"))
    config.save(s, p)
    assert config.load(p) == s


def test_config_tolerates_garbage_and_unknown_keys(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{not json")
    assert config.load(p) == Settings()
    p.write_text('{"nudge_interval": 1, "future_option": true, "last_mode": "bogus"}')
    s = config.load(p)
    assert s.nudge_interval == 5 and s.last_mode == "active"


def test_missing_config_gives_defaults(tmp_path):
    s = config.load(tmp_path / "nope.json")
    assert s.nudge_interval == 60 and s.only_when_idle and s.idle_threshold == 50


def test_stay_active_help_uses_settings():
    pytest.importorskip("PySide6")
    from nudge.ui.icons import stay_active_help

    assert stay_active_help(Settings(), True) == (
        "Also moves the pointer 1 px and back every minute, once you've been idle for 50 s, "
        "so apps that time out on inactivity don't mark you idle.")
    assert "every 2 minutes, once" in stay_active_help(Settings(nudge_interval=120), True)
    assert "every 45 s, so" in stay_active_help(Settings(nudge_interval=45, only_when_idle=False), True)
    assert "once you've been idle" not in stay_active_help(Settings(), False)  # no idle monitor here
    assert "idle for 90 s," in stay_active_help(Settings(idle_threshold=90), True)  # not rounded
    assert "idle for 2 minutes," in stay_active_help(Settings(idle_threshold=120), True)


@pytest.mark.parametrize("content", ["[]", "null", '"text"', "1e999", '{"nudge_interval": 1e999}',
                                     '{"nudge_interval": "fast", "only_when_idle": "yes"}',
                                     '{"schedule": "always"}', '{"schedule": {"days": "weekdays"}}'])
def test_config_never_crashes_on_bad_content(tmp_path, content):
    p = tmp_path / "c.json"
    p.write_text(content)
    s = config.load(p)
    assert isinstance(s, Settings) and 5 <= s.nudge_interval <= 86400
    assert isinstance(s.only_when_idle, bool)
    s.schedule.allows(datetime(2026, 12, 7, 12, 0))  # must not raise


def test_config_repairs_schedule(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('{"schedule": {"enabled": true, "days": [7, 1, 1, -1, true, "Mon"], "start": "9am", "end": "8:5"}}')
    sched = config.load(p).schedule
    assert sched.days == [1] and sched.start == "09:00" and sched.end == "17:30"


@pytest.mark.skipif(sys.platform == "win32", reason="Unix file permissions")
def test_config_file_is_private(tmp_path):
    p = tmp_path / "c.json"
    config.save(Settings(portal_restore_token="secret"), p)
    assert (p.stat().st_mode & 0o777) == 0o600


def test_countdown_text():
    pytest.importorskip("PySide6")
    from nudge.ui.icons import clock_text

    assert clock_text(1499.2) == "25:00"  # rounds up: never 0:00 while still on
    assert clock_text(59) == "0:59"
    assert clock_text(0.1) == "0:01"
    assert clock_text(3600) == "1:00:00"
    assert clock_text(3 * 3600 + 65) == "3:01:05"


async def test_status_reports_timer_length():
    from nudge.backends.base import Backends
    from nudge.core.controller import Controller, Mode
    from tests.fakes import FakeClock, FakeInhibitor

    clock = FakeClock()
    c = Controller(Backends(inhibitor=FakeInhibitor()), Settings(), clock=clock)
    st = await c.set_mode(Mode.AWAKE, duration=1500)
    assert st.timer_total == 1500 and st.until == clock.now + 1500
    assert (await c.set_mode(Mode.AWAKE)).timer_total is None
