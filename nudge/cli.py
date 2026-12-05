"""Command line: start the app, or control the running instance.

  nudge                     start the app (tray, or a window if there is no tray)
  nudge run [--headless]    same; --headless runs without any UI
  nudge on [awake|active]   turn on (default: the last mode used)
  nudge off
  nudge toggle
  nudge for 45m [awake|active]
  nudge status [--json]
  nudge diagnose            show which backends would be used here, and why
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time

from nudge import APP_NAME, __version__, ipc
from nudge.core.scheduler import format_duration, parse_duration

MODES = ("awake", "active")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nudge", description=f"{APP_NAME}: keep your computer awake and active.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="log debug output")
    sub = p.add_subparsers(dest="command")

    run = sub.add_parser("run", help="start the app (the default)")
    run.add_argument("--headless", action="store_true", help="no tray or window; control it with the CLI")
    run.add_argument("--minimized", action="store_true", help="start in the tray without opening the window")

    on = sub.add_parser("on", help="turn on")
    on.add_argument("mode", nargs="?", choices=MODES, help="default: the last mode you used")
    sub.add_parser("off", help="turn off")
    sub.add_parser("toggle", help="turn on or off")
    f = sub.add_parser("for", help="turn on for a while, e.g. `nudge for 45m`")
    f.add_argument("duration", help="45m, 2h, 1h30m, or a number of minutes")
    f.add_argument("mode", nargs="?", choices=MODES)
    st = sub.add_parser("status", help="show the current state")
    st.add_argument("--json", action="store_true")
    sub.add_parser("diagnose", help="show which backends work on this system")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cmd = args.command or "run"

    if cmd == "run":
        if getattr(args, "headless", False):
            return asyncio.run(run_headless())
        from nudge.ui.app import run_gui  # noqa: PLC0415 - Qt only when needed

        return run_gui(minimized=getattr(args, "minimized", False))
    if cmd == "diagnose":
        return asyncio.run(diagnose())

    if cmd == "on":
        request = {"cmd": "set_mode", "mode": args.mode or "", "seconds": 0}
    elif cmd == "off":
        request = {"cmd": "set_mode", "mode": "off", "seconds": 0}
    elif cmd == "toggle":
        request = {"cmd": "toggle"}
    elif cmd == "for":
        try:
            seconds = parse_duration(args.duration)
        except ValueError as e:
            print(f"nudge: {e}", file=sys.stderr)
            return 2
        request = {"cmd": "set_mode", "mode": args.mode or "", "seconds": seconds}
    else:
        request = {"cmd": "status"}

    try:
        reply = asyncio.run(ipc.send(request))
    except ipc.NotRunning:
        print("Nudge is not running. Start it from your app menu or with `nudge` "
              "(or `nudge run --headless` without a UI).", file=sys.stderr)
        return 3
    if not reply.get("ok"):
        print(f"nudge: {reply.get('error')}", file=sys.stderr)
        return 1
    status = reply["status"]
    if getattr(args, "json", False):
        print(json.dumps(status, indent=2))
    else:
        print(describe_status(status))
    return 0


def describe_status(s: dict) -> str:
    labels = {"off": "Off", "awake": "Keep awake", "active": "Keep awake + Stay active"}
    lines = [labels[s["mode"]]]
    if s.get("paused"):
        lines[0] += f" (paused: {s['paused']})"
    elif s["effective"] != s["mode"]:
        lines[0] += f" (running as: {labels[s['effective']]})"
    if s.get("until"):
        lines.append(f"Turns off in {format_duration(s['until'] - time.time())}")
    if s["mode"] == "active" and s.get("nudges"):
        lines.append(f"Nudges so far: {s['nudges']}")
    if s.get("message"):
        lines.append(s["message"])
    return "\n".join(lines)


async def run_headless() -> int:
    from nudge.core.service import Service  # noqa: PLC0415

    service = Service()
    try:
        controller = await service.start()
    except ipc.AlreadyRunning:
        print("Nudge is already running.", file=sys.stderr)
        return 1
    controller.on_event(lambda kind, text: logging.info("%s", text))
    controller.subscribe(lambda st: logging.info("state: %s / %s%s", st.mode.value, st.effective.value,
                                                 f" - {st.message}" if st.message else ""))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await stop.wait()
    await service.stop()
    return 0


async def diagnose() -> int:
    from nudge.backends.detect import detect  # noqa: PLC0415
    from nudge.core import config  # noqa: PLC0415

    settings = config.load()
    backends = await detect(settings.portal_restore_token)
    for note in backends.notes or []:
        print(note)
    for r in backends.report or []:
        print(f"\n{r.role}: {r.chosen or 'NOT AVAILABLE'}")
        for c in r.candidates:
            print(f"  {'✓' if c.available else '✗'} {c.name}: {c.detail}")
    print(f"\nConfig: {config.config_path()}")
    await backends.close()
    return 0
