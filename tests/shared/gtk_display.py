"""A virtual display with a real pointer and keyboard for GTK tests."""

import os
import shutil
import subprocess
import time

SIZE = (1000, 1700)
WAIT_SECONDS = 10


def missing_tools():
    """Names of programs or libraries this computer lacks for window tests."""
    missing = [tool for tool in ("Xvfb", "xdotool", "dbus-daemon") if shutil.which(tool) is None]
    probe = "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')"
    if subprocess.run(["python3", "-c", probe], check=False, stderr=subprocess.DEVNULL, timeout=20).returncode:
        missing.append("libadwaita")
    return missing


def _start_server():
    command = ["Xvfb", "-displayfd", "1", "-screen", "0", f"{SIZE[0]}x{SIZE[1]}x24", "-nolisten", "tcp"]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def start_display():
    """Start Xvfb before GTK is loaded, because GTK keeps the first display it opens."""
    server = _start_server()
    os.environ.update(
        DISPLAY=f":{server.stdout.readline().strip()}",
        GDK_BACKEND="x11",
        GSK_RENDERER="cairo",
        GTK_A11Y="none",
        GSETTINGS_BACKEND="memory",
        ADW_DISABLE_PORTAL="1",
        LANGUAGE="en",
        LC_MESSAGES="C.UTF-8",
    )
    os.environ.pop("WAYLAND_DISPLAY", None)
    return server


def pointer(*arguments):
    """Drive the mouse or the keyboard like a person at the computer."""
    command = ["xdotool", *(str(argument) for argument in arguments)]
    subprocess.run(command, check=True, timeout=10, stdout=subprocess.DEVNULL)


def _children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


class Screen:
    """Find widgets by their visible text and use them with the pointer."""

    def __init__(self, gtk, glib, window):
        self._gtk = gtk
        self._context = glib.MainContext.default()
        self.window = window

    def spin(self, seconds=0.0):
        """Let the window handle events for a moment."""
        deadline = time.monotonic() + seconds
        while self._context.pending() or time.monotonic() < deadline:
            if not self._context.iteration(False):
                time.sleep(0.005)

    def wait(self, condition, message):
        """Run the window until something becomes true."""
        deadline = time.monotonic() + WAIT_SECONDS
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out: {message}")
            self.spin(0.02)

    def widgets(self, kind, below=None):
        """Every mapped widget of one kind."""
        pending, found = [below or self.window], []
        while pending:
            widget = pending.pop(0)
            if isinstance(widget, kind) and widget.get_mapped():
                found.append(widget)
            pending.extend(_children(widget))
        return found

    def texts(self):
        """All text a person can read right now."""
        return [label.get_text() for label in self.widgets(self._gtk.Label)]

    def with_text(self, kind, text):
        """The widget of one kind that contains a label with this text."""
        for label in self.widgets(self._gtk.Label):
            if label.get_text() == text and label.get_ancestor(kind) is not None:
                return label.get_ancestor(kind)
        raise AssertionError(f"no {kind.__name__} shows {text!r}; visible: {self.texts()}")

    def point(self, widget, share_x=0.5, share_y=0.5):
        """Screen position of a place inside a widget."""
        _found, bounds = widget.compute_bounds(self.window)
        offset_x, offset_y = self.window.get_surface_transform()
        left = bounds.get_x() + bounds.get_width() * share_x + offset_x
        return round(left), round(bounds.get_y() + bounds.get_height() * share_y + offset_y)

    def click(self, widget, share_x=0.5):
        """Press and release the primary button on a widget."""
        self.spin(0.05)
        pointer("mousemove", *self.point(widget, share_x))
        self.spin(0.05)
        pointer("click", 1)
        self.spin(0.05)

    def drag(self, start, end):
        """Drag from one screen position to another in small steps."""
        pointer("mousemove", *start)
        self.spin(0.05)
        pointer("mousedown", 1)
        for step in range(1, 11):
            place = (start[axis] + (end[axis] - start[axis]) * step // 10 for axis in (0, 1))
            pointer("mousemove", *place)
            self.spin(0.01)
        pointer("mouseup", 1)
        self.spin(0.05)
