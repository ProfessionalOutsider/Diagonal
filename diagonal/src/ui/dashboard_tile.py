import math
import cairo

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk, Pango

from utils.units import convert_value_and_unit, format_pid_value
from utils.i18n import _t

DASHBOARD_PRESETS = {
    "Standard-Werkstatt": ["RV", "0C", "05", "0D"],
    "Temperatur-Check": ["05", "0F", "5C", "46"],
    "Gemisch & Last": ["0C", "04", "0B", "10", "06", "07"],
}


def cairo_rounded_rect(cr, x: float, y: float, w: float, h: float, r: float):
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


class DashboardTile(Gtk.Box):
    def __init__(self, pid_code, pid_def, on_remove, unit_system: str = "metric"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pid_code = pid_code
        self.pid_def = pid_def
        self.unit_system = unit_system
        self.current_val = None
        self.live_data: list[float] = []
        self._has_received = False

        self.add_css_class("card")
        self.set_margin_top(4)
        self.set_margin_bottom(4)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_top(10)
        header.set_margin_start(14)
        header.set_margin_end(10)

        title = Gtk.Label(label=_t(pid_def["name"]), xalign=0, css_classes=["title-4"])
        title.set_ellipsize(Pango.EllipsizeMode.END)
        header.append(title)

        remove_btn = Gtk.Button(icon_name="window-close-symbolic")
        remove_btn.add_css_class("flat")
        remove_btn.set_tooltip_text(_t("Kachel entfernen"))
        remove_btn.set_halign(Gtk.Align.END)
        remove_btn.set_hexpand(True)
        remove_btn.connect("clicked", lambda _b: on_remove(self))
        header.append(remove_btn)
        self.append(header)

        self.drawing_area = Gtk.DrawingArea()
        self.drawing_area.set_content_width(280)
        self.drawing_area.set_content_height(138)
        self.drawing_area.set_hexpand(True)
        self.drawing_area.set_draw_func(self.draw_graph)
        self.drawing_area.set_margin_bottom(12)
        self.drawing_area.set_margin_start(12)
        self.drawing_area.set_margin_end(12)
        self.append(self.drawing_area)

    def set_unit_system(self, unit_system: str):
        self.unit_system = unit_system if unit_system in ("metric", "imperial") else "metric"
        self.drawing_area.queue_draw()

    def add_value(self, val):
        self._has_received = True
        self.current_val = val
        if val is not None:
            self.live_data.append(float(val))
            if len(self.live_data) > 45:
                self.live_data.pop(0)
        self.drawing_area.queue_draw()
        return False

    def reset(self):
        self.current_val = None
        self.live_data = []
        self._has_received = False
        self.drawing_area.queue_draw()

    def draw_graph(self, area, cr, width, height):
        color = area.get_color()
        cr.save()
        cairo_rounded_rect(cr, 0, 0, width, height, 10.0)
        cr.clip()

        cr.set_source_rgba(color.red, color.green, color.blue, 0.045)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        metric_unit = self.pid_def.get("unit", "")
        disp_series = [
            convert_value_and_unit(v, metric_unit, self.unit_system)[0]
            for v in self.live_data
        ]

        if len(disp_series) < 2:
            cr.set_source_rgba(color.red, color.green, color.blue, 0.55)
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_font_size(13.5)
            cr.move_to(12, height / 2)
            if not self._has_received:
                msg = _t("Bereit (Start drücken)")
            elif self.current_val is None and not self.live_data:
                msg = _t("Nicht unterstützt (N/A)")
            else:
                msg = _t("Warte auf Daten…")
            cr.show_text(msg)
            cr.restore()
            return

        max_val = max(disp_series)
        min_val = min(disp_series)
        avg_val = sum(disp_series) / len(disp_series)

        pad_top = 38
        pad_bottom = 24
        usable_h = max(height - pad_top - pad_bottom, 12)

        cr.set_source_rgba(color.red, color.green, color.blue, 0.09)
        cr.set_line_width(1.0)
        for ratio in (0.0, 0.5, 1.0):
            gy = pad_top + usable_h * ratio
            cr.move_to(0, gy)
            cr.line_to(width, gy)
        cr.stroke()

        span = max_val - min_val
        pts = []
        if span < 1e-6:
            mid_y = pad_top + usable_h * 0.5
            for i in range(len(disp_series)):
                pts.append(((i / (len(disp_series) - 1)) * width, mid_y))
        else:
            margin = span * 0.14
            lo = min_val - margin
            val_range = span + 2.0 * margin
            for i, val in enumerate(disp_series):
                x = (i / (len(disp_series) - 1)) * width
                y = pad_top + usable_h - ((val - lo) / val_range) * usable_h
                pts.append((x, y))

        grad = cairo.LinearGradient(0, pad_top, 0, pad_top + usable_h)
        grad.add_color_stop_rgba(0.0, 1.0, 0.42, 0.21, 0.22)
        grad.add_color_stop_rgba(1.0, 1.0, 0.42, 0.21, 0.01)
        cr.set_source(grad)
        cr.move_to(pts[0][0], pad_top + usable_h)
        for x, y in pts:
            cr.line_to(x, y)
        cr.line_to(pts[-1][0], pad_top + usable_h)
        cr.close_path()
        cr.fill()

        cr.set_source_rgb(1.0, 0.42, 0.21)
        cr.set_line_width(2.4)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        for i, (x, y) in enumerate(pts):
            if i == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()

        cr.set_source_rgba(color.red, color.green, color.blue, 0.95)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(22)
        cr.move_to(12, 26)
        cr.show_text(format_pid_value(self.current_val, metric_unit, self.unit_system))

        cr.set_source_rgba(color.red, color.green, color.blue, 0.52)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(11)
        cr.move_to(12, height - 6)
        cr.show_text(_t(
            "Min {0}  •  Ø {1}  •  Max {2}",
            f"{min_val:.1f}", f"{avg_val:.1f}", f"{max_val:.1f}",
        ))
        cr.restore()
