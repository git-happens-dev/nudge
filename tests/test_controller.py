from datetime import datetime

import pytest

from nudge.backends.base import Backends
from nudge.core.config import Settings
from nudge.core.controller import Controller, Mode
from nudge.core.scheduler import Schedule
from tests.fakes import FakeClock, FakeIdle, FakeInhibitor, FakePointer


def make(settings=None, *, pointer=None, idle=None, inhibitor=None, clock=None):
    clock = clock or FakeClock()
    b = Backends(
        inhibitor=inhibitor if inhibitor is not None else FakeInhibitor(),
        pointer=pointer,
        idle=idle,
    )
    saved = []
    c = Controller(b, settings or Settings(), clock=clock, save_settings=saved.append)
    return c, b, clock, saved


async def run_for(c, clock, seconds, step=1.0):
    t = 0.0
    while t < seconds:
        clock.advance(step)
        t += step
        await c.tick()


# ------------------------------------------------------------------ keep awake

async def test_starts_off_and_holds_nothing():
    c, b, *_ = make()
    await c.tick()
    assert c.status.mode == Mode.OFF
    assert not b.inhibitor.active


async def test_keep_awake_inhibits_and_off_releases():
    c, b, *_ = make()
    await c.set_mode(Mode.AWAKE)
    assert b.inhibitor.active and c.status.inhibiting
    await c.set_mode(Mode.OFF)
    assert not b.inhibitor.active and not c.status.inhibiting


async def test_inhibit_is_not_repeated_every_tick():
    c, b, clock, _ = make()
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 10)
    assert b.inhibitor.calls == ["inhibit"]


async def test_inhibit_failure_is_reported_and_retried_later():
    inh = FakeInhibitor(fail=True)
    c, b, clock, _ = make(inhibitor=inh)
    await c.set_mode(Mode.AWAKE)
    assert "Could not keep the computer awake" in c.status.message
    await run_for(c, clock, 5)
    assert inh.calls == ["inhibit"]  # backing off
    inh.fail = False
    await run_for(c, clock, Controller.INHIBIT_RETRY)
    assert inh.active


async def test_shutdown_releases_inhibitor_and_pointer():
    ptr = FakePointer()
    c, b, *_ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    await c.shutdown()
    assert not b.inhibitor.active and not ptr.started


# ---------------------------------------------------------------- stay active

async def test_active_nudges_every_interval_and_cursor_returns():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(nudge_interval=60, only_when_idle=False), pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    assert ptr.started and ptr.nudge_count == 0  # first nudge after one interval
    await run_for(c, clock, 59)
    assert ptr.nudge_count == 0
    await run_for(c, clock, 1)
    assert ptr.nudge_count == 1
    await run_for(c, clock, 120)
    assert ptr.nudge_count == 3
    assert ptr.moves[:2] == [(1, 0), (-1, 0)]
    assert ptr.net_offset == (0, 0)


async def test_only_when_idle_skips_while_user_is_active():
    ptr, idle = FakePointer(), FakeIdle(idle=5)
    s = Settings(nudge_interval=60, only_when_idle=True, idle_threshold=50)
    c, _, clock, _ = make(s, pointer=ptr, idle=idle)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 300)
    assert ptr.nudge_count == 0


async def test_only_when_idle_nudges_once_user_is_idle():
    ptr, idle = FakePointer(), FakeIdle(idle=5)
    s = Settings(nudge_interval=60, only_when_idle=True, idle_threshold=50)
    c, _, clock, _ = make(s, pointer=ptr, idle=idle)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 60)  # due, but user active (idle 5s) -> next check in 45s
    assert ptr.nudge_count == 0
    idle.idle = 55
    await run_for(c, clock, 45)
    assert ptr.nudge_count == 1


async def test_only_when_idle_ignored_without_idle_monitor():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(only_when_idle=True), pointer=ptr, idle=None)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 60)
    assert ptr.nudge_count == 1
    assert not c.status.idle_supported


async def test_idle_query_failure_still_nudges():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(), pointer=ptr, idle=FakeIdle(fail=True))
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 60)
    assert ptr.nudge_count == 1


