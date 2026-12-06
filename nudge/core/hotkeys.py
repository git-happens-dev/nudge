"""Keyboard shortcut text: parse "Ctrl+Alt+N" and convert it for each platform.

The settings store shortcuts in Qt's portable text form (what QKeySequence
produces), e.g. "Ctrl+Alt+N", "Ctrl+Shift+F9", "Meta+Alt+1".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Canonical modifier names, in the order they are written.
MODIFIERS = ("Ctrl", "Alt", "Shift", "Meta")
_ALIASES = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift",
            "meta": "Meta", "super": "Meta", "win": "Meta", "logo": "Meta"}


@dataclass(frozen=True)
class Hotkey:
    modifiers: frozenset[str]
    key: str  # "A".."Z", "0".."9" or "F1".."F24"

    @property
    def text(self) -> str:
        mods = [m for m in MODIFIERS if m in self.modifiers]
        return "+".join([*mods, self.key])


def parse_hotkey(text: str) -> Hotkey:
    """Parse "Ctrl+Alt+N". Needs Ctrl, Alt or Meta, plus a letter, digit or F-key."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty shortcut")
    parts = [p.strip() for p in text.split("+")]
    if any(not p for p in parts):
        raise ValueError(f"not a shortcut: {text!r}")
    *mod_parts, key = parts
    mods = set()
    for p in mod_parts:
        name = _ALIASES.get(p.lower())
        if name is None:
            raise ValueError(f"unknown modifier {p!r} in {text!r}")
        mods.add(name)
    key = key.upper()
    if not (re.fullmatch(r"[A-Z0-9]", key) or re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", key)):
        raise ValueError(f"use a letter, digit or F1–F24 as the key, not {key!r}")
    if not mods & {"Ctrl", "Alt", "Meta"}:
        raise ValueError("the shortcut needs Ctrl, Alt or Super, so it doesn't clash with typing")
    return Hotkey(frozenset(mods), key)


def to_portal_trigger(hotkey: Hotkey) -> str:
    """XDG shortcuts-spec form for the GlobalShortcuts portal, e.g. "CTRL+ALT+n"."""
    names = {"Ctrl": "CTRL", "Alt": "ALT", "Shift": "SHIFT", "Meta": "LOGO"}
    mods = [names[m] for m in MODIFIERS if m in hotkey.modifiers]
    key = hotkey.key.lower() if len(hotkey.key) == 1 else hotkey.key  # keysym names
    return "+".join([*mods, key])


MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000


def to_win32(hotkey: Hotkey) -> tuple[int, int]:
    """(modifiers, virtual-key code) for RegisterHotKey."""
    flags = {"Ctrl": MOD_CONTROL, "Alt": MOD_ALT, "Shift": MOD_SHIFT, "Meta": MOD_WIN}
    mods = MOD_NOREPEAT
    for m in hotkey.modifiers:
        mods |= flags[m]
    if len(hotkey.key) == 1:
        vk = ord(hotkey.key)  # VK codes for A-Z and 0-9 equal their ASCII codes
    else:
        vk = 0x70 + int(hotkey.key[1:]) - 1  # VK_F1 = 0x70
    return mods, vk
