# Nudge

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/git.happens.dev)

Keep your computer awake while you need it: no screen lock, no dimming, no sleep.
Optionally, **Stay active** makes tiny pointer moves while you're away, so apps that time out on inactivity don't mark you idle.
It works on modern Linux (GNOME and KDE on Wayland, and X11) and on Windows 10/11.
It needs no root access and no `/dev/uinput` setup.

On Wayland, Nudge goes through the official desktop APIs (XDG portals). That's why it
works where xdotool-style jigglers don't.

| Mode | What it does |
|---|---|
| **Off** | Normal behaviour. |
| **Keep awake** | No screen lock, no dimming, no automatic suspend. |
| **Keep awake + Stay active** | Also moves the pointer 1 px right and back every 60 s (by default only once you've been idle for 50 s), so apps that time out on inactivity see activity. The cursor ends where it started. |

## Install

### Easiest on Linux: the Flatpak file

Download `nudge-<version>-x86_64.flatpak` from the
[latest release](https://github.com/git-happens-dev/nudge/releases/latest) and open it:
Fedora's Software app shows an Install button. Or from a terminal:

```sh
flatpak install --user nudge-0.2.0-x86_64.flatpak
```

The first install also downloads the KDE runtime from Flathub. The file doesn't update
itself: install the new file when a new version comes out.

### Fedora (GNOME)

```sh
sudo dnf install pipx gnome-shell-extension-appindicator
pipx install /path/to/Nudge
/path/to/Nudge/packaging/linux/install-user.sh   # app menu entry + icon
```

GNOME has no tray by default. To get a tray icon, enable **AppIndicator and KStatusNotifierItem Support** in the
Extensions app, then log out and back in. Without the extension, Nudge opens a normal window
with the same controls instead.

### Ubuntu

```sh
sudo apt install pipx
pipx install /path/to/Nudge
/path/to/Nudge/packaging/linux/install-user.sh
```

Ubuntu already ships the AppIndicator extension.

### Debian (GNOME)

```sh
sudo apt install pipx gnome-shell-extension-appindicator
pipx install /path/to/Nudge
/path/to/Nudge/packaging/linux/install-user.sh
```

On X11 sessions Qt also needs `libxcb-cursor0` (`sudo apt install libxcb-cursor0`).

### Build the Flatpak yourself

```sh
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.flatpak.Builder org.kde.Sdk//6.11 io.qt.PySide.BaseApp//6.11
flatpak run org.flatpak.Builder --user --install --force-clean build-dir \
    packaging/flatpak/io.github.git_happens_dev.nudge.yml
flatpak run io.github.git_happens_dev.nudge
```

The command line works the same way: `flatpak run io.github.git_happens_dev.nudge status`.

### Windows 10/11

Build a standalone folder with `Nudge.exe` (tray app) and `nudge-cli.exe` (command line).
Run this in PowerShell from the repo root:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
```

Or run it from source:

```powershell
py -m pip install .
nudge
```

The tray app writes its log to `%LOCALAPPDATA%\Nudge\nudge.log`.

## Use

- **Tray:** left-click turns it on or off, using the mode you used last. Right-click opens the menu:
  - the three modes,
  - "Turn on: For 30 min / 1 h / 2 h / Until I stop",
  - Settings, Diagnostics and Quit.
- **No tray:** the window has the same controls. Closing the window quits Nudge.
- **Command line** (talks to the running app):

```sh
nudge                 # start the app
nudge on [awake|active]
nudge off
nudge for 45m [awake|active]   # also 2h, 1h30m, 90s, or plain minutes
nudge status [--json]
nudge diagnose        # which backends work here, and why
nudge run --headless  # no UI at all; control it with the commands above
```

**Settings:**
- nudge interval
- only nudge when idle, and the idle threshold
- active hours and days (schedule)
- start on login
- turn on at start
- turn off after the computer has been asleep (on by default)
- turn off when the battery drops to a set level (20% by default)
- a keyboard shortcut to turn Nudge on or off (off by default). On Linux the
  desktop owns the shortcut: Nudge suggests Ctrl+Alt+N, and GNOME (48+) or
  KDE Plasma (6+) asks you to confirm it once. Change it later with
  **Change…** in Settings or in the system keyboard settings.

They are saved in `~/.config/nudge/config.json`, or `%APPDATA%\Nudge\config.json` on Windows.
The log is in `~/.local/state/nudge/nudge.log` (`%LOCALAPPDATA%\Nudge\nudge.log` on Windows).

### What to expect on GNOME Wayland

- The first time you choose **Stay active**, GNOME asks whether to allow remote
  interaction. Nudge asks it to remember the answer, so you're asked only once.
- While Stay active is on, GNOME shows its remote-control indicator in the top bar. You can
  end the session there. Nudge then falls back to Keep awake and says so.
- If you decline the permission, Nudge also falls back to Keep awake and says why.
  To try again, choose Stay active from the menu.
- While the permission dialog is open, everything else keeps working: Off, timers and Quit
  close the request.

## How it works

| | Linux | Windows |
|---|---|---|
| Keep awake | Inhibit portal, then `org.gnome.SessionManager`, then `org.freedesktop.ScreenSaver`. On plain X11 window managers: X screen saver reset plus a systemd-logind inhibitor. Last resort: logind alone (blocks suspend, not blanking). | `SetThreadExecutionState` |
| Stay active | Wayland: RemoteDesktop portal, `NotifyPointerMotion(+1,0)` then `(-1,0)`. X11: XTest relative motion first (no permission dialog), the portal second. | `SendInput` |
| Idle time | `org.gnome.Mutter.IdleMonitor`, then `ScreenSaver.GetSessionIdleTime` (not on KDE Wayland), then XScreenSaver on X11 | `GetLastInputInfo` |
| Battery | UPower | `GetSystemPowerStatus` |
| Keyboard shortcut | GlobalShortcuts portal | `RegisterHotKey` |
| Sleep detection | A jump of more than 90 s in the wall clock between two once-a-second checks | same |

**Diagnostics** (tray menu, window, or `nudge diagnose`) shows which backend was picked
for each role and why each of the others was skipped.

Everything Nudge holds is released when it quits. It is also released if Nudge crashes or
is killed:
- **Linux:** the inhibit request and the remote desktop session belong to Nudge's D-Bus
  connection, and the session bus drops them when that connection closes.
- **Windows:** the execution state belongs to a thread, and Windows resets it when the
  thread ends.

## Develop

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
.venv/bin/python -m nudge -v
```

Layout:

- `nudge/core/` holds the state machine (`controller.py`), the timers and schedule
  (`scheduler.py`), settings (`config.py`), and the asyncio thread the UI hands work to
  (`runner.py`, `service.py`).
- `nudge/backends/` holds the platform implementations behind the interfaces in
  `base.py`: `IdleInhibitor`, `PointerMover`, `IdleMonitor`, `PowerMonitor` and
  `HotkeyBackend`.
- `nudge/ui/` holds the PySide6 tray, window and dialogs.
- `nudge/ipc.py` is the single-instance control channel: D-Bus on Linux, a named pipe on
  Windows.
- `tests/` tests the controller, scheduler, config, IPC handler and backend selection
  against fake backends.

The app ID is `io.github.git_happens_dev.nudge`; Flathub requires it to match the GitHub
repository. The PyPI distribution is called `nudge-awake` because `nudge` is taken there; the
command and the Python package are still `nudge`.

## How Nudge is made

Most of Nudge's code, documentation, icons and packaging were written with an AI
assistant (Claude, by Anthropic) under my direction. I test and maintain it myself.

## Support

Nudge is free. If it saves your day, you can [buy me a coffee](https://buymeacoffee.com/git.happens.dev). Thank you!

## License

MIT. See [LICENSE](LICENSE).
