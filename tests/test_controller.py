import asyncio
from datetime import datetime

import pytest

from nudge.backends.base import Backends
from nudge.core.config import Settings
from nudge.core.controller import WAITING_FOR_PERMISSION, Controller, Mode
from nudge.core.scheduler import Schedule
from tests.fakes import FakeClock, FakeIdle, FakeInhibitor, FakeHotkey, FakePointer, FakePower


def make(settings=None, *, pointer=None, idle=None, inhibitor=None, clock=None, power=None, hotkey=None):
    clock = clock or FakeClock()
    b = Backends(
        inhibitor=inhibitor if inhibitor is not None else FakeInhibitor(),
        pointer=pointer,
        idle=idle,
        power=power,
        hotkey=hotkey,
    )
    saved = []
    c = Controller(b, settings or Settings(), clock=clock, save_settings=saved.append)
    return c, b, clock, saved


async def activate(c):
    """Choose Stay active and wait for the (fake) permission answer."""
    await c.set_mode(Mode.ACTIVE)
    await c.wait_for_pointer()
    return c.status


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
    assert c.status.message is None  # the old error doesn't linger


async def test_shutdown_releases_inhibitor_and_pointer():
    ptr = FakePointer()
    c, b, *_ = make(pointer=ptr)
    await activate(c)
    await c.shutdown()
    assert not b.inhibitor.active and not ptr.started


# ---------------------------------------------------------------- stay active

async def test_active_nudges_every_interval_and_cursor_returns():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(nudge_interval=60, only_when_idle=False), pointer=ptr)
    await activate(c)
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
    await activate(c)
    await run_for(c, clock, 300)
    assert ptr.nudge_count == 0


async def test_only_when_idle_nudges_once_user_is_idle():
    ptr, idle = FakePointer(), FakeIdle(idle=5)
    s = Settings(nudge_interval=60, only_when_idle=True, idle_threshold=50)
    c, _, clock, _ = make(s, pointer=ptr, idle=idle)
    await activate(c)
    await run_for(c, clock, 60)  # due, but user active (idle 5s) -> next check in 45s
    assert ptr.nudge_count == 0
    idle.idle = 55
    await run_for(c, clock, 45)
    assert ptr.nudge_count == 1


async def test_only_when_idle_ignored_without_idle_monitor():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(only_when_idle=True), pointer=ptr, idle=None)
    await activate(c)
    await run_for(c, clock, 60)
    assert ptr.nudge_count == 1
    assert not c.status.idle_supported


async def test_idle_query_failure_still_nudges():
    ptr = FakePointer()
    c, _, clock, _ = make(Settings(), pointer=ptr, idle=FakeIdle(fail=True))
    await activate(c)
    await run_for(c, clock, 60)
    assert ptr.nudge_count == 1


async def test_permission_denied_falls_back_to_keep_awake():
    ptr = FakePointer(deny=True)
    c, b, clock, saved = make(pointer=ptr)
    events = []
    c.on_event(lambda kind, text: events.append(kind))
    st = await activate(c)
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
    await activate(c)
    ptr.deny = False
    st = await activate(c)
    assert st.mode == Mode.ACTIVE and ptr.started


async def test_session_ending_mid_way_falls_back():
    ptr = FakePointer()
    c, b, clock, _ = make(Settings(only_when_idle=False), pointer=ptr)
    await activate(c)
    ptr.fail_on_move = True
    await run_for(c, clock, 60)
    st = c.status
    assert st.mode == Mode.AWAKE and "Stay active stopped" in st.message
    assert not ptr.started and b.inhibitor.active


async def test_no_pointer_backend_means_keep_awake_only():
    c, b, *_ = make(pointer=None)
    st = await activate(c)
    assert st.effective == Mode.AWAKE and not st.can_stay_active
    assert b.inhibitor.active


