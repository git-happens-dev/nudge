"""Smoke tests that need real Win32 (run on the Windows CI runner)."""

import sys

import pytest

from nudge.backends.base import BackendError

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


async def test_power_probe_and_state():
    from nudge.backends.windows import WindowsPower

    p = WindowsPower()
    probe = await p.probe()
    if probe.available:  # CI runners usually have no battery
        st = await p.state()
        assert st.percent is None or 0 <= st.percent <= 100
    else:
        assert probe.detail == "no battery"


async def test_hotkey_thread_starts_and_stops():
    from nudge.backends.windows import WindowsHotkey

    hk = WindowsHotkey()
    try:
        text = await hk.bind("Ctrl+Alt+Shift+F23", lambda: None)
    except BackendError as e:
        pytest.skip(f"no interactive desktop for hotkeys here: {e}")
    assert text == "Ctrl+Alt+Shift+F23"
    thread = hk._thread
    await hk.unbind()
    assert not thread.is_alive()
    await hk.unbind()  # twice is harmless
