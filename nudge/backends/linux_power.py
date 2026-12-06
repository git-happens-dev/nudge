"""Battery state from UPower (system bus; Flatpak needs --system-talk-name=org.freedesktop.UPower)."""

from __future__ import annotations

from dbus_next.aio import MessageBus

from nudge.backends.base import BackendError, PowerMonitor, PowerState, Probe
from nudge.backends.dbus_util import connect, get_property, name_has_owner

UPOWER = "org.freedesktop.UPower"
UPOWER_PATH = "/org/freedesktop/UPower"
DEVICE_IFACE = "org.freedesktop.UPower.Device"
DISPLAY_DEVICE = "/org/freedesktop/UPower/devices/DisplayDevice"


class UPowerMonitor(PowerMonitor):
    name = "UPower"

    def __init__(self) -> None:
        self._bus: MessageBus | None = None

    async def _get_bus(self) -> MessageBus:
        if self._bus is None or not self._bus.connected:
            from dbus_next import BusType  # noqa: PLC0415

            self._bus = await connect(BusType.SYSTEM, timeout=3)
        return self._bus

    async def probe(self) -> Probe:
        try:
            bus = await self._get_bus()
            if not await name_has_owner(bus, UPOWER):
                return Probe(False, "UPower is not running")
            present = bool(await get_property(bus, UPOWER, DISPLAY_DEVICE, DEVICE_IFACE, "IsPresent"))
        except BackendError as e:
            await self.close()
            return Probe(False, str(e))
        if not present:
            await self.close()
            return Probe(False, "no battery")
        return Probe(True, "battery level from UPower")

    async def state(self) -> PowerState:
        bus = await self._get_bus()
        on_battery = bool(await get_property(bus, UPOWER, UPOWER_PATH, UPOWER, "OnBattery"))
        percent = float(await get_property(bus, UPOWER, DISPLAY_DEVICE, DEVICE_IFACE, "Percentage"))
        return PowerState(on_battery, percent)

    async def close(self) -> None:
        bus, self._bus = self._bus, None
        if bus is not None:
            bus.disconnect()
