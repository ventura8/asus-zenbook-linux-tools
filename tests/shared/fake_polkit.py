"""Stand-in for polkitd, which CI containers do not run.

Usage: fake_polkit.py ANSWER_FILE. The file holds "yes", "no" or "error".
"""

import sys
from pathlib import Path

from gi.repository import Gio, GLib

NAME = "org.freedesktop.PolicyKit1"
INTERFACE = f"{NAME}.Authority"
XML = f"""
<node><interface name="{INTERFACE}"><method name="CheckAuthorization">
  <arg type="(sa{{sv}})" direction="in"/><arg type="s" direction="in"/><arg type="a{{ss}}" direction="in"/>
  <arg type="u" direction="in"/><arg type="s" direction="in"/><arg type="(bba{{ss}})" direction="out"/>
</method></interface></node>
"""


def main():
    """Answer until the bus goes away."""
    answer = Path(sys.argv[1])

    def on_call(*call):
        action, invocation = call[5].unpack()[1], call[6]
        verdict = answer.read_text(encoding="utf-8")
        if verdict == "error" or action != "org.github.ventura8.AsusZenBook.change-settings":
            invocation.return_dbus_error(f"{NAME}.Error.Failed", "no answer")
            return
        invocation.return_value(GLib.Variant("((bba{ss}))", ((verdict == "yes", False, {}),)))

    connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    interface = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
    connection.register_object("/org/freedesktop/PolicyKit1/Authority", interface, on_call, None, None)
    Gio.bus_own_name_on_connection(connection, NAME, Gio.BusNameOwnerFlags.NONE, None, None)
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
