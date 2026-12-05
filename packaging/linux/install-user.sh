#!/bin/sh
# For pip/pipx installs: register the .desktop file and icon for the current user,
# so Nudge shows up in the app menu and Wayland/portals know its app id.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
data=${XDG_DATA_HOME:-$HOME/.local/share}
install -Dm644 "$here/io.github.git_happens_dev.nudge.desktop" "$data/applications/io.github.git_happens_dev.nudge.desktop"
install -Dm644 "$root/nudge/resources/icons/nudge.svg" "$data/icons/hicolor/scalable/apps/io.github.git_happens_dev.nudge.svg"
command -v update-desktop-database >/dev/null && update-desktop-database "$data/applications" || true
echo "Installed Nudge desktop entry to $data"
