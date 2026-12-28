#!/usr/bin/python3
"""ZenBook Settings: the window behind the MyASUS key."""

import sys
from pathlib import Path

from asus_i18n import gettext_message
from asus_settings_client import SettingsClient
from asus_settings_curve_page import CurvePage
from asus_settings_gtk import Adw, Gio, GLib, Gtk
from asus_settings_pages import BatteryGroup, CoolingGroup, KeyboardGroup, ScreenpadGroup

APP_ID = "org.github.ventura8.AsusZenBookSettings"
ICON_NAME = "asus-zenbook-linux-tools"
REFRESH_SECONDS = 2


class SettingsWindow(Adw.ApplicationWindow):
    """Show the service state, refreshed while the window is open."""

    __gtype_name__ = "AsusSettingsWindow"

    def __init__(self, application: Adw.Application, client: SettingsClient) -> None:
        title = gettext_message("ASUS ZenBook Settings")
        super().__init__(application=application, title=title, default_width=560, default_height=760)
        self.set_size_request(360, 320)
        self._client = client
        self._pending = 0
        cooling = CoolingGroup(self.change, lambda: self.navigation.push(self.curve))
        self.groups = (cooling, BatteryGroup(self.change), KeyboardGroup(self.change), ScreenpadGroup(self.change))
        self.curve = CurvePage(self._on_curve_saved)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.navigation = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.navigation)
        self._build(title)
        self.connect_service()
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._on_timer)
        self.connect("close-request", self._on_close)

    def _build(self, title: str) -> None:
        page = Adw.PreferencesPage()
        for group in self.groups:
            page.add(group)
        page.add(self._system_group())
        self.stack.add_named(Adw.Spinner() if hasattr(Adw, "Spinner") else Gtk.Spinner(spinning=True), "loading")
        self.stack.add_named(page, "settings")
        self.stack.add_named(
            Adw.StatusPage(
                icon_name="dialog-warning-symbolic",
                title=gettext_message("Settings are unavailable"),
                description=gettext_message("The ASUS settings service is not running."),
            ),
            "unavailable",
        )
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.navigation.add(Adw.NavigationPage(title=title, child=toolbar, tag="main"))
        self.set_content(self.toasts)

    def _system_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        row = Adw.ActionRow(
            title=gettext_message("System Settings"),
            subtitle=gettext_message("Displays, sound, network and everything else"),
            activatable=True,
        )
        row.add_prefix(Gtk.Image(icon_name="preferences-system-symbolic"))
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        row.connect("activated", self._on_system_settings)
        group.add(row)
        return group

    # State -------------------------------------------------------------------

    def connect_service(self) -> None:
        """Ask for the state and let the bus start a stopped service.

        Only opening the window does this. The timer must not, or a service
        stopped by an administrator or an uninstall would come straight back.
        """
        if self.stack.get_visible_child_name() == "unavailable":
            self.stack.set_visible_child_name("loading")
        self._client.fetch(self.show_state, start=True)

    def refresh(self) -> None:
        """Ask the service for its state."""
        self._client.fetch(self.show_state)

    def show_state(self, state: dict | None) -> None:
        """Update every group, or explain that the service is away."""
        if self._pending:
            return
        if state is None:
            self.navigation.pop_to_tag("main")
            self.stack.set_visible_child_name("unavailable")
            return
        for group in self.groups:
            group.show_state(state)
        self.curve.show_state(state)
        self.stack.set_visible_child_name("settings")

    def change(self, method: str, arguments: GLib.Variant) -> None:
        """Send one change; older state must not overwrite it meanwhile."""
        self._pending += 1
        self._client.change(method, arguments, self._on_changed)

    def _on_changed(self, applied: bool) -> None:
        self._pending -= 1
        if not self.get_visible():
            self.close()
            return
        if not applied:
            self.toast(gettext_message("The change could not be applied."))
        self.refresh()

    def toast(self, message: str) -> None:
        """Show a short message."""
        self.toasts.add_toast(Adw.Toast(title=message, timeout=4))

    def _on_curve_saved(self, curve: dict[str, int]) -> None:
        cooling = self.groups[0]
        cooling.send_curve(cooling.curve_row.switch.get_active(), curve)

    # Events ------------------------------------------------------------------

    def _on_timer(self) -> bool:
        if self.get_application() is None:
            return GLib.SOURCE_REMOVE
        # A starting service would answer this with "not running".
        if self.stack.get_visible_child_name() != "loading":
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def _on_close(self, _window: Gtk.Window) -> bool:
        self.curve.flush()
        self.set_visible(False)
        # Stay hidden until the service has answered, or the change is lost.
        return bool(self._pending)

    def _on_system_settings(self, _row: Adw.ActionRow) -> None:
        helper = Path(__file__).resolve().parent / "asus-control-center.sh"
        try:
            process = Gio.Subprocess.new([str(helper), "--system-settings"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.toast(gettext_message("System Settings could not be opened."))
            return
        process.wait_check_async(None, self._on_system_settings_done)

    def _on_system_settings_done(self, process: Gio.Subprocess, result: Gio.AsyncResult) -> None:
        try:
            process.wait_check_finish(result)
        except GLib.Error:
            self.toast(gettext_message("System Settings could not be opened."))


class SettingsApp(Adw.Application):
    """Single-instance application: a second launch focuses the open window."""

    __gtype_name__ = "AsusSettingsApp"

    def __init__(self, client: SettingsClient) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._client = client

    def do_activate(self) -> None:
        """Open the window, or bring the existing one forward."""
        window = self.get_active_window()
        if window is None:
            window = SettingsWindow(self, self._client)
        else:
            window.connect_service()
        window.present()


def main() -> int:
    """Run the application, or only check that its libraries load."""
    if "--check" in sys.argv[1:]:
        return 0
    Gtk.Window.set_default_icon_name(ICON_NAME)
    return SettingsApp(SettingsClient()).run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
