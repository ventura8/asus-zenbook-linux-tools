"""Asynchronous client for the ZenBook settings service."""

from collections.abc import Callable

from asus_settings_gtk import Gio, GLib

BUS_NAME = "org.github.ventura8.AsusZenBook"
OBJECT_PATH = "/org/github/ventura8/AsusZenBook"
TIMEOUT_MS = 10000


class SettingsClient:
    """Never blocks the window; every answer arrives through a callback."""

    def __init__(self) -> None:
        self._connection = None

    def _call(self, method: str, arguments, done: Callable[[object], None], start: bool) -> None:
        def finished(connection, result) -> None:
            try:
                reply = connection.call_finish(result)
            except GLib.Error:
                done(None)
                return
            done(reply.unpack())

        try:
            if self._connection is None or self._connection.is_closed():
                self._connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error:
            done(None)
            return
        self._connection.call(
            BUS_NAME,
            OBJECT_PATH,
            BUS_NAME,
            method,
            arguments,
            None,
            Gio.DBusCallFlags.NONE if start else Gio.DBusCallFlags.NO_AUTO_START,
            TIMEOUT_MS,
            None,
            finished,
        )

    def fetch(self, done: Callable[[dict | None], None], start: bool = False) -> None:
        """Deliver the current state, or None when the service is away.

        ``start`` lets the bus start a stopped service first.
        """
        self._call("GetState", None, lambda reply: done(reply[0] if reply else None), start)

    def change(self, method: str, arguments, done: Callable[[bool], None]) -> None:
        """Request a change; ``done`` learns whether it was applied."""
        self._call(method, arguments, lambda reply: done(reply is not None), True)