async def test_switching_active_to_awake_closes_pointer_session():
    ptr = FakePointer()
    c, *_ = make(pointer=ptr)
    await activate(c)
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
    await activate(c)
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
    await activate(c)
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


# ------------------------------------------- review fixes: permission dialog

async def test_unanswered_dialog_does_not_block_off():
    ptr = FakePointer(dialog=True)
    c, b, *_ = make(pointer=ptr)
    st = await asyncio.wait_for(c.set_mode(Mode.ACTIVE), 1)  # returns while the dialog is open
    assert st.message == WAITING_FOR_PERMISSION and b.inhibitor.active
    st = await asyncio.wait_for(c.set_mode(Mode.OFF), 1)
    assert st.mode == Mode.OFF and st.message is None
    assert not b.inhibitor.active and not ptr.started
    ptr.answer(allow=True)  # a late "Allow" must not start anything
    await asyncio.sleep(0)
    assert not ptr.started


async def test_timer_still_ends_while_dialog_is_open():
    ptr = FakePointer(dialog=True)
    c, b, clock, _ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE, duration=60)
    await asyncio.wait_for(run_for(c, clock, 61), 2)
    assert c.status.mode == Mode.OFF and not b.inhibitor.active


async def test_shutdown_with_dialog_open_is_quick():
    ptr = FakePointer(dialog=True)
    c, b, *_ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    await asyncio.wait_for(c.shutdown(), 1)
    assert not b.inhibitor.active and not ptr.started


async def test_dialog_answered_later_starts_nudging():
    ptr = FakePointer(dialog=True)
    c, _, clock, _ = make(Settings(only_when_idle=False), pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    await run_for(c, clock, 30)  # dialog open for 30 s; ticks keep running
    ptr.answer(allow=True)
    await c.wait_for_pointer()
    assert ptr.started and c.status.message is None
    await run_for(c, clock, 60)
    assert ptr.nudge_count == 1


async def test_dialog_declined_later_falls_back():
    ptr = FakePointer(dialog=True)
    c, b, *_ = make(pointer=ptr)
    await c.set_mode(Mode.ACTIVE)
    ptr.answer(allow=False)
    await c.wait_for_pointer()
    assert c.status.mode == Mode.AWAKE and "not allowed" in c.status.message
    assert b.inhibitor.active


async def test_session_closed_by_desktop_is_not_restarted():
    ptr = FakePointer()
    c, b, clock, _ = make(pointer=ptr)
    await activate(c)
    ptr.close_externally()
    await run_for(c, clock, 5)
    st = c.status
    assert st.mode == Mode.AWAKE and "stopped outside Nudge" in st.message
    assert ptr.starts == 1 and not ptr.started and b.inhibitor.active


# ------------------------------------------------ review fixes: inhibitor

async def test_lost_inhibit_is_taken_again():
    c, b, clock, _ = make()
    await c.set_mode(Mode.AWAKE)
    b.inhibitor.lose()
    await run_for(c, clock, Controller.INHIBIT_CHECK + 1)
    assert b.inhibitor.active and b.inhibitor.calls.count("inhibit") == 2


async def test_inhibitor_is_refreshed_while_on():
    c, b, clock, _ = make()
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 3)
    assert b.inhibitor.refreshes >= 3


async def test_off_and_on_retries_without_waiting():
    inh = FakeInhibitor(fail=True)
    c, *_ = make(inhibitor=inh)
    await c.set_mode(Mode.AWAKE)
    inh.fail = False
    await c.set_mode(Mode.OFF)
    await c.set_mode(Mode.AWAKE)
    assert inh.active and c.status.message is None


# ---------------------------------------------- review fixes: robustness

@pytest.mark.parametrize("bad", [float("inf"), float("nan"), -5, 30 * 24 * 3600])
async def test_bad_durations_are_rejected(bad):
    c, *_ = make()
    with pytest.raises(ValueError):
        await c.set_mode(Mode.AWAKE, duration=bad)
    assert c.status.mode == Mode.OFF


