import ctypes

from nudge import ipc
from nudge.backends import windows
from nudge.backends.base import Backends, Probe
from nudge.backends.detect import choose, session_info
from nudge.core.config import Settings
from nudge.core.controller import Controller
from tests.fakes import FakeClock, FakeInhibitor, FakePointer


def controller():
    b = Backends(inhibitor=FakeInhibitor(), pointer=FakePointer())
    return Controller(b, Settings(last_mode="awake"), clock=FakeClock())


async def test_handler_set_mode_and_status():
    c = controller()
    h = ipc.make_handler(c)
    r = await h({"cmd": "set_mode", "mode": "", "seconds": 0})  # "" = last mode
    assert r["ok"] and r["status"]["mode"] == "awake"
    r = await h({"cmd": "set_mode", "mode": "active", "seconds": 600})
    assert r["status"]["mode"] == "active" and r["status"]["until"] is not None
    assert (await h({"cmd": "status"}))["status"]["inhibiting"] is True
    assert (await h({"cmd": "toggle"}))["status"]["mode"] == "off"


async def test_handler_rejects_bad_input():
    h = ipc.make_handler(controller())
    assert not (await h({"cmd": "set_mode", "mode": "turbo"}))["ok"]
    assert not (await h({"cmd": "dance"}))["ok"]


async def test_handler_show_calls_back():
    shown = []
    h = ipc.make_handler(controller(), show=lambda: shown.append(1))
    await h({"cmd": "show"})
    assert shown == [1]


class _B:
    def __init__(self, name, ok, boom=False):
        self.name, self.ok, self.boom, self.probed = name, ok, boom, False

    async def probe(self):
        self.probed = True
        if self.boom:
            raise RuntimeError("kaboom")
        return Probe(self.ok, "detail")


async def test_choose_takes_first_available_and_explains_rest():
    a, b, c = _B("a", False), _B("b", True), _B("c", True)
    chosen, report = await choose("role", [("x", "ruled out"), a, b, c])
    assert chosen is b and report.chosen == "b"
    assert [(k.name, k.available) for k in report.candidates] == [
        ("x", False), ("a", False), ("b", True), ("c", False)]
    assert not c.probed  # no need to probe once something works


async def test_choose_survives_crashing_probe():
    chosen, report = await choose("role", [_B("a", True, boom=True)])
    assert chosen is None and "kaboom" in report.candidates[0].detail


def test_session_info():
    assert session_info({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"})[:3] == ("wayland", True, True)
    assert session_info({"DISPLAY": ":0"})[:3] == ("x11", True, False)
    assert session_info({})[0] == "unknown"


def test_win32_input_struct_matches_windows_abi():
    # sizeof(INPUT) must be 40 on 64-bit and 28 on 32-bit or SendInput rejects it.
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(windows.INPUT) == expected