async def test_permission_denied_falls_back_to_keep_awake():
    ptr = FakePointer(deny=True)
    c, b, clock, saved = make(pointer=ptr)
    events = []
    c.on_event(lambda kind, text: events.append(kind))
    st = await c.set_mode(Mode.ACTIVE)
    assert st.mode == Mode.AWAKE and st.effective == Mode.AWAKE
    assert "not allowed" in st.message
    assert b.inhibitor.active
    assert events == ["fallback"]
    assert c.settings.last_mode == "awake"  # left-click won't re-prompt
    await run_for(c, clock, 120)
    assert ptr.starts == 1  # no nagging on every tick


async def test_choosing_active_again_retries_permission():
    ptr = FakePointer(deny=True)
    c, *_ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    ptr.deny = False
    st = await c.set_mode(Mode.ACTIVE)
    assert st.mode == Mode.ACTIVE and ptr.started


async def test_session_ending_mid_way_falls_back():
    ptr = FakePointer()
    c, b, clock, _ = make(Settings(only_when_idle=False), pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    ptr.fail_on_move = True
    await run_for(c, clock, 60)
    st = c.status
    assert st.mode == Mode.AWAKE and "Stay active stopped" in st.message
    assert not ptr.started and b.inhibitor.active


async def test_no_pointer_backend_means_keep_awake_only():
    c, b, *_ = make(pointer=None)
    st = await c.set_mode(Mode.ACTIVE)
    assert st.effective == Mode.AWAKE and not st.can_stay_active
    assert b.inhibitor.active


async def test_switching_active_to_awake_closes_pointer_session():
    ptr = FakePointer()
    c, *_ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    await c.set_mode(Mode.AWAKE)
    assert not ptr.started and ptr.stops == 1


# ---------------------------------------------------------------------- timer

async def test_timer_turns_off_and_emits_event():
    c, b, clock, _ = make()
    events = []
    c.on_event(lambda kind, text: events.append(kind))
    await c.set_mode(Mode.AWAKE, duration=30 * 60)
    assert c.status.until == pytest.approx(clock.now + 1800)
    await run_for(c, clock, 1799)
    assert b.inhibitor.active
    await run_for(c, clock, 1)
    assert c.status.mode == Mode.OFF and not b.inhibitor.active
    assert events == ["timer_ended"]


async def test_new_mode_without_duration_clears_timer():
    c, _, clock, _ = make()
    await c.set_mode(Mode.AWAKE, duration=60)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 120)
    assert c.status.until is None and c.status.mode == Mode.ACTIVE


# ------------------------------------------------------------------- schedule

async def test_schedule_pauses_outside_hours_and_resumes():
    monday_8 = datetime(2026, 12, 7, 8, 59, 0).timestamp()
    clock = FakeClock(monday_8)
    s = Settings(schedule=Schedule(enabled=True, days=[0, 1, 2, 3, 4], start="09:00", end="17:30"))
    c, b, *_ = make(s, clock=clock)
    await c.set_mode(Mode.AWAKE)
    st = c.status
    assert st.mode == Mode.AWAKE and st.effective == Mode.OFF and st.paused
    assert not b.inhibitor.active
    await run_for(c, clock, 60)
    assert b.inhibitor.active and c.status.paused is None


# ---------------------------------------------------------- toggle / settings

async def test_toggle_uses_last_mode():
    ptr = FakePointer()
    c, *_ = make(Settings(last_mode="awake"), pointer=ptr)
    assert (await c.toggle()).mode == Mode.AWAKE
    assert (await c.toggle()).mode == Mode.OFF


async def test_choosing_a_mode_remembers_it():
    c, _, _, saved = make(Settings(last_mode="active"))
    await c.set_mode(Mode.AWAKE)
    assert c.settings.last_mode == "awake" and saved


async def test_shorter_interval_applies_immediately():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(nudge_interval=600, only_when_idle=False), pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 600)
    assert ptr.nudge_count == 1
    await c.apply_settings(Settings(nudge_interval=30, only_when_idle=False))
    await run_for(c, clock, 30)
    assert ptr.nudge_count == 2


async def test_apply_settings_keeps_restore_token():
    c, *_ = make()
    c.store_restore_token("tok")
    await c.apply_settings(Settings())
    assert c.settings.portal_restore_token == "tok"


async def test_listeners_only_hear_changes():
    c, _, clock, _ = make()
    seen = []
    c.subscribe(seen.append)
    await run_for(c, clock, 5)
    assert len(seen) == 1
    await c.set_mode(Mode.AWAKE)
    assert len(seen) == 2
