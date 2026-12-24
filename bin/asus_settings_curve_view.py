"""Interactive graph of the stepped fan curve."""

from collections.abc import Callable

from asus_settings_curve_model import CurveModel
from asus_settings_gtk import Adw, Gdk, Graphene, Gsk, Gtk, Pango
from asus_settings_widgets import level_name

LOWEST, HIGHEST = 30, 100
GRID_STEP = 10
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 18, 18, 30
HANDLE = 9
NAME_INSET = 14
GRAB_DISTANCE = 28


def _accent() -> Gdk.RGBA:
    manager = Adw.StyleManager.get_default()
    if hasattr(manager, "get_accent_color_rgba"):
        return manager.get_accent_color_rgba()
    color = Gdk.RGBA()
    color.parse("#3584e4")
    return color


def _faded(color: Gdk.RGBA, alpha: float) -> Gdk.RGBA:
    faded = color.copy()
    faded.alpha = color.alpha * alpha
    return faded


def _rectangle(left: float, top: float, width: float, height: float) -> Graphene.Rect:
    return Graphene.Rect().init(left, top, max(0, width), max(0, height))


class CurveView(Gtk.Widget):
    """Draw the staircase and let the pointer drag each step sideways."""

    __gtype_name__ = "AsusCurveView"

    def __init__(self, model: CurveModel, on_moved: Callable[[], None]) -> None:
        super().__init__(height_request=230, hexpand=True, accessible_role=Gtk.AccessibleRole.IMG)
        self._model = model
        self._on_moved = on_moved
        self._temperature: float | None = None
        self._dragged: str | None = None
        self._grab_x = 0.0
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.add_controller(motion)

    def set_temperature(self, temperature: float | None) -> None:
        """Move the live marker."""
        self._temperature = temperature
        self.queue_draw()

    # Geometry ----------------------------------------------------------------

    def x_for(self, temperature: float) -> float:
        """Horizontal position of a temperature."""
        share = (min(max(temperature, LOWEST), HIGHEST) - LOWEST) / (HIGHEST - LOWEST)
        return MARGIN_X + share * (self.get_width() - 2 * MARGIN_X)

    def temperature_at(self, position: float) -> float:
        """Temperature below a horizontal position."""
        width = max(1, self.get_width() - 2 * MARGIN_X)
        return LOWEST + (position - MARGIN_X) / width * (HIGHEST - LOWEST)

    def _bottom(self) -> float:
        return self.get_height() - MARGIN_BOTTOM

    def y_for(self, level: str) -> float:
        """Vertical position of a level; stronger cooling is higher."""
        levels = self._model.available
        share = (levels.index(level) + 1) / len(levels)
        return self._bottom() - share * (self._bottom() - MARGIN_TOP)

    def _step_near(self, left: float, top: float) -> str | None:
        """The step whose handle is closest, if close enough to grab."""
        distances = {
            level: max(abs(self.x_for(self._model.start(level)) - left), abs(self.y_for(level) - top))
            for level in self._model.enabled[1:]
        }
        nearest = min(distances, key=distances.__getitem__, default=None)
        return nearest if nearest and distances[nearest] <= GRAB_DISTANCE else None

    # Pointer -----------------------------------------------------------------

    def _on_motion(self, _controller: Gtk.EventController, left: float, top: float) -> None:
        self.set_cursor_from_name("ew-resize" if self._step_near(left, top) else None)

    def _on_drag_begin(self, gesture: Gtk.GestureDrag, left: float, top: float) -> None:
        self._dragged = self._step_near(left, top)
        if self._dragged is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._grab_x = self.x_for(self._model.start(self._dragged))

    def _on_drag_update(self, _gesture: Gtk.GestureDrag, offset: float, _offset_y: float) -> None:
        if self._dragged is not None:
            self._model.move(self._dragged, self.temperature_at(self._grab_x + offset))
            self.queue_draw()
            self._on_moved()

    def _on_drag_end(self, *_event: object) -> None:
        self._dragged = None
        self.queue_draw()

    # Drawing -----------------------------------------------------------------

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        """Draw grid, staircase, live marker and handles, back to front."""
        text = self.get_color()
        self._draw_grid(snapshot, text)
        self._draw_stairs(snapshot, _accent())
        self._draw_names(snapshot, text)
        self._draw_temperature(snapshot, text)
        self._draw_handles(snapshot, _accent())

    def _draw_grid(self, snapshot: Gtk.Snapshot, text: Gdk.RGBA) -> None:
        for temperature in range(LOWEST, HIGHEST + 1, GRID_STEP):
            left = self.x_for(temperature)
            line = _rectangle(left, MARGIN_TOP, 1, self._bottom() - MARGIN_TOP)
            snapshot.append_color(_faded(text, 0.08), line)
            layout = self._label(f"{temperature}°")
            position = left - layout.get_pixel_size()[0] / 2, self._bottom() + 8
            self._draw_label(snapshot, layout, position, _faded(text, 0.6))

    def _label(self, text: str) -> Pango.Layout:
        layout = self.create_pango_layout(text)
        layout.set_attributes(Pango.AttrList.from_string("0 -1 scale 0.8"))
        return layout

    @staticmethod
    def _draw_label(
        snapshot: Gtk.Snapshot, layout: Pango.Layout, position: tuple[float, float], color: Gdk.RGBA
    ) -> None:
        snapshot.save()
        snapshot.translate(Graphene.Point().init(*position))
        snapshot.append_layout(layout, color)
        snapshot.restore()

    def _draw_names(self, snapshot: Gtk.Snapshot, text: Gdk.RGBA) -> None:
        # Below each step line, where the fill gives the text a calm background.
        enabled = self._model.enabled
        ends = [self._model.start(level) for level in enabled[1:]] + [HIGHEST]
        for level, end in zip(enabled, ends, strict=True):
            layout = self._label(level_name(level))
            left = self.x_for(self._model.start(level)) + NAME_INSET
            if left + layout.get_pixel_size()[0] <= self.x_for(end):
                self._draw_label(snapshot, layout, (left, self.y_for(level) + 6), text)

    def _draw_stairs(self, snapshot: Gtk.Snapshot, accent: Gdk.RGBA) -> None:
        enabled = self._model.enabled
        ends = [self._model.start(level) for level in enabled[1:]] + [HIGHEST]
        previous_top = None
        for level, end in zip(enabled, ends, strict=True):
            left, top = self.x_for(self._model.start(level)), self.y_for(level)
            width = self.x_for(end) - left
            snapshot.append_color(_faded(accent, 0.22), _rectangle(left, top, width, self._bottom() - top))
            snapshot.append_color(accent, _rectangle(left, top - 1.5, width, 3))
            if previous_top is not None:
                riser = _rectangle(left - 1.5, top - 1.5, 3, previous_top - top + 3)
                snapshot.append_color(accent, riser)
            previous_top = top

    def _draw_temperature(self, snapshot: Gtk.Snapshot, text: Gdk.RGBA) -> None:
        if self._temperature is None:
            return
        left = self.x_for(self._temperature)
        marker = _rectangle(left - 1, MARGIN_TOP - 8, 2, self._bottom() - MARGIN_TOP + 8)
        snapshot.append_color(_faded(text, 0.7), marker)

    def _draw_handles(self, snapshot: Gtk.Snapshot, accent: Gdk.RGBA) -> None:
        white = Gdk.RGBA(red=1, green=1, blue=1, alpha=1)
        for level in self._model.enabled[1:]:
            center = self.x_for(self._model.start(level)), self.y_for(level)
            radius = HANDLE + 2 if level == self._dragged else HANDLE
            self._draw_disc(snapshot, center, radius, accent)
            self._draw_disc(snapshot, center, radius - 3, white)

    @staticmethod
    def _draw_disc(snapshot: Gtk.Snapshot, center: tuple[float, float], radius: float, color: Gdk.RGBA) -> None:
        bounds = _rectangle(center[0] - radius, center[1] - radius, 2 * radius, 2 * radius)
        shape = Gsk.RoundedRect()
        shape.init_from_rect(bounds, radius)
        snapshot.push_rounded_clip(shape)
        snapshot.append_color(color, bounds)
        snapshot.pop()
