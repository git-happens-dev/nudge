"""Start on login: autostart .desktop file, Background portal (Flatpak) or the
Windows Run registry key."""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import sys
from pathlib import Path

from nudge import APP_ID, APP_NAME

log = logging.getLogger(__name__)


def launch_command() -> list[str]:
    """The command that starts this installation of Nudge, minimized to the tray."""
    if getattr(sys, "frozen", False):  # PyInstaller
        return [sys.executable, "run", "--minimized"]
    if sys.platform == "win32":
        # Never the console launcher: its window would open at login, and
        # closing it would kill Nudge.
        gui = shutil.which("nudge-gui")
        if gui:
            return [gui, "--minimized"]
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.exists():
            return [str(pythonw), "-m", "nudge", "run", "--minimized"]
    exe = shutil.which("nudge")
    if exe:
        return [exe, "run", "--minimized"]
    return [sys.executable, "-m", "nudge", "run", "--minimized"]


def _desktop_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / f"{APP_ID}.desktop"


def _set_desktop_file(enabled: bool) -> None:
    path = _desktop_file()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        f"Exec={shlex.join(launch_command())}\n"
        f"Icon={APP_ID}\n"
        "X-GNOME-Autostart-enabled=true\n"
        "NoDisplay=true\n",
        encoding="utf-8",
    )


async def _set_flatpak_portal(enabled: bool) -> None:
    from dbus_next import Variant  # noqa: PLC0415
    from dbus_next.aio import MessageBus  # noqa: PLC0415

    from nudge.backends.dbus_util import portal_request  # noqa: PLC0415

    bus = await MessageBus().connect()
    try:
        code, res = await portal_request(
            bus, "org.freedesktop.portal.Background", "RequestBackground", "s", [""],
            {
                "reason": Variant("s", "Start Nudge when you log in"),
                "autostart": Variant("b", enabled),
                "commandline": Variant("as", ["nudge", "run", "--minimized"]),
            },
            timeout=120,
        )
        if code != 0 or (enabled and not res.get("autostart")):
            raise PermissionError("start on login was not allowed")
    finally:
        bus.disconnect()


def _set_windows_registry(enabled: bool) -> None:
    import winreg  # noqa: PLC0415

    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                         0, winreg.KEY_SET_VALUE)
    with key:
        if enabled:
            cmd = " ".join(f'"{p}"' if " " in p else p for p in launch_command())
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


async def set_autostart(enabled: bool) -> None:
    """Enable or disable start on login. Raises on failure."""
    if sys.platform == "win32":
        _set_windows_registry(enabled)
    elif os.path.exists("/.flatpak-info"):
        await _set_flatpak_portal(enabled)
    else:
        _set_desktop_file(enabled)
