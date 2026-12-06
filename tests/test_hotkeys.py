import pytest

from nudge.core.config import Settings
from nudge.core.hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    parse_hotkey,
    to_portal_trigger,
    to_win32,
)


@pytest.mark.parametrize("text, canonical", [
    ("Ctrl+Alt+N", "Ctrl+Alt+N"),
    ("alt+ctrl+n", "Ctrl+Alt+N"),
    ("Meta+Shift+F12", "Shift+Meta+F12"),
    ("Super+1", "Meta+1"),
    (" Ctrl + F9 ", "Ctrl+F9"),
])
def test_parse_normalizes(text, canonical):
    assert parse_hotkey(text).text == canonical


@pytest.mark.parametrize("text", ["", "N", "Shift+N", "Ctrl+", "Ctrl+Hyper+N", "Ctrl+Alt+Space",
                                  "Ctrl+F25", "Ctrl+Alt+NN", None, 5])
def test_parse_rejects(text):
    with pytest.raises(ValueError):
        parse_hotkey(text)


def test_portal_trigger():
    assert to_portal_trigger(parse_hotkey("Ctrl+Alt+N")) == "CTRL+ALT+n"
    assert to_portal_trigger(parse_hotkey("Meta+Shift+F3")) == "SHIFT+LOGO+F3"


def test_win32_codes():
    assert to_win32(parse_hotkey("Ctrl+Alt+N")) == (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, ord("N"))
    assert to_win32(parse_hotkey("Shift+Meta+5")) == (MOD_NOREPEAT | MOD_SHIFT | MOD_WIN, ord("5"))
    assert to_win32(parse_hotkey("Ctrl+F1"))[1] == 0x70
    assert to_win32(parse_hotkey("Ctrl+F24"))[1] == 0x87


def test_settings_validate_v02_fields():
    s = Settings(hotkey="alt+ctrl+k", low_battery_percent=2, off_after_sleep="yes")
    s.validate()
    assert s.hotkey == "Ctrl+Alt+K"
    assert s.low_battery_percent == 5
    assert s.off_after_sleep is True  # wrong type -> default
    bad = Settings(hotkey="Shift+K", low_battery_percent="x")
    bad.validate()
    assert bad.hotkey == "Ctrl+Alt+N" and bad.low_battery_percent == 20
