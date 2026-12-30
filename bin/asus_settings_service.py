#!/usr/bin/python3
"""System D-Bus service behind the ZenBook Settings window."""

from __future__ import annotations

import logging
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path

from asus_settings_core import InvalidRequest, SettingsCore
from asus_settings_follower import restore_automatic_fan
from asus_settings_hardware import Hardware, HardwareError
from asus_settings_idle import KeyWatcher, keyboard_nodes
from asus_settings_store import SettingsStore
from asus_telemetry import observed_daemon, report_feature
from gi.repository import Gio, GLib

_logger = logging.getLogger("asus_settings_service")

BUS_NAME = "org.github.ventura8.AsusZenBook"
OBJECT_PATH = "/org/github/ventura8/AsusZenBook"
ACTION_ID = "org.github.ventura8.AsusZenBook.change-settings"
TICK_SECONDS = 2
DEVICE_ROOT = Path("/dev/input")

INTROSPECTION = f"""
<node>
  <interface name="{BUS_NAME}">
    <method name="GetState"><arg type="a{{sv}}" direction="out"/></method>
    <method name="SetFanMode"><arg type="s" direction="in"/></method>
    <method name="SetFanCurve">
      <arg type="b" direction="in"/><arg type="a{{si}}" direction="in"/>
    </method>
    <method name="SetFanPercent">
      <arg type="b" direction="in"/><arg type="i" direction="in"/>
    </method>
    <method name="SetBatteryLimit"><arg type="i" direction="in"/></method>
    <method name="SetFullCharge"><arg type="b" direction="in"/></method>
    <method name="SetKeyboardBacklight"><arg type="i" direction="in"/></method>
    <method name="SetKeyboardTimeout"><arg type="i" direction="in"/></method>
    <method name="SetScreenpad"><arg type="i" direction="in"/></method>
  </interface>
</node>
"""

STATE_TYPES = {
    "fan_modes": "as",
    "fan_mode": "s",
    "temperature": "d",
    "fan_rpm": "i",
    "cpu": "a{sv}",
    "gpus": "aa{sv}",
    "curve": "a{si}",
    "curve_enabled": "b",
    "fan_percent": "i",
    "fan_percent_enabled": "b",
    "battery_limit": "i",
    "full_charge": "b",
    "battery_health": "i",
    "battery_cycles": "i",
    "keyboard": "i",
    "keyboard_max": "i",
    "keyboard_timeout": "i",
    "screenpad": "i",
}

READING_TYPES = {
    "name": "s",
    "asleep": "b",
    "shared_sensor": "b",
    "temperature": "d",
    "load": "i",
    "clock": "i",
    "power": "d",
    "memory_used": "i",
    "memory_total": "i",
}

# Fixed telemetry names; requested values are never reported.
FEATURES = {
    "SetFanMode": "fan-mode",
    "SetFanCurve": "fan-curve",
    "SetFanPercent": "fan-percent",
    "SetBatteryLimit": "battery-limit",
    "SetFullCharge": "battery-full-charge",
    "SetKeyboardBacklight": "keyboard-backlight",
    "SetKeyboardTimeout": "keyboard-timeout",
    "SetScreenpad": "screenpad-level",
}


def state_variant(state: dict[str, object]) -> GLib.Variant:
    """Pack the state dictionary with fixed value types."""
    readings = {
        "cpu": _packed(state["cpu"], READING_TYPES),
        "gpus": [_packed(gpu, READING_TYPES) for gpu in state["gpus"]],
    }
    return GLib.Variant("(a{sv})", (_packed({**state, **readings}, STATE_TYPES),))


def _packed(values: dict[str, object], types: dict[str, str]) -> dict[str, GLib.Variant]:
    return {name: GLib.Variant(types[name], value) for name, value in values.items()}


