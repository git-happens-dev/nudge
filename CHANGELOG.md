# Changelog

All notable changes to Nudge are listed here. Versions follow
[semantic versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-08

### Added
- Turns itself off after the computer has been asleep (lid closed or
  suspended), so it doesn't keep a laptop awake in a bag once it wakes up.
  On by default; can be switched off in Settings.
- Turns itself off when the battery drops to a set level (20% by default),
  using UPower on Linux and GetSystemPowerStatus on Windows.
- Optional global keyboard shortcut (Ctrl+Alt+N suggested) to turn Nudge on
  or off: the GlobalShortcuts portal on GNOME 48+ and KDE Plasma 6, where the
  desktop confirms the keys, and RegisterHotKey on Windows.
- Diagnostics shows the battery and shortcut backends.
- Automated tests on Linux and Windows for every change (GitHub Actions).
- README section on how Nudge is made (AI disclosure).

### Changed
- Outside Flatpak, Nudge registers its app ID with xdg-desktop-portal, so
  desktop dialogs name it and remember its permissions. GNOME may ask once
  more for the Stay active permission after updating.
- Stay active is described as keeping apps that time out on inactivity from
  marking you idle; "teams" and "slack" removed from the search keywords.

## [0.1.0] - 2026-12-06

First release.

### Added
- Keep awake: no screen lock, no dimming, no automatic suspend, through the
  XDG Inhibit portal, with GNOME SessionManager, freedesktop ScreenSaver,
  X11 and systemd-logind fallbacks.
- Stay active: 1 px pointer moves that cancel out, only while you're idle,
  through the XDG RemoteDesktop portal (permission asked once), XTest on X11
  and SendInput on Windows.
- Timers (30 min, 1 h, 2 h) with a large countdown, and working hours.
- Tray icon, or a window on desktops without a tray.
- Command line: `nudge on`, `off`, `for 45m`, `status`, `diagnose`.
- Diagnostics panel showing which backends were chosen and why.

[Unreleased]: https://github.com/git-happens-dev/nudge/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/git-happens-dev/nudge/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/git-happens-dev/nudge/releases/tag/v0.1.0
