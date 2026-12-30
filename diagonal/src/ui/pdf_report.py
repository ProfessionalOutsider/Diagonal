import datetime
import html
import os
import re
import cairo

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Adw, GLib, Gio, Pango, PangoCairo


A4_W = 595.28
A4_H = 841.89
MARGIN_L = 44.0
MARGIN_R = 44.0
MARGIN_T = 40.0
MARGIN_B = 42.0
CONTENT_W = A4_W - MARGIN_L - MARGIN_R

CHART_PALETTE = [
    (0.95, 0.38, 0.16),
    (0.11, 0.44, 0.85),
    (0.15, 0.64, 0.41),
    (0.57, 0.25, 0.67),
    (0.76, 0.49, 0.00),
    (0.00, 0.56, 0.64),
]


from protocol.report_builder import ReportSection, localize_vehicle_value
from utils.atomic import atomic_output_path
from utils.i18n import _t


def _make_layout(cr, font_desc: str, text: str, width_pt: float, align=Pango.Alignment.LEFT):
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(Pango.FontDescription.from_string(font_desc))
    layout.set_width(int(max(width_pt, 20) * Pango.SCALE))
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    layout.set_alignment(align)
    layout.set_text(html.unescape(str(text or "")), -1)
    _ink, logical = layout.get_pixel_extents()
    return layout, max(float(logical.height), 10.0)


def _draw_layout(cr, layout, x: float, y: float, rgb=(0.12, 0.12, 0.14)):
    cr.save()
    cr.set_source_rgb(*rgb)
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    cr.restore()