def is_authorized(connection: Gio.DBusConnection, sender: str) -> bool:
    """Ask polkit whether the calling session may change hardware settings."""
    subject = ("system-bus-name", {"name": GLib.Variant("s", sender)})
    try:
        reply = connection.call_sync(
            "org.freedesktop.PolicyKit1",
            "/org/freedesktop/PolicyKit1/Authority",
            "org.freedesktop.PolicyKit1.Authority",
            "CheckAuthorization",
            GLib.Variant("((sa{sv})sa{ss}us)", (subject, ACTION_ID, {}, 0, "")),
            GLib.VariantType("((bba{ss}))"),
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
    except GLib.Error:
        _logger.warning("Authorization service did not answer; request refused.")
        return False
    return bool(reply.unpack()[0][0])


class SettingsService:
    """Expose SettingsCore on the bus and keep its timer running."""

    def __init__(self, core: SettingsCore, connection: Gio.DBusConnection) -> None:
        self.core = core
        self.connection = connection
        self.loop = GLib.MainLoop()
        self._timer = 0
        self._exit_status = 0
        self._keys = KeyWatcher(
            lambda: keyboard_nodes(core.hardware.sysfs_class, DEVICE_ROOT),
            self._watch_keys,
            GLib.source_remove,
            self._on_key,
        )
        self._methods: dict[str, Callable[..., None]] = {
            "SetFanMode": core.set_fan_mode,
            "SetFanCurve": core.set_fan_curve,
            "SetFanPercent": core.set_fan_percent,
            "SetBatteryLimit": core.set_battery_limit,
            "SetFullCharge": core.set_full_charge,
            "SetKeyboardBacklight": core.set_keyboard_backlight,
            "SetKeyboardTimeout": core.set_keyboard_timeout,
            "SetScreenpad": core.set_screenpad,
        }

    def run(self) -> int:
        """Serve until SIGTERM or until the bus name is lost."""
        interface = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION).interfaces[0]
        self.connection.register_object(OBJECT_PATH, interface, self._on_call, None, None)
        self._watch_sleep()
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self._on_signal)
        self.core.start()
        self._sync_timer()
        name = Gio.bus_own_name_on_connection(self.connection, BUS_NAME, Gio.BusNameOwnerFlags.NONE, None, self._on_name_lost)
        try:
            self.loop.run()
        finally:
            Gio.bus_unown_name(name)
            self._keys.close()
            self.core.stop()
        return self._exit_status

    def quit(self, status: int) -> None:
        """Leave the loop; ``run`` then restores the fan and returns *status*."""
        self._exit_status = status
        self.loop.quit()

    def _on_signal(self, _number: int, _frame: object) -> None:
        self.quit(0)

    def _on_name_lost(self, _connection: Gio.DBusConnection, _name: str) -> None:
        _logger.error("The settings bus name is not available.")
        self.quit(1)

    # Timer and sleep ---------------------------------------------------------

    @staticmethod
    def _watch_keys(descriptor: int, ready: Callable[[int], bool]) -> int:
        conditions = GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR
        return GLib.io_add_watch(descriptor, GLib.PRIORITY_DEFAULT, conditions, lambda *_event: ready(descriptor))

    def _on_key(self) -> None:
        try:
            self.core.keyboard.wake()
        except HardwareError:
            _logger.warning("The keyboard backlight could not be restored.", exc_info=True)

    def _sync_timer(self) -> None:
        self._keys.refresh(bool(self.core.keyboard.timeout))
        if self.core.needs_ticks and not self._timer:
            self._timer = GLib.timeout_add_seconds(TICK_SECONDS, self._on_tick)

    def _on_tick(self) -> bool:
        try:
            self.core.tick()
        except (HardwareError, OSError):
            _logger.warning("A periodic settings update failed.", exc_info=True)
        self._keys.refresh(bool(self.core.keyboard.timeout))
        if self.core.needs_ticks:
            return GLib.SOURCE_CONTINUE
        self._timer = 0
        return GLib.SOURCE_REMOVE

    def _watch_sleep(self) -> None:
        self.connection.signal_subscribe(
            "org.freedesktop.login1",
            "org.freedesktop.login1.Manager",
            "PrepareForSleep",
            "/org/freedesktop/login1",
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_sleep,
        )

    def _on_sleep(self, *signal_arguments: object) -> None:
        parameters = signal_arguments[5]
        going_down = isinstance(parameters, GLib.Variant) and parameters.unpack()[0]
        try:
            if going_down:
                self.core.suspend()
            else:
                self.core.resume()
        except (HardwareError, OSError):
            _logger.warning("The fan could not be handed over for sleep.", exc_info=True)
        self._sync_timer()

    # Requests ----------------------------------------------------------------

    def _on_call(self, *call: object) -> None:
        connection, sender, _path, _interface, method, parameters, invocation = call
        if method == "GetState":
            invocation.return_value(state_variant(self.core.state()))
            return
        if not is_authorized(connection, sender):
            invocation.return_dbus_error(f"{BUS_NAME}.Error.Denied", "not authorized")
            return
        self._change(method, parameters.unpack(), invocation)

    def _change(self, method: str, arguments: tuple, invocation: Gio.DBusMethodInvocation) -> None:
        started = time.monotonic()
        outcome = "success"
        try:
            self._methods[method](*arguments)
        except InvalidRequest as error:
            outcome = "unavailable"
            invocation.return_dbus_error(f"{BUS_NAME}.Error.Invalid", str(error))
        except (HardwareError, OSError) as error:
            outcome = "failed"
            _logger.warning("A requested setting was not applied.", exc_info=True)
            invocation.return_dbus_error(f"{BUS_NAME}.Error.Failed", str(error))
        else:
            invocation.return_value(None)
        report_feature(FEATURES[method], outcome, started)
        self._sync_timer()


@observed_daemon("settings")
def serve() -> int:
    """Connect to the system bus and run the service."""
    connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    return SettingsService(SettingsCore(Hardware(), SettingsStore()), connection).run()


def main() -> int:
    """Run the service, or undo a leftover full-speed override."""
    if sys.argv[1:] == ["--restore-auto"]:
        restore_automatic_fan(Hardware())
        return 0
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
