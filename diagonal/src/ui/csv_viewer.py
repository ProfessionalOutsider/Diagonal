import csv
import math
import os
import cairo

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gio, Pango

from protocol.ecu_catalog import snap_csv_crosshair
from ui.pdf_report import CHART_PALETTE, ReportSection, open_report_preview
from utils.units import convert_value_and_unit
from utils.i18n import _t

try:
    from protocol.pid_defs import PID_DEFINITIONS
except Exception:
    PID_DEFINITIONS = {}


class CSVViewerWindow(Adw.Window):
    """Offline-Viewer für aufgezeichnete CSV-Messfahrten mit Fadenkreuz-Toggle, konstanter Wertanzeige, Zeit-Toggle und PDF-Druck."""

    PRINT_MODES = [
        ("both", "Graf + Werteliste"),
        ("chart", "Nur Graf"),
        ("table", "Nur Werteliste"),
    ]
    _CHART_PAD = (36.0, 18.0, 18.0, 32.0)

    def __init__(
        self,
        parent_win,
        csv_path: str | None = None,
        vehicle_info: dict | None = None,
        customer_info: dict | None = None,
        workshop_info: dict | None = None,
        export_dir: str | None = None,
        unit_system: str = "metric",
        default_print_mode: str = "both",
        default_time_unit: str = "s",
    ):
        super().__init__(title=_t("CSV-Messfahrt"), transient_for=parent_win)
        self.set_default_size(940, 640)
        self.parent_win = parent_win
        self.vehicle_info = vehicle_info or {}
        self.customer_info = customer_info or {}
        self.workshop_info = workshop_info or {}
        self.export_dir = export_dir or os.path.expanduser("~/Downloads")
        self.unit_system = unit_system if unit_system in ("metric", "imperial") else "metric"
        self.time_unit = "min" if default_time_unit == "min" else "s"

        self.csv_path = csv_path
        self.series: list[dict] = []
        self.visible_series: dict[str, bool] = {}
        self._hover_px: tuple[float, float] | None = None
        self.crosshair_enabled: bool = True

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()

        open_btn = Gtk.Button()
        open_btn.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label=_t("Öffnen")))
        open_btn.add_css_class("pill")
        open_btn.connect("clicked", self._on_open_clicked)
        hb.pack_start(open_btn)

        time_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        time_box.add_css_class("linked")
        self.sec_btn = Gtk.ToggleButton(label=_t("Sek. (s)"))
        self.min_btn = Gtk.ToggleButton(label=_t("Min. (min)"))
        self.min_btn.set_group(self.sec_btn)
        if self.time_unit == "min":
            self.min_btn.set_active(True)
        else:
            self.sec_btn.set_active(True)
        self.sec_btn.connect("toggled", self._on_time_unit_toggled)
        self.min_btn.connect("toggled", self._on_time_unit_toggled)
        time_box.append(self.sec_btn)
        time_box.append(self.min_btn)
        hb.pack_start(time_box)

        self.crosshair_btn = Gtk.ToggleButton(label=_t("Fadenkreuz"))
        self.crosshair_btn.set_active(True)
        self.crosshair_btn.set_tooltip_text(_t("Fadenkreuz-Overlay im Diagramm ein- oder ausschalten"))
        self.crosshair_btn.connect("toggled", self._on_crosshair_toggled)
        hb.pack_start(self.crosshair_btn)

        self.print_mode_dd = Gtk.DropDown.new_from_strings([_t(lbl) for _k, lbl in self.PRINT_MODES])
        mode_keys = [k for k, _lbl in self.PRINT_MODES]
        self.print_mode_dd.set_selected(mode_keys.index(default_print_mode) if default_print_mode in mode_keys else 0)
        self.print_mode_dd.set_tooltip_text(_t("Darstellung im PDF-Bericht wählen"))
        hb.pack_end(self.print_mode_dd)

        self.pdf_btn = Gtk.Button()
        self.pdf_btn.set_child(Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Bericht (PDF)")))
        self.pdf_btn.add_css_class("pill")
        self.pdf_btn.add_css_class("suggested-action")
        self.pdf_btn.set_sensitive(False)
        self.pdf_btn.connect("clicked", self._on_print_pdf)
        hb.pack_end(self.pdf_btn)

        tv.add_top_bar(hb)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(16)
        outer.set_margin_end(16)

        self.info_lbl = Gtk.Label(label=_t("Keine CSV-Datei geladen."), xalign=0, css_classes=["dim-label"])
        self.info_lbl.set_wrap(False)
        self.info_lbl.set_single_line_mode(True)
        self.info_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        outer.append(self.info_lbl)

        self.legend_box = Gtk.FlowBox()
        self.legend_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.legend_box.set_max_children_per_line(4)
        self.legend_box.set_row_spacing(6)
        self.legend_box.set_column_spacing(10)
        outer.append(self.legend_box)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")
        card.set_vexpand(True)
        self.area = Gtk.DrawingArea()
        self.area.set_vexpand(True)
        self.area.set_hexpand(True)
        self.area.set_content_height(340)
        self.area.set_draw_func(self._draw_chart)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.area.add_controller(motion)

        card.append(self.area)
        outer.append(card)

        # Einzeilige, konstante Wertleiste unten (kein Zeilenumbruch -> kein Springen des Graphen)
        self.crosshair_lbl = Gtk.Label(
            label=_t("Messwerte: Keine Daten geladen"),
            xalign=0,
            css_classes=["caption", "numeric"],
        )
        self.crosshair_lbl.set_wrap(False)
        self.crosshair_lbl.set_single_line_mode(True)
        self.crosshair_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        outer.append(self.crosshair_lbl)

        self.stats_lbl = Gtk.Label(label=_t("Statistik: —"), xalign=0, css_classes=["dim-label", "caption", "numeric"])
        self.stats_lbl.set_wrap(False)
        self.stats_lbl.set_single_line_mode(True)
        self.stats_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        outer.append(self.stats_lbl)

        tv.set_content(outer)
        self.set_content(tv)

        if csv_path and os.path.isfile(csv_path):
            self._load_csv(csv_path)

    def _active_series(self) -> list[dict]:
        return [s for s in self.series if self.visible_series.get(s["key"], True) and len(s["points"]) >= 2]

    def _compute_current_snap(self) -> dict | None:
        if not self.crosshair_enabled or self._hover_px is None:
            return None
        active = self._active_series()
        if not active:
            return None
        w = float(self.area.get_width() or 0)
        h = float(self.area.get_height() or 0)
        if w <= 1.0 or h <= 1.0:
            return None
        pad_l, pad_r, pad_t, pad_b = self._CHART_PAD
        pw = max(w - pad_l - pad_r, 30.0)
        ph = max(h - pad_t - pad_b, 30.0)
        return snap_csv_crosshair(active, self._hover_px[0], self._hover_px[1], pad_l, pad_t, pw, ph)

    def _update_readout(self, snap: dict | None = None):
        active = self._active_series()
        if not active:
            self.crosshair_lbl.set_text(_t("Messwerte: Keine aktiven Kanäle"))
            return
        divisor = 60.0 if self.time_unit == "min" else 1.0
        unit_lbl = "min" if self.time_unit == "min" else "s"

        if snap is not None and self.crosshair_enabled:
            t_snap = snap["t_snap"]
            t_disp = f"{t_snap / divisor:.2f} {unit_lbl}" if self.time_unit == "min" else f"{t_snap:.2f} s"
            parts = [
                f"{it['key']}: {it['value']:.2f}" + (f" {it['unit']}" if it["unit"] else "")
                for it in snap["items"]
            ]
            self.crosshair_lbl.set_text(_t("Fadenkreuz ({0}):   {1}", t_disp, "   |   ".join(parts)))
            return

        # Feste Daueranzeige der letzten Messwerte, solange kein aktives Fadenkreuz über dem Grafen steht
        last_t = max(s["points"][-1][0] for s in active)
        t_disp = f"{last_t / divisor:.2f} {unit_lbl}" if self.time_unit == "min" else f"{last_t:.1f} s"
        parts = [
            f"{s['key']}: {s['points'][-1][1]:.2f}" + (f" {s['unit']}" if s["unit"] else "")
            for s in active
        ]
        joined_vals = "   |   ".join(parts)
        if not self.crosshair_enabled:
            self.crosshair_lbl.set_text(_t("Aktuell (letzter Wert {0}):   {1}", t_disp, joined_vals))
        else:
            self.crosshair_lbl.set_text(_t("Messwerte (Ende {0}):   {1}", t_disp, joined_vals))

    def _on_motion(self, _ctrl, x: float, y: float):
        self._hover_px = (float(x), float(y))
        snap = self._compute_current_snap()
        self._update_readout(snap)
        if self.crosshair_enabled:
            self.area.queue_draw()

    def _on_leave(self, _ctrl):
        self._hover_px = None
        self._update_readout(None)
        self.area.queue_draw()

    def _on_crosshair_toggled(self, btn):
        self.crosshair_enabled = bool(btn.get_active())
        self._update_readout(self._compute_current_snap())
        self.area.queue_draw()

    def _on_time_unit_toggled(self, _btn):
        self.time_unit = "min" if self.min_btn.get_active() else "s"
        self._update_readout(self._compute_current_snap())
        self.area.queue_draw()

    def _on_open_clicked(self, _btn):
        dlg = Gtk.FileDialog(title=_t("CSV-Messfahrt öffnen"))
        if self.export_dir and os.path.isdir(self.export_dir):
            dlg.set_initial_folder(Gio.File.new_for_path(self.export_dir))
        flt = Gtk.FileFilter()
        flt.set_name("CSV-Dateien (*.csv)")
        flt.add_pattern("*.csv")
        dlg.set_default_filter(flt)
        dlg.open(self, None, self._on_open_finish)

    def _on_open_finish(self, dlg, res):
        try:
            gf = dlg.open_finish(res)
            if gf:
                self._load_csv(gf.get_path())
        except GLib.Error:
            pass

    @staticmethod
    def _guess_metric_unit(col_name: str) -> str:
        code = col_name.split("_", 1)[0].strip().upper()
        if code in PID_DEFINITIONS:
            return str(PID_DEFINITIONS[code].get("unit", ""))
        return ""

    def _load_csv(self, path: str):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                sample = f.read(2048)
                f.seek(0)
                delim = ";" if sample.count(";") >= sample.count(",") else ","
                reader = csv.DictReader(f, delimiter=delim)
                cols = [c for c in (reader.fieldnames or []) if c not in ("zeit_s", "timestamp")]
                raw_points: dict[str, list[tuple[float, float]]] = {c: [] for c in cols}
                t_fallback = 0.0
                for row in reader:
                    try:
                        tx = float(str(row.get("zeit_s", "")).replace(",", "."))
                    except ValueError:
                        tx = t_fallback
                        t_fallback += 0.25
                    for c in cols:
                        vraw = str(row.get(c, "")).strip().replace(",", ".")
                        if not vraw:
                            continue
                        try:
                            val = float(vraw)
                        except ValueError:
                            continue
                        raw_points[c].append((tx, val))
        except Exception as exc:
            self.info_lbl.set_text(_t('Fehler beim Lesen: {0}', exc))
            return

        self.csv_path = path
        self.series = []
        self.visible_series = {}
        self._hover_px = None
        for idx, col in enumerate(cols):
            pts_raw = raw_points.get(col) or []
            if not pts_raw:
                continue
            m_unit = self._guess_metric_unit(col)
            conv_pts = []
            disp_unit = m_unit
            for tx, vy in pts_raw:
                cy, du = convert_value_and_unit(vy, m_unit, self.unit_system)
                disp_unit = du
                conv_pts.append((tx, cy if cy is not None else vy))
            ys = [p[1] for p in conv_pts]
            mn, mx = min(ys), max(ys)
            avg = sum(ys) / len(ys)
            rgb = CHART_PALETTE[idx % len(CHART_PALETTE)]
            unit_sfx = f" [{disp_unit}]" if disp_unit else ""
            self.series.append({
                "key": col,
                "name": f"{_t(col)}{unit_sfx}",
                "unit": disp_unit,
                "points": conv_pts,
                "min": mn,
                "max": mx,
                "avg": avg,
                "color": rgb,
                "legend": _t(
                    "{0} — Min {1} • Ø {2} • Max {3}",
                    f"{_t(col)}{unit_sfx}", f"{mn:.1f}", f"{avg:.1f}", f"{mx:.1f}",
                ),
            })
            self.visible_series[col] = True

        self._rebuild_legend()
        unit_label = _t("Imperial") if self.unit_system == "imperial" else _t("Metrisch")
        self.info_lbl.set_text(_t('{0} • {1} Messkanal/-kanäle • Einheiten: {2}', os.path.basename(path), len(self.series), unit_label))
        self._update_readout(None)
        self.pdf_btn.set_sensitive(bool(self.series))
        self.area.queue_draw()

    def _rebuild_legend(self):
        for child in list(self.legend_box):
            self.legend_box.remove(child)
        stats_parts = []
        for s in self.series:
            chk = Gtk.CheckButton(label=s["name"])
            chk.set_active(self.visible_series.get(s["key"], True))
            chk.connect("toggled", self._on_series_toggled, s["key"])
            self.legend_box.append(chk)
            stats_parts.append(_t(
                "{0}: Min {1} / Ø {2} / Max {3}",
                s["name"], f"{s['min']:.1f}", f"{s['avg']:.1f}", f"{s['max']:.1f}",
            ))
        self.stats_lbl.set_text("   |   ".join(stats_parts) if stats_parts else _t("Statistik: —"))

    def _on_series_toggled(self, chk, key):
        self.visible_series[key] = chk.get_active()
        self._update_readout(self._compute_current_snap())
        self.area.queue_draw()

    def _draw_chart(self, area, cr, width, height):
        fg = area.get_color()
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.04)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        active = self._active_series()
        if not active:
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.55)
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_font_size(14)
            cr.move_to(24, height / 2)
            cr.show_text(_t("CSV-Messfahrt auswählen, um Kurven darzustellen."))
            return

        pad_l, pad_r, pad_t, pad_b = self._CHART_PAD
        pw = max(width - pad_l - pad_r, 30.0)
        ph = max(height - pad_t - pad_b, 30.0)

        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.12)
        cr.set_line_width(1.0)
        for i in range(5):
            gy = pad_t + ph * (i / 4.0)
            cr.move_to(pad_l, gy)
            cr.line_to(pad_l + pw, gy)
        cr.stroke()

        all_x = [p[0] for s in active for p in s["points"]]
        x_min, x_max = min(all_x), max(all_x)
        x_span = max(x_max - x_min, 1e-6)

        for s in active:
            pts = s["points"]
            y_min, y_max = s["min"], s["max"]
            y_span = max(y_max - y_min, 1e-6)
            cr.set_source_rgb(*s["color"])
            cr.set_line_width(2.2)
            for idx, (px, py) in enumerate(pts):
                gx = pad_l + ((px - x_min) / x_span) * pw
                gy = pad_t + ph - ((py - y_min) / y_span) * ph
                if idx == 0:
                    cr.move_to(gx, gy)
                else:
                    cr.line_to(gx, gy)
            cr.stroke()

        divisor = 60.0 if self.time_unit == "min" else 1.0
        unit_lbl = "min" if self.time_unit == "min" else "s"
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.65)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(11)
        for step in range(5):
            frac = step / 4.0
            tx_val = (x_min + x_span * frac) / divisor
            gx = pad_l + pw * frac
            lbl = f"{tx_val:.1f} {unit_lbl}"
            cr.move_to(min(gx, width - 58), height - 10)
            cr.show_text(lbl)

        # Interaktives Fadenkreuz (Crosshair) — reines Zeichen ohne Widget-Textmutation
        if self.crosshair_enabled and self._hover_px is not None:
            snap = snap_csv_crosshair(active, self._hover_px[0], self._hover_px[1], pad_l, pad_t, pw, ph)
            if snap is not None:
                t_snap = snap["t_snap"]
                gx_snap = snap["gx_snap"]
                hy = snap["hy"]

                cr.save()
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.45)
                cr.set_line_width(1.0)
                cr.set_dash([4.0, 4.0])
                cr.move_to(gx_snap, pad_t)
                cr.line_to(gx_snap, pad_t + ph)
                cr.move_to(pad_l, hy)
                cr.line_to(pad_l + pw, hy)
                cr.stroke()
                cr.set_dash([])
                cr.restore()

                snap_rows: list[tuple[tuple[float, float, float], str]] = []
                for it in snap["items"]:
                    cr.save()
                    cr.set_source_rgb(*it["color"])
                    cr.arc(it["gx"], it["gy"], 4.5, 0.0, 2.0 * math.pi)
                    cr.fill()
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.9)
                    cr.set_line_width(1.4)
                    cr.arc(it["gx"], it["gy"], 4.5, 0.0, 2.0 * math.pi)
                    cr.stroke()
                    cr.restore()

                    txt_val = f"{it['key']}: {it['value']:.2f}" + (f" {it['unit']}" if it["unit"] else "")
                    snap_rows.append((it["color"], txt_val))

                t_disp = f"{t_snap / divisor:.2f} {unit_lbl}" if self.time_unit == "min" else f"{t_snap:.2f} s"

                # Kompakte schwebende Wertbox im Diagramm (gegenüber der Mausseite)
                lines_cnt = 1 + min(len(snap_rows), 6)
                box_w = 210.0
                box_h = 14.0 + lines_cnt * 16.0
                place_left = gx_snap > (pad_l + pw * 0.55)
                bx = pad_l + 8.0 if place_left else max(pad_l + 8.0, pad_l + pw - box_w - 8.0)
                by = pad_t + 8.0

                cr.save()
                cr.set_source_rgba(0.10, 0.11, 0.14, 0.86)
                cr.rectangle(bx, by, box_w, box_h)
                cr.fill()
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.22)
                cr.set_line_width(1.0)
                cr.rectangle(bx, by, box_w, box_h)
                cr.stroke()

                cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                cr.set_font_size(11)
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.96)
                cr.move_to(bx + 8.0, by + 17.0)
                cr.show_text(_t('Zeit: {0}', t_disp))

                cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
                for r_idx, (col_rgb, label_txt) in enumerate(snap_rows[:6]):
                    ry = by + 33.0 + r_idx * 16.0
                    cr.set_source_rgb(*col_rgb)
                    cr.rectangle(bx + 8.0, ry - 7.5, 8.0, 8.0)
                    cr.fill()
                    cr.set_source_rgba(0.95, 0.96, 0.98, 0.95)
                    cr.move_to(bx + 21.0, ry)
                    cr.show_text(label_txt[:28])
                cr.restore()

    def _on_print_pdf(self, _btn):
        active = [s for s in self.series if self.visible_series.get(s["key"], True)]
        if not active:
            return
        mode = self.PRINT_MODES[self.print_mode_dd.get_selected()][0]
        is_min = self.time_unit == "min"
        sections = []
        if mode in ("both", "chart"):
            sections.append(ReportSection(
                _t("Messfahrt-Kurvenverlauf (normiert)"),
                chart_series={
                    "x_label": _t("Messzeit (min)") if is_min else _t("Messzeit (s)"),
                    "time_unit": self.time_unit,
                    "series": active,
                },
            ))
        if mode in ("both", "table"):
            summary_rows = [
                (s["name"], _t(
                    "Min {0}  •  Ø {1}  •  Max {2}  ({3} Punkte)",
                    f"{s['min']:.2f}", f"{s['avg']:.2f}", f"{s['max']:.2f}", str(len(s["points"])),
                ))
                for s in active
            ]
            sections.append(ReportSection(_t("Messwerte-Statistik & Werteliste"), rows=summary_rows))
            ref_pts = active[0]["points"]
            step = max(1, len(ref_pts) // 30)
            sample_rows = []
            for idx in range(0, len(ref_pts), step):
                t_val = ref_pts[idx][0]
                t_txt = f"{t_val / 60.0:.2f} min" if is_min else f"{t_val:.1f} s"
                vals_txt = "  |  ".join(
                    f"{s['name']}: {s['points'][min(idx, len(s['points']) - 1)][1]:.1f}"
                    for s in active
                )
                sample_rows.append((t_txt, vals_txt))
            if sample_rows:
                sections.append(ReportSection(_t("Aufgezeichnete Messpunkte (Auszug)"), rows=sample_rows))

        open_report_preview(
            self,
            title=_t("Diagonal Messfahrt-Auswertung"),
            subtitle=os.path.basename(self.csv_path or "CSV-Messfahrt"),
            vehicle_info=self.vehicle_info,
            customer_info=self.customer_info,
            workshop_info=self.workshop_info,
            sections=sections,
            filename_prefix="Messfahrt",
            show_vehicle_card=bool(self.vehicle_info),
            export_dir=self.export_dir,
        )