async def test_settings_dialog_does_not_overwrite_last_mode():
    c, *_ = make(Settings(last_mode="active"))
    stale = Settings(last_mode="active")  # copy taken before the user switched
    await c.set_mode(Mode.AWAKE)
    await c.apply_settings(stale)
    assert c.settings.last_mode == "awake"


async def test_commands_after_shutdown_are_ignored():
    c, b, *_ = make()
    await c.shutdown()
    await c.set_mode(Mode.AWAKE)
    await c.toggle()
    assert not b.inhibitor.active and c.status.mode == Mode.OFF


async def test_quick_double_toggle_ends_off():
    c, b, *_ = make(Settings(last_mode="awake"))
    await asyncio.gather(c.toggle(), c.toggle())
    assert c.status.mode == Mode.OFF and not b.inhibitor.active


async def test_broken_schedule_does_not_break_keep_awake():
    s = Settings()
    s.schedule = Schedule(enabled=True, start="9am")  # bypasses validation
    c, b, clock, _ = make(s)
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 3)
    assert b.inhibitor.active


# ------------------------------------------------------------ turning off by itself

def collect_events(c):
    events = []
    c.on_event(lambda kind, text: events.append((kind, text)))
    return events


async def test_turns_off_after_sleep():
    c, b, clock, _ = make()
    events = collect_events(c)
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 5)
    clock.advance(3600)  # lid closed for an hour
    await c.tick()
    assert c.status.mode == Mode.OFF and not b.inhibitor.active
    assert events[-1][0] == "auto_off" and "asleep" in events[-1][1]


async def test_sleep_setting_off_keeps_it_on_and_rechecks_the_inhibit():
    c, b, clock, _ = make(Settings(off_after_sleep=False))
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 5)
    b.inhibitor.lose()
    clock.advance(3600)
    await c.tick()
    assert c.status.mode == Mode.AWAKE
    assert b.inhibitor.active  # checked straight away after waking, and taken again


async def test_short_gaps_are_not_sleep():
    c, b, clock, _ = make()
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, 300, step=Controller.SLEEP_GAP - 1)
    assert c.status.mode == Mode.AWAKE


async def test_timer_that_ended_during_sleep_reports_the_timer():
    c, b, clock, _ = make()
    events = collect_events(c)
    await c.set_mode(Mode.AWAKE, 600)
    clock.advance(3600)
    await c.tick()
    assert c.status.mode == Mode.OFF
    assert [k for k, _ in events] == ["timer_ended"]


async def test_turns_off_when_battery_gets_low():
    power = FakePower(on_battery=True, percent=50)
    c, b, clock, _ = make(power=power)
    events = collect_events(c)
    await c.set_mode(Mode.AWAKE)
    assert c.status.on_battery is True and c.status.battery_percent == 50
    power.percent = 19
    await run_for(c, clock, Controller.POWER_CHECK)
    assert c.status.mode == Mode.OFF and not b.inhibitor.active
    assert events[-1] == ("auto_off", "Nudge turned off because the battery is at 19%.")


async def test_turning_back_on_while_low_sticks():
    power = FakePower(on_battery=True, percent=10)
    c, b, clock, _ = make(power=power)
    await c.set_mode(Mode.AWAKE)
    assert c.status.mode == Mode.OFF  # it became low on the first check
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, Controller.POWER_CHECK * 3)
    assert c.status.mode == Mode.AWAKE


async def test_low_battery_ignored_when_plugged_in_or_disabled():
    power = FakePower(on_battery=False, percent=5)
    c, b, clock, _ = make(power=power)
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, Controller.POWER_CHECK * 2)
    assert c.status.mode == Mode.AWAKE

    power2 = FakePower(on_battery=True, percent=5)
    c2, *_ = make(Settings(off_on_low_battery=False), power=power2)
    await c2.set_mode(Mode.AWAKE)
    assert c2.status.mode == Mode.AWAKE