class _ReportDocument:
    """Schlanker A4-PDF-Renderer für Kunden-/Fahrzeugdaten, Diagnoseergebnisse und CSV-Kurven."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        vehicle_info: dict | None = None,
        customer_info: dict | None = None,
        workshop_info: dict | None = None,
        sections: list[ReportSection] | None = None,
        show_vehicle_card: bool = True,
    ):
        self.title = _t(title)
        self.subtitle = _t(subtitle)
        self.vehicle_info = vehicle_info or {}
        self.customer_info = customer_info or {}
        self.workshop_info = workshop_info or {}
        self.sections = sections or []
        self.show_vehicle_card = show_vehicle_card
        self.generated_ts = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")

        dummy = cairo.ImageSurface(cairo.FORMAT_ARGB32, 10, 10)
        dcr = cairo.Context(dummy)
        self.page_count = self._render_all(dcr, target_page=None)

    def render_page(self, cr, page_idx: int):
        self._render_all(cr, target_page=page_idx)

    def write_pdf(self, path: str):
        if os.path.islink(path):
            raise OSError(_t("Export über symbolischen Link aus Sicherheitsgründen blockiert."))
        with atomic_output_path(path) as tmp_path:
            surf = cairo.PDFSurface(tmp_path, A4_W, A4_H)
            try:
                cr = cairo.Context(surf)
                for p in range(self.page_count):
                    self._render_all(cr, target_page=p)
                    cr.show_page()
            finally:
                surf.finish()

    def _collect_meta_pairs(self) -> tuple[list[str], list[str]]:
        cust_lines = []
        for k, lbl in (
            ("name", "Kunde"),
            ("plate", "Kennzeichen"),
            ("city", "Ort / Anschrift"),
            ("phone", "Telefon"),
            ("vehicle", "Modell"),
            ("mileage", "Kilometerstand"),
            ("order_no", "Auftragsnummer"),
            ("note", "Kundenbeanstandung / Symptom"),
        ):
            val = str(self.customer_info.get(k, "")).strip()
            if val:
                cust_lines.append(f"{_t(lbl)}: {val}")

        veh_lines = []
        if self.show_vehicle_card and self.vehicle_info:
            for k, lbl in (("vin", "FIN / VIN"), ("ecu", "Bus / ECU"), ("calib", "Kalibrierungs-ID (CALID)"), ("volt", "Bordnetzspannung")):
                val = str(self.vehicle_info.get(k, "")).strip()
                if val and val not in ("Unbekannt", _t("Unbekannt")):
                    veh_lines.append(f"{_t(lbl)}: {localize_vehicle_value(k, val)}")
        return cust_lines, veh_lines

    def _draw_compact_chart(self, cr, x: float, y: float, w: float, h: float, chart_data: dict):
        series_list = chart_data.get("series") or []
        pad_l, pad_r, pad_t, pad_b = 18.0, 12.0, 10.0, 20.0
        pw = max(w - pad_l - pad_r, 40.0)
        ph = max(h - pad_t - pad_b, 40.0)

        cr.save()
        cr.set_source_rgb(0.97, 0.98, 0.99)
        cr.rectangle(x, y, w, h)
        cr.fill()
        cr.set_source_rgb(0.84, 0.86, 0.89)
        cr.set_line_width(0.8)
        cr.rectangle(x, y, w, h)
        cr.stroke()

        all_x = [px for s in series_list for px, _py in (s.get("points") or [])]
        x_min = min(all_x) if all_x else 0.0
        x_max = max(all_x) if all_x else 1.0
        x_span = max(x_max - x_min, 1e-6)

        for idx, s in enumerate(series_list):
            pts = s.get("points") or []
            if len(pts) < 2:
                continue
            ys = [py for _px, py in pts]
            y_min, y_max = min(ys), max(ys)
            y_span = max(y_max - y_min, 1e-6)
            cr.set_source_rgb(*(s.get("color") or CHART_PALETTE[idx % len(CHART_PALETTE)]))
            cr.set_line_width(1.3)
            for p_idx, (px, py) in enumerate(pts):
                gx = x + pad_l + ((px - x_min) / x_span) * pw
                gy = y + pad_t + ph - ((py - y_min) / y_span) * ph
                if p_idx == 0:
                    cr.move_to(gx, gy)
                else:
                    cr.line_to(gx, gy)
            cr.stroke()
        cr.restore()

        x_lbl = _t(str(chart_data.get("x_label", "Messzeit")))
        lbl_lay, _ = _make_layout(cr, "Sans 7.5", x_lbl, pw, align=Pango.Alignment.RIGHT)
        _draw_layout(cr, lbl_lay, x + pad_l, y + h - 14.0, (0.45, 0.47, 0.52))

    def _render_all(self, cr, target_page: int | None) -> int:
        page_idx = 0
        y = MARGIN_T
        max_y = A4_H - MARGIN_B

        def _active() -> bool:
            return target_page is None or target_page == page_idx

        def _draw_footer(p_num: int):
            if target_page is not None and target_page != p_num:
                return
            cr.save()
            cr.set_source_rgb(0.86, 0.87, 0.90)
            cr.set_line_width(0.6)
            cr.move_to(MARGIN_L, A4_H - MARGIN_B + 8)
            cr.line_to(A4_W - MARGIN_R, A4_H - MARGIN_B + 8)
            cr.stroke()
            cr.restore()
            left_l, _ = _make_layout(cr, "Sans 8", _t('Diagonal • {0}', self.generated_ts), CONTENT_W * 0.7)
            _draw_layout(cr, left_l, MARGIN_L, A4_H - MARGIN_B + 12, (0.45, 0.47, 0.52))
            if target_page is not None:
                right_l, _ = _make_layout(cr, "Sans 8", _t('Seite {0} / {1}', p_num + 1, self.page_count), CONTENT_W * 0.3, align=Pango.Alignment.RIGHT)
                _draw_layout(cr, right_l, MARGIN_L + CONTENT_W * 0.7, A4_H - MARGIN_B + 12, (0.45, 0.47, 0.52))

        def _new_page():
            nonlocal page_idx, y
            _draw_footer(page_idx)
            page_idx += 1
            y = MARGIN_T

        def _ensure_space(needed_h: float):
            if y + needed_h > max_y and y > MARGIN_T + 20:
                _new_page()

        # Kopfzeile
        ws_parts = [str(self.workshop_info.get(k, "")).strip() for k in ("company", "owner", "city", "contact") if str(self.workshop_info.get(k, "")).strip()]
        t_lay, t_h = _make_layout(cr, "Sans Bold 16", self.title, CONTENT_W * 0.65)
        sub_txt = f"{self.subtitle} • {self.generated_ts}" if self.subtitle else self.generated_ts
        s_lay, s_h = _make_layout(cr, "Sans 9", sub_txt, CONTENT_W * 0.65)
        ws_lay, ws_h = _make_layout(cr, "Sans 8.2", " • ".join(ws_parts), CONTENT_W * 0.34, align=Pango.Alignment.RIGHT) if ws_parts else (None, 0.0)
        head_h = max(t_h + s_h + 6, ws_h + 4, 34.0)
        if _active():
            cr.save()
            cr.set_source_rgb(0.95, 0.42, 0.18)
            cr.rectangle(MARGIN_L, y, 4.0, head_h)
            cr.fill()
            cr.restore()
            _draw_layout(cr, t_lay, MARGIN_L + 11, y, (0.10, 0.11, 0.14))
            _draw_layout(cr, s_lay, MARGIN_L + 11, y + t_h + 2, (0.42, 0.44, 0.49))
            if ws_lay:
                _draw_layout(cr, ws_lay, MARGIN_L + CONTENT_W * 0.66, y + 2, (0.32, 0.34, 0.38))
        y += head_h + 12

        # Kunden- & Fahrzeugdaten
        cust_lines, veh_lines = self._collect_meta_pairs()
        if cust_lines or veh_lines:
            both = bool(cust_lines and veh_lines)
            col_w = (CONTENT_W - 10) / 2.0 if both else CONTENT_W
            c_lay, c_h = _make_layout(cr, "Sans 8.8", "\n".join(cust_lines), col_w - 16) if cust_lines else (None, 0.0)
            v_lay, v_h = _make_layout(cr, "Sans 8.8", "\n".join(veh_lines), col_w - 16) if veh_lines else (None, 0.0)
            card_h = max(c_h, v_h) + 28
            if _active():
                for idx_c, (lay, label_hdr) in enumerate(((c_lay, _t("KUNDENDATEN / AUFTRAG")), (v_lay, _t("FAHRZEUGDATEN")))):
                    if not lay:
                        continue
                    bx = MARGIN_L + (col_w + 10 if (both and idx_c == 1) else 0.0)
                    cr.save()
                    cr.set_source_rgb(0.95, 0.96, 0.97)
                    cr.rectangle(bx, y, col_w, card_h)
                    cr.fill()
                    cr.restore()
                    hdr_l, _ = _make_layout(cr, "Sans Bold 8", label_hdr, col_w - 16)
                    _draw_layout(cr, hdr_l, bx + 8, y + 7, (0.38, 0.40, 0.45))
                    _draw_layout(cr, lay, bx + 8, y + 20, (0.12, 0.13, 0.16))
            y += card_h + 14

        # Abschnitte
        for sec in self.sections:
            st_lay, st_h = _make_layout(cr, "Sans Bold 11", sec.title, CONTENT_W)
            _ensure_space(st_h + 22)
            if _active():
                _draw_layout(cr, st_lay, MARGIN_L, y, (0.10, 0.11, 0.14))
                cr.save()
                cr.set_source_rgb(0.82, 0.84, 0.88)
                cr.set_line_width(0.8)
                cr.move_to(MARGIN_L, y + st_h + 3)
                cr.line_to(A4_W - MARGIN_R, y + st_h + 3)
                cr.stroke()
                cr.restore()
            y += st_h + 8

            if sec.chart_series and (sec.chart_series.get("series") or []):
                chart_h = 140.0
                _ensure_space(chart_h + 16.0)
                if _active():
                    self._draw_compact_chart(cr, MARGIN_L, y, CONTENT_W, chart_h, sec.chart_series)
                y += chart_h + 10.0

            if sec.note:
                n_lay, n_h = _make_layout(cr, "Sans 9.2", sec.note, CONTENT_W - 18)
                _ensure_space(n_h + 14)
                if _active():
                    cr.save()
                    cr.set_source_rgb(0.99, 0.96, 0.92) if sec.is_hint else cr.set_source_rgb(0.96, 0.97, 0.98)
                    cr.rectangle(MARGIN_L, y, CONTENT_W, n_h + 10)
                    cr.fill()
                    if sec.is_hint:
                        cr.set_source_rgb(0.95, 0.45, 0.16)
                        cr.rectangle(MARGIN_L, y, 3.5, n_h + 10)
                        cr.fill()
                    cr.restore()
                    _draw_layout(cr, n_lay, MARGIN_L + 9, y + 5, (0.14, 0.15, 0.18))
                y += n_h + 14

            left_w, right_w = CONTENT_W * 0.38, CONTENT_W * 0.59
            for r_idx, (k_txt, v_txt) in enumerate(sec.rows):
                k_lay, k_h = _make_layout(cr, "Sans Bold 9", str(k_txt), left_w - 8)
                v_lay, v_h = _make_layout(cr, "Sans 9", str(v_txt), right_w - 8)
                row_h = max(k_h, v_h) + 7
                _ensure_space(row_h + 2)
                if _active():
                    if r_idx % 2 == 1:
                        cr.save()
                        cr.set_source_rgb(0.965, 0.97, 0.98)
                        cr.rectangle(MARGIN_L, y, CONTENT_W, row_h)
                        cr.fill()
                        cr.restore()
                    _draw_layout(cr, k_lay, MARGIN_L + 5, y + 3.5, (0.14, 0.15, 0.18))
                    _draw_layout(cr, v_lay, MARGIN_L + left_w + 5, y + 3.5, (0.14, 0.15, 0.18))
                y += row_h
            y += 12

        _draw_footer(page_idx)
        return page_idx + 1


class PrintPreviewDialog(Adw.Dialog):
    """Kompakte A4-PDF-Vorschau mit Direktdruck & PDF-Speichern."""

    def __init__(self, parent_win, doc: _ReportDocument, default_filename: str, export_dir: str | None = None):
        super().__init__(title=_t("PDF-Bericht"), content_width=820, content_height=620)
        self.parent_win = parent_win
        self.doc = doc
        self.default_filename = default_filename
        self.export_dir = export_dir or os.path.expanduser("~/Downloads")
        self.current_page = 0
        self.zoom = 1.0

        toolbar = Adw.ToolbarView()
        hb = Adw.HeaderBar()

        nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.prev_btn = Gtk.Button(icon_name="go-previous-symbolic", css_classes=["flat"])
        self.prev_btn.connect("clicked", lambda _b: self._set_page(self.current_page - 1))
        self.page_lbl = Gtk.Label(label=_t('Seite 1 / {0}', self.doc.page_count), css_classes=["numeric"])
        self.next_btn = Gtk.Button(icon_name="go-next-symbolic", css_classes=["flat"])
        self.next_btn.connect("clicked", lambda _b: self._set_page(self.current_page + 1))
        for w in (self.prev_btn, self.page_lbl, self.next_btn):
            nav_box.append(w)
        hb.pack_start(nav_box)

        pdf_btn = Gtk.Button(
            child=Adw.ButtonContent(icon_name="document-save-symbolic", label=_t("PDF speichern")),
            css_classes=["pill", "suggested-action"],
        )
        pdf_btn.connect("clicked", self._on_save_pdf)
        hb.pack_end(pdf_btn)

        print_btn = Gtk.Button(
            child=Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Drucken")),
            css_classes=["pill"],
        )
        print_btn.connect("clicked", self._on_print)
        hb.pack_end(print_btn)
        toolbar.add_top_bar(hb)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        center.set_margin_top(16)
        center.set_margin_bottom(20)
        frame = Gtk.Frame(css_classes=["card"])
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_content_width(int(A4_W * self.zoom))
        self.canvas.set_content_height(int(A4_H * self.zoom))
        self.canvas.set_draw_func(self._on_draw)
        frame.set_child(self.canvas)
        center.append(frame)
        scroll.set_child(center)
        toolbar.set_content(scroll)
        self.set_child(toolbar)
        self._update_nav()

    def _update_nav(self):
        self.page_lbl.set_text(_t('Seite {0} / {1}', self.current_page + 1, self.doc.page_count))
        self.prev_btn.set_sensitive(self.current_page > 0)
        self.next_btn.set_sensitive(self.current_page < self.doc.page_count - 1)

    def _set_page(self, idx: int):
        idx = max(0, min(self.doc.page_count - 1, idx))
        if idx != self.current_page:
            self.current_page = idx
            self._update_nav()
            self.canvas.queue_draw()

    def _on_draw(self, _area, cr, width, height):
        cr.set_source_rgb(1.0, 1.0, 1.0)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        cr.save()
        scale = min(width / A4_W, height / A4_H)
        cr.scale(scale, scale)
        self.doc.render_page(cr, self.current_page)
        cr.restore()

    def _on_save_pdf(self, _btn):
        dialog = Gtk.FileDialog(title=_t("Diagnosebericht als PDF speichern"), initial_name=self.default_filename)
        if self.export_dir and os.path.isdir(self.export_dir):
            dialog.set_initial_folder(Gio.File.new_for_path(self.export_dir))
        f_filter = Gtk.FileFilter()
        f_filter.set_name(_t("PDF-Dokument (*.pdf)"))
        f_filter.add_pattern("*.pdf")
        dialog.set_default_filter(f_filter)
        dialog.save(self.parent_win, None, self._on_save_pdf_finish)

    def _on_save_pdf_finish(self, dialog, result):
        try:
            gfile = dialog.save_finish(result)
            if not gfile:
                return
            path = gfile.get_path()
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            self.doc.write_pdf(path)
            if hasattr(self.parent_win, "_toast"):
                self.parent_win._toast(_t('PDF gespeichert: {0}', os.path.basename(path)))
        except GLib.Error:
            pass
        except Exception as exc:
            alert = Adw.AlertDialog(heading=_t("PDF-Export fehlgeschlagen"), body=str(exc))
            alert.add_response("ok", "OK")
            alert.present(self.parent_win)

    def _on_print(self, _btn):
        op = Gtk.PrintOperation()
        op.set_n_pages(self.doc.page_count)
        op.set_unit(Gtk.Unit.POINTS)
        op.set_embed_page_setup(True)
        setup = Gtk.PageSetup()
        setup.set_paper_size(Gtk.PaperSize.new(Gtk.PAPER_NAME_A4))
        op.set_default_page_setup(setup)
        op.set_export_filename(self.default_filename)
        op.connect("draw-page", lambda _op, ctx, nr: self.doc.render_page(ctx.get_cairo_context(), nr))
        try:
            op.run(Gtk.PrintOperationAction.PRINT_DIALOG, self.parent_win)
        except Exception as exc:
            alert = Adw.AlertDialog(heading=_t("Drucken fehlgeschlagen"), body=str(exc))
            alert.add_response("ok", "OK")
            alert.present(self.parent_win)


def write_report_pdf(
    out_path: str,
    title: str,
    subtitle: str = "",
    vehicle_info: dict | None = None,
    customer_info: dict | None = None,
    workshop_info: dict | None = None,
    sections: list[ReportSection] | None = None,
    show_vehicle_card: bool = True,
) -> str:
    """Schreibt einen schlanken A4-PDF-Bericht direkt auf die Platte."""
    doc = _ReportDocument(
        title=title,
        subtitle=subtitle,
        vehicle_info=vehicle_info,
        customer_info=customer_info,
        workshop_info=workshop_info,
        sections=sections,
        show_vehicle_card=show_vehicle_card,
    )
    doc.write_pdf(out_path)
    return out_path


def open_report_preview(
    parent_win,
    title: str,
    subtitle: str = "",
    vehicle_info: dict | None = None,
    customer_info: dict | None = None,
    workshop_info: dict | None = None,
    sections: list[ReportSection] | None = None,
    filename_prefix: str = "Bericht",
    show_vehicle_card: bool = True,
    export_dir: str | None = None,
):
    """Öffnet die kompakte A4-Druckvorschau mit PDF-Export und Direktdruck."""
    doc = _ReportDocument(
        title=title,
        subtitle=subtitle,
        vehicle_info=vehicle_info,
        customer_info=customer_info,
        workshop_info=workshop_info,
        sections=sections,
        show_vehicle_card=show_vehicle_card,
    )
    plate = re.sub(r"[^A-Za-z0-9_-]", "", (customer_info or {}).get("plate", "").strip())
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    parts = ["Diagonal", plate, filename_prefix, ts]
    fname = "_".join(p for p in parts if p) + ".pdf"
    dlg = PrintPreviewDialog(parent_win, doc, fname, export_dir=export_dir)
    dlg.present(parent_win)