async def test_battery_is_polled_not_every_tick_and_errors_are_harmless():
    power = FakePower(on_battery=True, percent=80)
    c, b, clock, _ = make(power=power)
    await c.set_mode(Mode.AWAKE)
    await run_for(c, clock, Controller.POWER_CHECK - 1)
    assert power.calls == 1
    power.fail = True
    await run_for(c, clock, Controller.POWER_CHECK * 2)
    assert c.status.mode == Mode.AWAKE


# ------------------------------------------------------------------- hotkey

async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_hotkey_off_by_default():
    hk = FakeHotkey()
    c, *_ = make(hotkey=hk)
    await c.tick()
    await settle()
    assert hk.binds == [] and c.status.hotkey is None and c.status.hotkey_supported


async def test_hotkey_binds_and_toggles():
    hk = FakeHotkey()
    c, b, *_ = make(Settings(hotkey_enabled=True, hotkey="Ctrl+Alt+K", last_mode="awake"), hotkey=hk)
    await c.tick()
    await settle()
    assert hk.bound == "Ctrl+Alt+K" and c.status.hotkey == "Ctrl+Alt+K"
    hk.press()
    await settle()
    assert c.status.mode == Mode.AWAKE and b.inhibitor.active
    hk.press()
    await settle()
    assert c.status.mode == Mode.OFF
    await c.tick()
    await settle()
    assert hk.binds == ["Ctrl+Alt+K"]  # not rebound every tick


async def test_hotkey_follows_settings():
    hk = FakeHotkey()
    c, *_ = make(Settings(hotkey_enabled=True), hotkey=hk)
    await c.tick()
    await settle()
    await c.apply_settings(Settings(hotkey_enabled=True, hotkey="Ctrl+Shift+F9"))
    await settle()
    assert hk.bound == "Ctrl+Shift+F9"
    await c.apply_settings(Settings(hotkey_enabled=False))
    await settle()
    assert hk.bound is None and c.status.hotkey is None


async def test_hotkey_failure_is_reported_once_and_retried_after_a_change():
    hk = FakeHotkey()
    hk.fail = "Ctrl+Alt+N is already used by another app"
    c, b, clock, _ = make(Settings(hotkey_enabled=True), hotkey=hk)
    events = collect_events(c)
    await run_for(c, clock, 5)
    await settle()
    assert len(hk.binds) == 1
    assert "already used" in c.status.hotkey_error
    assert [k for k, _ in events] == ["notice"]
    hk.fail = None
    await c.apply_settings(Settings(hotkey_enabled=True, hotkey="Ctrl+Alt+M"))
    await settle()
    assert hk.bound == "Ctrl+Alt+M" and c.status.hotkey_error is None


async def test_hotkey_dialog_cancelled_when_disabled_meanwhile():
    hk = FakeHotkey()
    hk.dialog = asyncio.Event()
    c, *_ = make(Settings(hotkey_enabled=True), hotkey=hk)
    await c.tick()
    await settle()
    assert hk.binds == ["Ctrl+Alt+N"] and hk.bound is None  # dialog open
    await c.apply_settings(Settings(hotkey_enabled=False))
    await settle()
    await c.tick()
    await settle()
    assert c._hotkey_task is None and hk.bound is None and c.status.hotkey is None


async def test_hotkey_description_changes_from_the_desktop():
    hk = FakeHotkey()
    c, *_ = make(Settings(hotkey_enabled=True), hotkey=hk)
    await c.tick()
    await settle()
    hk.on_description("Super+F12")
    assert c.status.hotkey == "Super+F12"


async def test_shutdown_unbinds_hotkey():
    hk = FakeHotkey()
    c, *_ = make(Settings(hotkey_enabled=True), hotkey=hk)
    await c.tick()
    await settle()
    await c.shutdown()
    assert hk.bound is None
    hk.callback = lambda: None
